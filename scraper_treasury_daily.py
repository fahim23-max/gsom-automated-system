import os
import random
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from bs4 import BeautifulSoup
from sqlalchemy import create_engine, text
from playwright.sync_api import sync_playwright

TREASURY_URL = "https://www.bb.org.bd/en/index.php/monetaryactivity/treasury"
DEBUG_DIR = "debug_output"  # upload this folder as a GitHub Actions artifact to inspect failures

# New table (see the CREATE TABLE statement in the chat). The old table's unique
# key was (ISIN, Data_Period), which merged different auctions into one row.
TABLE = "public.treasury_auctions"

# How many months back to look. The daily job only needs a few; for the ONE-TIME history load
# run it once with the environment variable TREASURY_MONTHS_BACK=240 (20 years).
MONTHS_BACK = int(os.environ.get("TREASURY_MONTHS_BACK", "6"))
ALWAYS_REFRESH = 2    # current month + previous month are re-scraped on EVERY run
BD_TZ = timezone(timedelta(hours=6))  # Bangladesh time (UTC+6)
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]

DATABASE_URL = os.environ.get("DATABASE_URL")
if not DATABASE_URL:
    raise ValueError("DATABASE_URL secret is missing!")

engine = create_engine(
    DATABASE_URL,
    connect_args={'prepare_threshold': None},
    pool_size=12,
    max_overflow=6,
)

# One row = one auction line. The key includes the issue date, name and tenor,
# so several securities/auctions in the same month can no longer overwrite each
# other (this was happening whenever the ISIN was blank, i.e. the older years).
UPSERT_SQL = text(f"""
    INSERT INTO {TABLE}
    ("Month", "Year", "ISIN", "Securities_Name", "Tenor", "Bids_Received",
     "Face_Value_Received", "Range_Yields_Received", "Bids_Accepted",
     "Face_Value_Accepted", "Sale_Value", "Range_Yields_Accepted",
     "Weighted_Avg_Price", "Cut_Off_Yield", "Data_Period",
     "Issue_Date", "Standard_Devolvement_Yield")
    VALUES (:month, :year, :isin, :name, :tenor, :bids_rec, :fv_rec,
            :range_rec, :bids_acc, :fv_acc, :sale_val, :range_acc,
            :waprice, :cutoff, :period, :issue_date, :std_devol)
    ON CONFLICT ("Data_Period", "Issue_Date", "ISIN", "Securities_Name", "Tenor") DO UPDATE SET
        "Bids_Received" = EXCLUDED."Bids_Received",
        "Face_Value_Received" = EXCLUDED."Face_Value_Received",
        "Range_Yields_Received" = EXCLUDED."Range_Yields_Received",
        "Bids_Accepted" = EXCLUDED."Bids_Accepted",
        "Face_Value_Accepted" = EXCLUDED."Face_Value_Accepted",
        "Sale_Value" = EXCLUDED."Sale_Value",
        "Range_Yields_Accepted" = EXCLUDED."Range_Yields_Accepted",
        "Weighted_Avg_Price" = EXCLUDED."Weighted_Avg_Price",
        "Cut_Off_Yield" = EXCLUDED."Cut_Off_Yield",
        "Standard_Devolvement_Yield" = EXCLUDED."Standard_Devolvement_Yield";
""")


def get_existing_periods():
    with engine.connect() as conn:
        res = conn.execute(text(f'SELECT DISTINCT "Data_Period" FROM {TABLE}'))
        return set(row[0] for row in res.fetchall())


def upsert_records(records):
    if not records:
        return
    with engine.begin() as conn:
        conn.execute(UPSERT_SQL, records)


ISIN_PATTERN = re.compile(r"^(BD[0-9A-Z]{10})")   # Bangladeshi ISINs: 'BD' + 10 alphanumerics, no space needed
ISIN_RE = re.compile(r"^(\S+)\s*(.*)$")            # fallback for anything that isn't a standard ISIN


def split_isin(raw):
    """'BD0929441204 (Re-issuance: 2.73 Yr.)' -> ('BD0929441204', '(Re-issuance: 2.73 Yr.)')
    'BD0925171029(Re-issuance: 1.75 Yr.)' (no space) -> same correct split, instead of the ISIN
    field swallowing '(Re-issuance:' because there is no whitespace to split on."""
    raw = raw.strip()
    if raw.startswith("(") and raw.endswith(")") and ISIN_PATTERN.match(raw[1:-1]):
        raw = raw[1:-1]   # e.g. '(BD0928261058)' -> 'BD0928261058'
    m = ISIN_PATTERN.match(raw)
    if m:
        return m.group(1), raw[m.end():].strip()
    m = ISIN_RE.match(raw)
    if not m:
        return "", ""
    return m.group(1), m.group(2).strip()


def to_float(val):
    """Number, or None when the cell is blank/unparseable (None = missing, not zero)."""
    try:
        return float(val.replace(",", "").strip())
    except Exception:
        return None


