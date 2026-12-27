import os
import time
import threading
import concurrent.futures
from datetime import datetime, timedelta, timezone
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from bs4 import BeautifulSoup
from sqlalchemy import create_engine, text

URL = "https://gsom.bb.org.bd/index.php/tbill"
DATABASE_URL = os.environ.get("DATABASE_URL")

# With several worker threads all hitting gsom.bb.org.bd at once, a burst of near-simultaneous
# requests can trip the site's own rate limiter - seen firsthand on the sibling bond scraper as
# a 200 response whose body is a "Request Rejected" page instead of the real table. This caps
# concurrent requests to this host, independent of worker count, and retries a blocked response
# a couple of times before giving up (a courtesy backoff, not an attempt to evade the block).
GSOM_CONCURRENCY = threading.Semaphore(2)
BLOCKED_RETRY_DELAYS = (3, 8)   # seconds to wait before retrying a blocked ("Request Rejected") response

# ---- Date range settings -------------------------------------------------
# By default the script fills from the day AFTER the last date already stored
# in the database up to TODAY (Bangladesh time). Nothing to edit each time.
#
# If you ever want to re-scan older dates to fill gaps, set START_OVERRIDE,
# e.g. START_OVERRIDE = "2025-09-08". Dates already in the DB are skipped.
START_OVERRIDE = None
DEFAULT_START = "2024-01-01"   # used only if the table is empty
BD_TZ = timezone(timedelta(hours=6))  # Bangladesh time (UTC+6, no daylight saving)
REFRESH_DAYS = 3  # days before today that every run downloads again
# --------------------------------------------------------------------------

if not DATABASE_URL:
    raise ValueError("DATABASE_URL secret is missing!")

# Database connection pool sized for 6 concurrent worker threads
engine = create_engine(
    DATABASE_URL,
    connect_args={'prepare_threshold': None},
    pool_size=12,
    max_overflow=6,
)

UPSERT_SQL = text("""
    INSERT INTO public.daily_bills
    ("Sl. No.", "ISIN", "Securities Name", "Securities Type", "Issue Date",
     "Maturity/ Expiry Date", "Issue Price", "Remaining Maturity",
     "Market Yield", "Market Price", "Outstanding BDT (in Mill)", "Category", "Data_Date")
    VALUES (:sl, :isin, :name, :stype, :issue, :mat, :iprice, :rem, :yield_, :price, :out, :cat, :ddate)
    ON CONFLICT ("ISIN", "Data_Date") DO UPDATE SET
        "Market Yield" = EXCLUDED."Market Yield",
        "Market Price" = EXCLUDED."Market Price",
        "Outstanding BDT (in Mill)" = EXCLUDED."Outstanding BDT (in Mill)",
        "Remaining Maturity" = EXCLUDED."Remaining Maturity",
        "Category" = EXCLUDED."Category";
""")

thread_local = threading.local()

def get_session():
    """Provides a thread-isolated Session object with robust connection retries."""
    if not hasattr(thread_local, "session"):
        session = requests.Session()
        retry_strategy = Retry(
            total=5,
            backoff_factor=1.5,
            status_forcelist=[429, 500, 502, 503, 504],
            allowed_methods=["POST", "GET"]
        )
        adapter = HTTPAdapter(max_retries=retry_strategy, pool_connections=10, pool_maxsize=10)
        session.mount("https://", adapter)
        session.mount("http://", adapter)
        thread_local.session = session
    return thread_local.session

def get_existing_dates():
    """Queries the database to skip dates that already exist."""
    with engine.connect() as conn:
        res = conn.execute(text('SELECT DISTINCT "Data_Date"::TEXT FROM public.daily_bills'))
        return set(row[0] for row in res.fetchall())

def get_last_date():
    """Latest Data_Date already stored (None if the table is empty)."""
    with engine.connect() as conn:
        return conn.execute(text('SELECT MAX("Data_Date") FROM public.daily_bills')).scalar()

def upsert_records(records):
    if not records:
        return
    with engine.begin() as conn:
        conn.execute(UPSERT_SQL, records)

