"""
diagnose_war_source.py  -  ONE-OFF diagnostic, not part of the regular pipeline.

Purpose: find out exactly how the Bangladesh Bank press-release listing page links to
individual "Treasury Bills Auctions held on ..." releases, so a real scraper can be written
against the actual page structure instead of guessing. Run this once via the
"WAR Source Diagnostic" workflow (Actions tab -> Run workflow), then paste the full console
output back - nothing here writes to the database or changes anything.

What it does:
  1. Loads the press-release listing page with Playwright (same approach already proven to
     work for the treasury auction results page) and dumps the raw HTML around every
     occurrence of "Treasury Bills Auctions held on", so we can see whatever link, onclick,
     or data-attribute surrounds it - whatever form it actually takes.
  2. Tries a plain `requests` download of one already-known press-release PDF URL (found via
     a web search, not scraped) to check whether PDF files on bb.org.bd are reachable with a
     simple HTTP request, or whether they need a real browser like the HTML pages do.
  3. Runs pypdf's text extraction on that PDF and prints the raw result, so the real scraper's
     parsing regex can be written against what pypdf actually returns, not a guess.

Round 2 update: Round 1 confirmed the link is an onclick="loadPDFDynamically('<url> ')" attribute
(note the trailing space before the closing quote - strip it) and that the PDF itself downloads
fine with plain requests (200, application/pdf). This round adds the PDF text-extraction check
using the real latest URL that showed up: pr14451_20261221.pdf (the Dec 20, 2026 T-bill auction).
"""
import re
import requests
from playwright.sync_api import sync_playwright
from pypdf import PdfReader
import io

LISTING_URL = "https://www.bb.org.bd/en/index.php/mediaroom/press_release"
PDF_URL = "https://www.bb.org.bd/mediaroom/press_release/press/pr14451_20261221.pdf"

print("=" * 80)
print("STEP 1: rendering the press-release listing page with Playwright")
print("=" * 80)

with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    page = browser.new_page(user_agent=(
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ))
    try:
        page.goto(LISTING_URL, timeout=60000, wait_until="domcontentloaded")
        page.wait_for_timeout(3000)
        html = page.content()
        print(f"Page loaded OK. HTML length: {len(html)} characters.")

        onclick_matches = list(re.finditer(
            r'Treasury Bills Auctions held on[^<]*<a class="pdf-list" '
            r"onclick=\"loadPDFDynamically\('([^']+)'\)", html))
        print(f"Found {len(onclick_matches)} Treasury Bill PDF links via the onclick pattern.")
        for i, m in enumerate(onclick_matches[:5]):
            print(f"  [{i}] {m.group(1).strip()}")
    except Exception as e:
        print(f"FAILED to load listing page: {e!r}")
    finally:
        browser.close()

print()
print("=" * 80)
print("STEP 2: plain requests download of the latest T-bill auction PDF")
print("=" * 80)
pdf_bytes = None
try:
    r = requests.get(PDF_URL, timeout=30, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    })
    print(f"Status code: {r.status_code}")
    print(f"Content-Type: {r.headers.get('Content-Type')}")
    print(f"Content length: {len(r.content)} bytes")
    if r.status_code == 200:
        pdf_bytes = r.content
except Exception as e:
    print(f"FAILED to download PDF: {e!r}")

print()
print("=" * 80)
print("STEP 3: pypdf text extraction - raw output")
print("=" * 80)
if pdf_bytes:
    try:
        reader = PdfReader(io.BytesIO(pdf_bytes))
        print(f"Pages: {len(reader.pages)}")
        for i, pg in enumerate(reader.pages):
            text = pg.extract_text()
            print(f"----- page {i + 1} raw extracted text ({len(text)} chars) -----")
            print(text)
            print()
    except Exception as e:
        print(f"FAILED to extract PDF text: {e!r}")
else:
    print("Skipped - no PDF bytes from step 2.")

print("=" * 80)
print("DIAGNOSTIC COMPLETE - paste everything above back to Claude")
print("=" * 80)