def parse_treasury_table(html_text, month_str, year_str):
    """
    Table layout (14 columns, 2-row header):
      [0]  Issue date
      [1]  ISIN Number (may include a re-issuance note in parentheses; blank in old years)
      [2]  Remaining Maturity (aprx)
      [3]  Tenor and name
      [4]  Bids received - No of bids
      [5]  Bids received - Face value (Cr.Tk.)
      [6]  Bids received - Range of yields (%)
      [7]  Bids accepted - No of bids
      [8]  Bids accepted - Face value (Cr.Tk.)
      [9]  Bids accepted - Sale value (Cr.Tk.)
      [10] Bids accepted - Range of yields (%)
      [11] Bids accepted - Weighted average Price (taka)
      [12] Bids accepted - Cut off yield (%)
      [13] Bids accepted - Standard/Devolvement Yield (%) (often blank for T-Bills)
    """
    soup = BeautifulSoup(html_text, 'html.parser')
    table = soup.find("table")
    if not table:
        return []

    tbody = table.find("tbody")
    rows = tbody.find_all("tr") if tbody else table.find_all("tr")[1:]

    records = []
    period_tag = f"{month_str}-{year_str}"

    for row in rows:
        cols = [c.get_text(strip=True) for c in row.find_all("td")]
        if len(cols) < 14:
            continue

        isin_clean, reissue_note = split_isin(cols[1])
        tenor_remaining = cols[2]
        tenor_name = cols[3]
        display_name = f"{tenor_name} {reissue_note}".strip() if reissue_note else tenor_name

        records.append({
            "month": month_str,
            "year": int(year_str),
            "isin": isin_clean,
            "name": display_name,
            "tenor": tenor_remaining,
            "bids_rec": cols[4],
            "fv_rec": to_float(cols[5]),
            "range_rec": cols[6],
            "bids_acc": cols[7],
            "fv_acc": to_float(cols[8]),
            "sale_val": to_float(cols[9]),
            "range_acc": cols[10],
            "waprice": to_float(cols[11]),
            "cutoff": to_float(cols[12]),
            "period": period_tag,
            "issue_date": cols[0],
            "std_devol": cols[13],
        })
    return records


def month_list(now, n):
    """Most recent month first: [('Nov','2026'), ('Oct','2026'), ...] (pure Python, no extra packages)."""
    base = now.year * 12 + (now.month - 1)
    out = []
    for i in range(n):
        y, m = divmod(base - i, 12)
        out.append((MONTHS[m], str(y)))
    return out


# --- Robustness settings --------------------------------------------------------------
ATTEMPTS = 3                     # tries per month
BACKOFF_SECONDS = [5, 20, 60]    # wait after a failed try 1, 2, ...
ROTATE_EVERY = 20                # start a fresh browser session every N months
MAX_CONSECUTIVE_FAILS = 4        # stop early (progress is saved) if this many months in a row fail
PAUSE_RANGE = (2.0, 4.0)         # polite pause between months, in seconds
MAX_DEBUG_SNAPSHOTS = 3
BLOCK_WORDS = ["access denied", "forbidden", "captcha", "too many requests", "just a moment",
               "attention required", "temporarily blocked", "rate limit"]


def looks_blocked(html):
    low = (html or "").lower()
    return any(w in low for w in BLOCK_WORDS)


def fetch_month_html(page, month_name, year_str):
    """Load the treasury page FRESH, type the month into the date box, press Search, return the HTML.
    Loading the page every time means one bad response can no longer break all the following months."""
    page.goto(TREASURY_URL, timeout=60000, wait_until="domcontentloaded")
    try:
        page.wait_for_load_state("networkidle", timeout=15000)
    except Exception:
        pass
    # raises a clear timeout if the page has no search form (error page, block page, ...)
    page.wait_for_selector("input.datepicker-here", timeout=20000)

    dt = datetime.strptime(f"{month_name} {year_str}", "%b %Y")
    picker_value = dt.strftime("%B, %Y")  # e.g. "September, 2026"
    page.evaluate(
        """(v) => {
            const input = document.querySelector('input.datepicker-here');
            if (input) {
                input.value = v;
                input.dispatchEvent(new Event('input', { bubbles: true }));
                input.dispatchEvent(new Event('change', { bubbles: true }));
            }
        }""",
        picker_value,
    )
    page.wait_for_timeout(800)

    submit_btn = page.locator("input[name='submit'], button[type='submit']")
    if submit_btn.count() > 0:
        submit_btn.first.click()
    else:
        page.evaluate("""() => {
            const f = document.querySelector('form');
            if (!f) throw new Error('search form not found on the page');
            f.submit();
        }""")

    try:
        page.wait_for_load_state("networkidle", timeout=20000)
    except Exception:
        pass
    page.wait_for_timeout(1000)
    return page.content()