def scrape_single_date(date_str):
    session = get_session()
    picker_value = datetime.strptime(date_str, "%Y-%m-%d").strftime("%d-%b-%y").upper()
    payload = {"picker_date": picker_value, "submit": "Submit"}
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Referer": URL
    }

    try:
        attempts_left = 1 + len(BLOCKED_RETRY_DELAYS)
        soup = table = None
        for attempt in range(attempts_left):
            with GSOM_CONCURRENCY:   # cap how many requests to this host are in flight at once
                time.sleep(0.1)      # Micro-delay per worker to prevent socket saturation
                resp = session.post(URL, data=payload, headers=headers, timeout=30)
            if resp.status_code != 200:
                return date_str, 0, f"http {resp.status_code}"

            soup = BeautifulSoup(resp.text, 'html.parser')
            table = soup.find("table", {"class": "table"})
            if table and table.find("tbody"):
                break
            # A 200 with no table usually means either a genuinely empty GSOM page, or a
            # bot-protection/"Request Rejected" page served with a 200 status - those look
            # identical as a bare row count, so retry a couple of times (in case it's the
            # site's rate limiter reacting to request load rather than an outright IP block)
            # before giving up and logging enough to tell the two apart.
            if attempt < len(BLOCKED_RETRY_DELAYS):
                time.sleep(BLOCKED_RETRY_DELAYS[attempt])
                continue
            title = soup.title.get_text(strip=True) if soup.title else ""
            return date_str, 0, f"len={len(resp.text)} table_found={table is not None} title='{title[:60]}'"

        rows = table.find("tbody").find_all("tr")
        records = []
        for row in rows:
            cols = [c.get_text(strip=True) for c in row.find_all("td")]
            if len(cols) < 11:
                continue
            try:
                out_val = float(cols[10].replace(",", "").strip())
            except Exception:
                out_val = 0.0

            records.append({
                "sl": cols[0],
                "isin": cols[1],
                "name": cols[2],
                "stype": cols[3],
                "issue": cols[4],
                "mat": cols[5],
                "iprice": cols[6],
                "rem": cols[7],
                "yield_": cols[8],
                "price": cols[9],
                "out": out_val,
                "cat": "T-Bill",
                "ddate": date_str,
            })

        if records:
            upsert_records(records)
            return date_str, len(records), None
        return date_str, 0, "table found but no rows parsed"

    except Exception as e:
        print(f"[ERROR] {date_str}: {e}", flush=True)
        return date_str, 0, f"error {e}"

def main():
    # End date = today in Bangladesh time (GitHub Actions servers run in UTC)
    end_date = datetime.now(BD_TZ).date()

    if START_OVERRIDE:
        start_date = datetime.strptime(START_OVERRIDE, "%Y-%m-%d").date()
    else:
        last_date = get_last_date()
        if last_date:
            start_date = last_date + timedelta(days=1)
        else:
            start_date = datetime.strptime(DEFAULT_START, "%Y-%m-%d").date()

    # Always re-download the last few days, even if they are already stored. GSOM is sometimes not
    # updated yet in the morning (empty page) or shows the previous day's table for today; rows are
    # upserted, so a later run in the day replaces an early/stale fetch with the real numbers.
    start_date = min(start_date, end_date - timedelta(days=REFRESH_DAYS))
    print(f"T-Bill backfill range: {start_date} -> {end_date}", flush=True)

    existing_dates = get_existing_dates()
    recent = {(end_date - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(REFRESH_DAYS + 1)}
    existing_dates -= recent
    print(f"Found {len(existing_dates)} existing T-Bill dates in DB (last {REFRESH_DAYS} days are always re-checked).", flush=True)

    dates = []
    curr = start_date
    while curr <= end_date:
        d_str = curr.strftime("%Y-%m-%d")
        # Bangladesh weekend = Friday (4) and Saturday (5)
        if curr.weekday() not in (4, 5) and d_str not in existing_dates:
            dates.append(d_str)
        curr += timedelta(days=1)

    dates.reverse()

    if not dates:
        print("All T-Bill dates in range are already stored in the database.", flush=True)
        return

    NUM_WORKERS = 6
    print(f"Starting T-Bill ingestion for {len(dates)} dates using {NUM_WORKERS} concurrent workers...", flush=True)

    total_rows = 0
    completed = 0

    with concurrent.futures.ThreadPoolExecutor(max_workers=NUM_WORKERS) as executor:
        futures = {executor.submit(scrape_single_date, d): d for d in dates}
        for future in concurrent.futures.as_completed(futures):
            completed += 1
            d_str, row_count, diag = future.result()
            if row_count > 0:
                total_rows += row_count
                print(f"[{completed}/{len(dates)}] [OK] {d_str} -> +{row_count} T-Bill records", flush=True)
            else:
                suffix = f"  ({diag})" if diag else ""
                print(f"[{completed}/{len(dates)}] [SKIP/EMPTY] {d_str}{suffix}", flush=True)

    print(f"\nFINISHED! Synced a total of {total_rows} T-Bill records.", flush=True)

if __name__ == "__main__":
    main()
