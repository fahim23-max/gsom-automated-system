"""
scraper_treasury_war.py  -  collects the Weighted Average Yield (WAR) for T-bill auctions.

Bangladesh Bank's auction-results page (scraped by scraper_treasury_daily.py into
public.treasury_auctions) only reports the cut-off yield and a weighted-average PRICE, not a
weighted-average YIELD. The yield figure only appears in BB's per-auction press-release PDFs
(mediaroom/press_release), found via the press-release listing page. This script:

  1. Loads the press-release listing page with Playwright and finds every
     "Treasury Bills Auctions held on ..." entry on the first page (the ~10 most recent -
     plenty for daily collection; this isn't meant to backfill years of history).
  2. Downloads each matching PDF with a plain `requests.get` (confirmed to work without needing
     a browser) and parses its table with pypdf's text extraction.
  3. Upserts (issue_date, tenor) -> weighted_avg_yield into public.treasury_war, skipping
     anything already stored so re-runs don't re-download PDFs for no reason.

Bonds/BGTB auctions are NOT handled yet - their press releases use a different title/table
layout that hasn't been confirmed. This script only covers the three T-bill tenors for now.

Needs the DATABASE_URL environment variable (same secret the other scrapers use).
"""
import io
import os
import re
from datetime import datetime

import requests
from playwright.sync_api import sync_playwright
from pypdf import PdfReader
from sqlalchemy import create_engine, text

url = os.environ["DATABASE_URL"]
if url.startswith("postgres://"):
    url = url.replace("postgres://", "postgresql://", 1)
engine = create_engine(url)

LISTING_URL = "https://www.bb.org.bd/en/index.php/mediaroom/press_release"
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                         "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"}

UPSERT_SQL = text("""
    INSERT INTO public.treasury_war (issue_date, tenor, weighted_avg_yield, cutoff_yield_pdf, source_pdf)
    VALUES (:issue_date, :tenor, :way, :cutoff, :source)
    ON CONFLICT (issue_date, tenor) DO UPDATE SET
        weighted_avg_yield = EXCLUDED.weighted_avg_yield,
        cutoff_yield_pdf = EXCLUDED.cutoff_yield_pdf,
        source_pdf = EXCLUDED.source_pdf,
        scraped_at = now();
""")

NUM = r"[\d,]+(?:\.\d+)?"
ROW_PATTERN = re.compile(
    rf"(91-Days|182-Days|364-Days)\s+({NUM})\s+({NUM})\s+({NUM})\s+({NUM})\s+({NUM})\s+"
    rf"({NUM})\s+({NUM})\s+({NUM})\s+({NUM})\s+({NUM})\s+({NUM})\s+({NUM})"
)


def find_bill_pdf_links():
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(user_agent=HEADERS["User-Agent"])
        try:
            page.goto(LISTING_URL, timeout=60000, wait_until="domcontentloaded")
            page.wait_for_timeout(3000)
            html = page.content()
        finally:
            browser.close()

    out = []
    for m in re.finditer(
        r"Treasury Bills Auctions held on ([^&<]+?)&nbsp;.*?<a class=\"pdf-list\" "
        r"onclick=\"loadPDFDynamically\('([^']+)'\)", html):
        date_text, pdf_url = m.group(1).strip(), m.group(2).strip()
        out.append((date_text, pdf_url))
    return out


def parse_pdf(pdf_bytes):
    reader = PdfReader(io.BytesIO(pdf_bytes))
    text_content = "\n".join(pg.extract_text() for pg in reader.pages)
    rows = []
    for m in ROW_PATTERN.finditer(text_content):
        tenor = m.group(1).replace("-", " ")          # "91-Days" -> "91 Days"
        way = float(m.group(11).replace(",", ""))      # column 10: Weighted Average Yield (%)
        cutoff = float(m.group(13).replace(",", ""))    # column 12: Cut-off Yield (%)
        rows.append((tenor, way, cutoff))
    return rows


def already_have(issue_date):
    with engine.connect() as conn:
        res = conn.execute(text("SELECT 1 FROM public.treasury_war WHERE issue_date = :d LIMIT 1"),
                            {"d": issue_date})
        return res.fetchone() is not None


def main():
    links = find_bill_pdf_links()
    print(f"Found {len(links)} Treasury Bill press-release link(s) on the listing page.")
    synced, skipped, failed = 0, 0, 0

    for date_text, pdf_url in links:
        try:
            issue_date = datetime.strptime(date_text, "%d %B %Y").date()
        except ValueError:
            print(f"  [skip] couldn't parse date from '{date_text}'")
            failed += 1
            continue

        if already_have(issue_date):
            print(f"  [skip] {issue_date} already in treasury_war")
            skipped += 1
            continue

        try:
            r = requests.get(pdf_url, timeout=30, headers=HEADERS)
            r.raise_for_status()
            rows = parse_pdf(r.content)
            if not rows:
                print(f"  [fail] {issue_date}: downloaded PDF but found no matching tenor rows")
                failed += 1
                continue
            with engine.begin() as conn:
                for tenor, way, cutoff in rows:
                    conn.execute(UPSERT_SQL, dict(issue_date=issue_date, tenor=tenor,
                                                   way=way, cutoff=cutoff, source=pdf_url))
            print(f"  [ok] {issue_date}: {len(rows)} tenor(s) -> "
                  f"{', '.join(f'{t}={w:.2f}%' for t, w, _ in rows)}")
            synced += 1
        except Exception as e:
            print(f"  [fail] {issue_date}: {e!r}")
            failed += 1

    print(f"FINISHED! synced={synced} skipped={skipped} failed={failed}")


if __name__ == "__main__":
    main()