def make_snapshot_saver():
    count = [0]

    def save(page, html_content, label):
        if count[0] >= MAX_DEBUG_SNAPSHOTS:
            return
        try:
            os.makedirs(DEBUG_DIR, exist_ok=True)
            safe = label.replace(" ", "_")
            with open(f"{DEBUG_DIR}/{safe}.html", "w", encoding="utf-8") as f:
                f.write(html_content or page.content())
            page.screenshot(path=f"{DEBUG_DIR}/{safe}.png", full_page=True)
            count[0] += 1
            print(f"  Saved debug snapshot {DEBUG_DIR}/{safe}.*", flush=True)
        except Exception as e:
            print(f"  (could not save debug snapshot: {e})", flush=True)
    return save


def scrape_months(new_session, fetch, tasks, save_snapshot, upsert=None, sleep=time.sleep):
    """Scrape the (month, year) tasks one by one. Retries with a fresh browser session, rotates the
    session regularly, and stops early (keeping everything saved so far) if the site keeps failing."""
    upsert = upsert or upsert_records
    ctx, page = new_session()
    total_rows, consecutive_failed = 0, 0
    failed, empty = [], []
    stopped_early = False

    for i, (m, y) in enumerate(tasks, 1):
        label, tag = f"{m} {y}", f"[{i}/{len(tasks)}]"
        if i > 1 and (i - 1) % ROTATE_EVERY == 0:
            ctx.close()
            ctx, page = new_session()

        records, last_err, html = [], None, ""
        for attempt in range(1, ATTEMPTS + 1):
            try:
                html = fetch(page, m, y)
                records = parse_treasury_table(html, m, y)
                last_err = None
                if records or attempt >= 2:
                    break
                print(f"{tag} {label}: empty result"
                      f"{' (page looks blocked)' if looks_blocked(html) else ''} - retrying with a fresh session", flush=True)
            except Exception as e:
                last_err = e
                print(f"{tag} [ERROR] {label} (attempt {attempt}): {str(e).splitlines()[0][:200]}", flush=True)
                if attempt == ATTEMPTS:
                    break
            sleep(BACKOFF_SECONDS[min(attempt, len(BACKOFF_SECONDS)) - 1])
            ctx.close()
            ctx, page = new_session()

        if records:
            upsert(records)
            total_rows += len(records)
            consecutive_failed = 0
            print(f"{tag} [OK] {label} -> {len(records)} records", flush=True)
        elif last_err is not None:
            failed.append(label)
            consecutive_failed += 1
            print(f"{tag} [FAILED] {label}", flush=True)
            save_snapshot(page, html, f"failed_{label}")
        else:
            empty.append(label)
            print(f"{tag} [EMPTY] {label}{' (page looks blocked)' if looks_blocked(html) else ''}", flush=True)
            save_snapshot(page, html, f"empty_{label}")

        if consecutive_failed >= MAX_CONSECUTIVE_FAILS:
            print(f"Stopping early: {consecutive_failed} months in a row failed. The site may be blocking or "
                  f"down. Everything scraped so far is saved - run again later to continue.", flush=True)
            stopped_early = True
            break
        sleep(random.uniform(*PAUSE_RANGE))

    try:
        ctx.close()
    except Exception:
        pass
    return {"total_rows": total_rows, "failed": failed, "empty": empty, "stopped_early": stopped_early}


def main():
    existing_periods = get_existing_periods()
    print(f"Found {len(existing_periods)} existing periods in {TABLE}.", flush=True)

    now = datetime.now(BD_TZ)
    tasks = []
    for i, (m_str, y_str) in enumerate(month_list(now, MONTHS_BACK)):
        period_key = f"{m_str}-{y_str}"
        # Recent months are ALWAYS re-scraped (new auctions keep appearing in the current month);
        # older months are scraped only if not already stored.
        if i < ALWAYS_REFRESH or period_key not in existing_periods:
            tasks.append((m_str, y_str))

    print(f"Starting Playwright scraper for {len(tasks)} periods (oldest back to {MONTHS_BACK} months)...", flush=True)

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=["--disable-blink-features=AutomationControlled", "--no-sandbox", "--disable-setuid-sandbox"],
        )

        def new_session():
            ctx = browser.new_context(
                user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                           "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
                viewport={"width": 1920, "height": 1080},
                locale="en-US",
                timezone_id="Asia/Dhaka",
            )
            ctx.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined});")
            page = ctx.new_page()
            page.set_default_timeout(30000)
            return ctx, page

        stats = scrape_months(new_session, fetch_month_html, tasks, make_snapshot_saver())
        browser.close()

    print(f"\nFINISHED! Synced {stats['total_rows']} records. "
          f"Failed months: {len(stats['failed'])} | empty months: {len(stats['empty'])}", flush=True)
    if stats["failed"]:
        print("Failed:", ", ".join(stats["failed"][:30]), flush=True)

    # Fail loudly so the run shows red, but progress is already saved and a re-run continues.
    if stats["stopped_early"] or stats["total_rows"] == 0:
        print("ERROR: run incomplete - marking it as FAILED.", flush=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
