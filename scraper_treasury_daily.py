import os
import re
import sys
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


ISIN_RE = re.compile(r"^(\S+)\s*(.*)$")


def split_isin(raw):
    """'BD0929441204 (Re-issuance: 2.73 Yr.)' -> ('BD0929441204', '(Re-issuance: 2.73 Yr.)')"""
    raw = raw.strip()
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


def fetch_month_html(page, month_name, year_str):
    dt = datetime.strptime(f"{month_name} {year_str}", "%b %Y")
    picker_value = dt.strftime("%B, %Y")  # e.g. "September, 2026"

    page.evaluate(f"""
        const input = document.querySelector('input.datepicker-here');
        if (input) {{
            input.value = "{picker_value}";
            input.dispatchEvent(new Event('input', {{ bubbles: true }}));
            input.dispatchEvent(new Event('change', {{ bubbles: true }}));
        }}
    """)
    page.wait_for_timeout(800)

    submit_btn = page.locator("input[name='submit'], button[type='submit']")
    if submit_btn.count() > 0:
        submit_btn.first.click()
    else:
        page.evaluate("document.querySelector('form#search-form').submit();")

    page.wait_for_load_state("networkidle", timeout=20000)
    page.wait_for_timeout(1000)
    return page.content()


def save_debug(page, html_content, label):
    os.makedirs(DEBUG_DIR, exist_ok=True)
    safe = label.replace(" ", "_")
    with open(f"{DEBUG_DIR}/{safe}.html", "w", encoding="utf-8") as f:
        f.write(html_content)
    page.screenshot(path=f"{DEBUG_DIR}/{safe}.png", full_page=True)
    print(f"  Saved debug snapshot to {DEBUG_DIR}/{safe}.*", flush=True)


def main():
    existing_periods = get_existing_periods()
    print(f"Found {len(existing_periods)} existing periods in {TABLE}.", flush=True)

    now = datetime.now(BD_TZ)
    target_tasks = []
    for i, (m_str, y_str) in enumerate(month_list(now, MONTHS_BACK)):
        period_key = f"{m_str}-{y_str}"
        # Recent months are ALWAYS re-scraped (new auctions keep appearing in the
        # current month); older months are scraped only if not already stored.
        if i < ALWAYS_REFRESH or period_key not in existing_periods:
            target_tasks.append((m_str, y_str))

    print(f"Starting Playwright scraper for {len(target_tasks)} periods "
          f"(oldest back to {MONTHS_BACK} months)...", flush=True)

    total_rows = 0
    completed = 0
    debug_saved = False

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=["--disable-blink-features=AutomationControlled", "--no-sandbox", "--disable-setuid-sandbox"],
        )
        context = browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                       "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
            viewport={"width": 1920, "height": 1080},
            locale="en-US",
            timezone_id="Asia/Dhaka",
        )
        context.add_init_script(
            "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
        )
        page = context.new_page()

        response = page.goto(TREASURY_URL, timeout=60000, wait_until="domcontentloaded")
        print(f"Initial page load status: {response.status if response else 'no response'}", flush=True)
        try:
            page.wait_for_load_state("networkidle", timeout=15000)
        except Exception:
            print("Page never became fully idle on first load - continuing anyway.", flush=True)
        page.wait_for_timeout(2000)

        for month_name, year_str in target_tasks:
            completed += 1
            period_label = f"{month_name} {year_str}"
            tag = f"[{completed}/{len(target_tasks)}]"

            html_content = ""
            records = []
            for attempt in (1, 2):
                try:
                    html_content = fetch_month_html(page, month_name, year_str)
                    records = parse_treasury_table(html_content, month_name, year_str)
                    break
                except Exception as e:
                    print(f"{tag} [ERROR] {period_label} (attempt {attempt}): {e}", flush=True)
                    if attempt == 2 and not debug_saved:
                        try:
                            save_debug(page, page.content(), f"error_{period_label}")
                            debug_saved = True
                        except Exception:
                            pass

            if records:
                upsert_records(records)
                total_rows += len(records)
                print(f"{tag} [OK] {period_label} -> {len(records)} records", flush=True)
            else:
                print(f"{tag} [SKIP/EMPTY] {period_label}", flush=True)
                if html_content and not debug_saved:
                    save_debug(page, html_content, f"empty_{period_label}")
                    debug_saved = True

        browser.close()

    print(f"\nFINISHED! Synced a total of {total_rows} records.", flush=True)

    # Fail loudly: previously a run that scraped nothing still ended "green".
    if total_rows == 0:
        print("ERROR: no rows were scraped at all - marking this run as FAILED.", flush=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
