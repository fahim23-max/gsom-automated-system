"""
Bangladesh Bank daily money-market data -> Supabase (Postgres).

Pages:  call_money, ref_rate (DOMMR + BOFR), repo (interbank repo), fx_spot (interbank FX)

Modes (--mode):
  latest    (default) read what each page shows by default (the latest few days) and upsert it.
            This is what the daily workflow runs.
  backfill  use each page's "search previous data" date box, one working day at a time,
            for --from .. --to.  Resumable: dates already tried are kept in public.bb_scrape_log.
  probe     test the date search for one date (--from), print what worked, save the page to
            debug_output/ so it can be inspected. Writes nothing to the database.

Examples:
  python bb_market_scraper.py --mode latest
  python bb_market_scraper.py --mode probe --from 2026-06-15
  python bb_market_scraper.py --mode backfill --from 2022-09-12 --to 2026-07-13
"""
import argparse
import os
import re
import sys
import time
from datetime import date, datetime, timedelta, timezone

from bs4 import BeautifulSoup
from sqlalchemy import create_engine, text

DATABASE_URL = os.environ.get("DATABASE_URL")
if not DATABASE_URL:
    raise ValueError("DATABASE_URL secret is missing!")

if DATABASE_URL.startswith("postgres"):
    engine = create_engine(DATABASE_URL, connect_args={"prepare_threshold": None},
                           pool_size=5, max_overflow=2)
else:  # used only for local testing with SQLite
    engine = create_engine(DATABASE_URL)

DEBUG_DIR = "debug_output"
BD_TZ = timezone(timedelta(hours=6))
REF_START = date(2026, 3, 1)      # DOMMR/BOFR did not exist before this; not requested earlier
PROBE_DEFAULT = "2026-06-15"      # a normal working day older than the default page window

PAGES = {
    "call_money": "https://www.bb.org.bd/en/index.php/monetaryactivity/call_money_market",
    "ref_rate":   "https://www.bb.org.bd/en/index.php/monetaryactivity/money_market_ref_rate",
    "repo":       "https://www.bb.org.bd/en/index.php/financialactivity/interbankrepo",
    "fx_spot":    "https://www.bb.org.bd/en/index.php/fxmarket/interbank_fxmarket",
}
SEARCHABLE = ["call_money", "ref_rate", "repo"]   # pages that have the date search box

MONTHS = ["January", "February", "March", "April", "May", "June", "July",
          "August", "September", "October", "November", "December"]


def display_text(d):      # 3 January, 2023
    return f"{d.day} {MONTHS[d.month - 1]}, {d.year}"


def slash_text(d):        # 03/01/2023
    return d.strftime("%d/%m/%Y")


# Possible formats for the text typed into the date box; the first one that works is used.
FORMATS = {
    "D Month, YYYY":  display_text,
    "DD Month, YYYY": lambda d: f"{d.day:02d} {MONTHS[d.month - 1]}, {d.year}",
    "DD-MM-YYYY":     lambda d: d.strftime("%d-%m-%Y"),
    "YYYY-MM-DD":     lambda d: d.isoformat(),
    "DD/MM/YYYY":     slash_text,
    "DD-MON-YY":      lambda d: d.strftime("%d-%b-%y").upper(),
}

# ---------------------------------------------------------------- SQL
SQL = {
    "call_money": text("""
        INSERT INTO public.call_money
        (data_date, product, maturity_days, amount_cr, rate_high, rate_low, rate_avg, deals, scraped_at)
        VALUES (:d, :product, :maturity_days, :amount, :high, :low, :avg, :deals, now())
        ON CONFLICT (data_date, product, maturity_days) DO UPDATE SET
          amount_cr = EXCLUDED.amount_cr,
          rate_high = EXCLUDED.rate_high,
          rate_low = EXCLUDED.rate_low,
          rate_avg = EXCLUDED.rate_avg,
          deals = EXCLUDED.deals,
          scraped_at = EXCLUDED.scraped_at;
    """),
    "ref_rate": text("""
        INSERT INTO public.bb_money_market_ref
        ("Data_Date","Rate_Type","Product","Amount_Cr","Rate","Deals")
        VALUES (:d,:rate_type,:product,:amount,:rate,:deals)
        ON CONFLICT ("Data_Date","Rate_Type","Product") DO UPDATE SET
          "Amount_Cr"=EXCLUDED."Amount_Cr","Rate"=EXCLUDED."Rate","Deals"=EXCLUDED."Deals";
    """),
    "repo": text("""
        INSERT INTO public.bb_interbank_repo
        ("Data_Date","Transactions","Total_Amount_Cr","Tenor_Range","Rate_Range","Rate_Low","Rate_High","WA_Rate")
        VALUES (:d,:trans,:amount,:tenor,:rate_range,:rate_low,:rate_high,:wa)
        ON CONFLICT ("Data_Date") DO UPDATE SET
          "Transactions"=EXCLUDED."Transactions","Total_Amount_Cr"=EXCLUDED."Total_Amount_Cr",
          "Tenor_Range"=EXCLUDED."Tenor_Range","Rate_Range"=EXCLUDED."Rate_Range",
          "Rate_Low"=EXCLUDED."Rate_Low","Rate_High"=EXCLUDED."Rate_High","WA_Rate"=EXCLUDED."WA_Rate";
    """),
    "fx_spot": text("""
        INSERT INTO public.bb_fx_spot ("Data_Date","Deals","Volume_USD_m","Highest","Lowest","WAR")
        VALUES (:d,:deals,:volume,:high,:low,:war)
        ON CONFLICT ("Data_Date") DO UPDATE SET
          "Deals"=EXCLUDED."Deals","Volume_USD_m"=EXCLUDED."Volume_USD_m","Highest"=EXCLUDED."Highest",
          "Lowest"=EXCLUDED."Lowest","WAR"=EXCLUDED."WAR";
    """),
}
LOG_SQL = text("""
    INSERT INTO public.bb_scrape_log ("Page","Data_Date","Rows") VALUES (:page,:d,:rows)
    ON CONFLICT ("Page","Data_Date") DO UPDATE SET "Rows"=EXCLUDED."Rows", checked_at=CURRENT_TIMESTAMP;
""")


def _maturity_days(text_val):
    """'1 Day(/s)' -> 1, '105 Day(/s)' -> 105."""
    m = re.search(r"(\d+)", str(text_val))
    return int(m.group(1)) if m else None


def upsert(key, rows):
    if not rows:
        return
    if key == "call_money":
        rows = [dict(r, maturity_days=_maturity_days(r["maturity"])) for r in rows]
    with engine.begin() as conn:
        conn.execute(SQL[key], rows)


def log_done(key, d, n):
    with engine.begin() as conn:
        conn.execute(LOG_SQL, {"page": key, "d": d, "rows": n})


def load_done(keys):
    with engine.connect() as conn:
        res = conn.execute(text('SELECT "Page","Data_Date" FROM public.bb_scrape_log'))
        out = set()
        for page, d in res.fetchall():
            if page in keys:
                out.add((page, d if isinstance(d, date) else datetime.strptime(str(d)[:10], "%Y-%m-%d").date()))
        return out


# ---------------------------------------------------------------- parsing
DATE_HDR = re.compile(r"^\d{1,2}\s+[A-Za-z]+,\s*\d{4}$")
SLASH_DATE = re.compile(r"^\d{1,2}/\d{1,2}/\d{4}$")


def to_float(s):
    try:
        return float(str(s).replace(",", "").strip())
    except Exception:
        return None


def to_int(s):
    v = to_float(s)
    return int(v) if v is not None else None


def parse_text_date(s):
    return datetime.strptime(re.sub(r"\s+", " ", s.strip()), "%d %B, %Y").date()


def parse_slash_date(s):
    return datetime.strptime(s.strip(), "%d/%m/%Y").date()


def cells_of(tr):
    return [c.get_text(" ", strip=True) for c in tr.find_all("td")]


def _all_tables(html):
    return BeautifulSoup(html, "html.parser").find_all("table")


def parse_call_money(html, default_date=None):
    rows = []
    for table in _all_tables(html):
        cur = default_date
        for tr in table.find_all("tr"):
            c = cells_of(tr)
            if len(c) == 1 and DATE_HDR.match(c[0]):
                cur = parse_text_date(c[0])
                continue
            if len(c) >= 7 and cur and c[0] and to_float(c[2]) is not None:
                rows.append({"d": cur, "product": c[0], "maturity": c[1], "amount": to_float(c[2]),
                             "high": to_float(c[3]), "low": to_float(c[4]), "avg": to_float(c[5]),
                             "deals": to_int(c[6])})
    return rows


def parse_ref_rate(html, default_date=None):
    soup = BeautifulSoup(html, "html.parser")
    rows = []
    for idx, table in enumerate(soup.find_all("table")):
        prev = table.find_previous_sibling()
        label = (prev.get_text(" ", strip=True) if prev else "").upper()
        rate_type = "BOFR" if "BOFR" in label else "DOMMR" if "DOMMR" in label else ("DOMMR" if idx == 0 else "BOFR")
        cur = default_date
        for tr in table.find_all("tr"):
            c = cells_of(tr)
            if len(c) == 1 and DATE_HDR.match(c[0]):
                cur = parse_text_date(c[0])
                continue
            if len(c) >= 4 and cur and c[0] and to_float(c[2]) is not None:
                rows.append({"d": cur, "rate_type": rate_type, "product": c[0],
                             "amount": to_float(c[1]), "rate": to_float(c[2]), "deals": to_int(c[3])})
    return rows


def parse_repo(html, default_date=None):
    rows = []
    for table in _all_tables(html):
        for tr in table.find_all("tr"):
            c = cells_of(tr)
            if len(c) >= 6 and SLASH_DATE.match(c[0]):
                nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", c[4])]
                rows.append({"d": parse_slash_date(c[0]), "trans": to_int(c[1]), "amount": to_float(c[2]),
                             "tenor": c[3], "rate_range": c[4],
                             "rate_low": min(nums) if nums else None, "rate_high": max(nums) if nums else None,
                             "wa": to_float(c[5])})
    return rows


def parse_fx_spot(html, default_date=None):
    rows = []
    for table in _all_tables(html):
        for tr in table.find_all("tr"):
            c = cells_of(tr)
            if len(c) >= 6 and SLASH_DATE.match(c[0]):
                rows.append({"d": parse_slash_date(c[0]), "deals": to_int(c[1]), "volume": to_float(c[2]),
                             "high": to_float(c[3]), "low": to_float(c[4]), "war": to_float(c[5])})
    return rows


PARSERS = {"call_money": parse_call_money, "ref_rate": parse_ref_rate,
           "repo": parse_repo, "fx_spot": parse_fx_spot}


# ---------------------------------------------------------------- browser helpers
def settle(page):
    try:
        page.wait_for_load_state("networkidle", timeout=20000)
    except Exception:
        pass
    page.wait_for_timeout(1000)


def open_default(page, key, extra_wait_ms=0):
    page.goto(PAGES[key], timeout=60000, wait_until="domcontentloaded")
    settle(page)
    try:   # the tables are filled in by the page after it loads, so wait for the real one
        page.wait_for_selector("#sortableTable" if key == "fx_spot" else "table", timeout=20000)
    except Exception:
        pass
    page.wait_for_timeout(1500 + extra_wait_ms)
    return page.content()


def open_and_search(page, key, d, fmt):
    """Open the page, type the date into the date box, press Search, return the result HTML."""
    page.goto(PAGES[key], timeout=60000, wait_until="domcontentloaded")
    settle(page)
    box = page.locator("input.datepicker-here, input[name*='date' i], input[id*='date' i]").first
    if box.count() == 0:
        raise RuntimeError("no date input found on the page")
    box.evaluate(
        """(el, v) => { el.removeAttribute('readonly'); el.value = v;
             el.dispatchEvent(new Event('input', {bubbles: true}));
             el.dispatchEvent(new Event('change', {bubbles: true})); }""",
        FORMATS[fmt](d),
    )
    page.wait_for_timeout(500)
    btn = page.locator("input[name='submit'], button[type='submit'], input[type='submit']")
    if btn.count() > 0:
        btn.first.click()
    else:
        page.evaluate("() => { const f = document.querySelector('form'); if (f) f.submit(); }")
    settle(page)
    return page.content()


def html_shows_date(html, d):
    body = re.sub(r"\s+", " ", BeautifulSoup(html, "html.parser").get_text(" "))
    return display_text(d) in body or slash_text(d) in body


def find_format(page, key, d, forced=None):
    for name in ([forced] if forced else list(FORMATS)):
        try:
            html = open_and_search(page, key, d, name)
            if html_shows_date(html, d):
                return name
        except Exception as e:
            print(f"    [{key}] format '{name}': {e}", flush=True)
    return None


def describe_inputs(page):
    return page.evaluate("""() => ({
        inputs: Array.from(document.querySelectorAll('input, select, button')).map(el => ({
            tag: el.tagName, type: el.type || '', id: el.id || '', name: el.name || '',
            cls: el.className || '', placeholder: el.placeholder || '', readonly: !!el.readOnly,
            value: (el.value || '').slice(0, 40) })),
        forms: Array.from(document.forms).map(f => ({id: f.id, action: f.action, method: f.method})) })""")


def new_browser(p):
    browser = p.chromium.launch(headless=True, args=[
        "--disable-blink-features=AutomationControlled", "--no-sandbox", "--disable-setuid-sandbox"])
    ctx = browser.new_context(
        user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
        viewport={"width": 1920, "height": 1080}, locale="en-US", timezone_id="Asia/Dhaka")
    ctx.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined});")
    return browser, ctx.new_page()


# ---------------------------------------------------------------- modes
BLOCK_WORDS = ["access denied", "forbidden", "captcha", "too many requests", "just a moment",
               "attention required", "temporarily blocked", "rate limit"]


def looks_blocked(html):
    low = (html or "").lower()
    return any(w in low for w in BLOCK_WORDS)


def diagnose(html):
    soup = BeautifulSoup(html or "", "html.parser")
    body = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))
    title = soup.title.get_text(strip=True) if soup.title else None
    return (f"html={len(html or '')} chars | tables={len(soup.find_all('table'))} | title={title!r} | "
            f"blocked-looking={looks_blocked(html)} | page text starts: {body[:150]!r}")


def make_snapshot_saver(limit=4):
    count = [0]

    def save(page, html, label):
        if count[0] >= limit:
            return
        try:
            os.makedirs(DEBUG_DIR, exist_ok=True)
            with open(f"{DEBUG_DIR}/{label}.html", "w", encoding="utf-8") as f:
                f.write(html or page.content())
            page.screenshot(path=f"{DEBUG_DIR}/{label}.png", full_page=True)
            count[0] += 1
            print(f"  saved {DEBUG_DIR}/{label}.html/.png", flush=True)
        except Exception as e:
            print(f"  (could not save snapshot: {e})", flush=True)
    return save


def run_latest(page, keys):
    total, empties = 0, []
    save_snapshot = make_snapshot_saver()
    for key in keys:
        rows, html = [], ""
        for attempt in (1, 2):                      # second try waits longer, in case the table loads late
            try:
                html = open_default(page, key, extra_wait_ms=0 if attempt == 1 else 6000)
                rows = PARSERS[key](html)
                if rows:
                    break
            except Exception as e:
                print(f"[{key}] ERROR (attempt {attempt}): {str(e).splitlines()[0][:200]}", flush=True)
        if rows:
            upsert(key, rows)
            dates = sorted({r["d"] for r in rows})
            print(f"[{key}] {len(rows)} rows ({dates[0]} .. {dates[-1]})", flush=True)
            total += len(rows)
        else:
            empties.append(key)
            print(f"[{key}] 0 rows (EMPTY) | {diagnose(html)}", flush=True)
            save_snapshot(page, html, f"empty_{key}")
    if total == 0 or empties:
        print(f"ERROR: no rows from: {', '.join(empties)} - marking the run as FAILED "
              f"(see the debug files attached to the run).", flush=True)
        sys.exit(1)


def run_probe(page, keys, d):
    os.makedirs(DEBUG_DIR, exist_ok=True)
    print(f"PROBE for {d} (nothing is written to the database)\n", flush=True)
    for key in keys:
        print(f"== {key}", flush=True)
        fmt = find_format(page, key, d)
        html = page.content()
        with open(f"{DEBUG_DIR}/{key}.html", "w", encoding="utf-8") as f:
            f.write(html)
        page.screenshot(path=f"{DEBUG_DIR}/{key}.png", full_page=True)
        if not fmt:
            print("   NO date format worked. Inputs on the page:", flush=True)
            page.goto(PAGES[key], timeout=60000, wait_until="domcontentloaded")
            settle(page)
            print(describe_inputs(page), flush=True)
            continue
        rows = PARSERS[key](html, default_date=d)
        mine = [r for r in rows if r["d"] == d]
        print(f"   date box format that works: '{fmt}' | rows on page: {len(rows)} | rows for {d}: {len(mine)}", flush=True)
        if mine:
            print("   sample:", mine[0], flush=True)


def daterange(d_from, d_to):
    d = d_from
    while d <= d_to:
        if d.weekday() not in (4, 5):          # Bangladesh weekend: Friday, Saturday
            yield d
        d += timedelta(days=1)


def fetch_for_date(page, key, d, fmt):         # separate function so it can be stubbed in tests
    return open_and_search(page, key, d, fmt)


def run_backfill(page, keys, d_from, d_to, forced_fmt, deadline, delay):
    formats = {}
    for key in keys:
        probe_day = date.fromisoformat(PROBE_DEFAULT)
        formats[key] = find_format(page, key, probe_day, forced_fmt)
        if not formats[key]:
            raise RuntimeError(f"No working date format for '{key}'. Run the workflow with mode=probe and look at the log.")
        print(f"  {key}: date box format = '{formats[key]}'", flush=True)

    done = load_done(set(keys))
    days = list(daterange(d_from, d_to))
    print(f"Backfill {d_from} -> {d_to}: {len(days)} working days; already logged: {len(done)}", flush=True)
    stopped_early = False
    for i, d in enumerate(days, 1):
        counts, error = {}, False
        for key in keys:
            if (key, d) in done:
                continue
            if key == "ref_rate" and d < REF_START:
                continue
            ok = False
            for attempt in (1, 2):
                try:
                    html = fetch_for_date(page, key, d, formats[key])
                    rows = PARSERS[key](html, default_date=d)
                    upsert(key, rows)
                    n = sum(1 for r in rows if r["d"] == d)
                    log_done(key, d, n)
                    counts[key] = n
                    ok = True
                    break
                except Exception as e:
                    print(f"  {d} [{key}] attempt {attempt}: {e}", flush=True)
                    time.sleep(2)
            error = error or not ok
            time.sleep(delay)
        if counts or error:
            print(f"[{i}/{len(days)}] {d} {counts}{'  (error - will retry on next run)' if error else ''}", flush=True)
        if time.time() > deadline:
            print("Time limit reached - stopping. Run again to continue where it stopped.", flush=True)
            stopped_early = True
            break
    if not stopped_early:
        print("Backfill finished.", flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", default="latest", choices=["latest", "backfill", "probe"])
    ap.add_argument("--from", dest="d_from", default="")
    ap.add_argument("--to", dest="d_to", default="")
    ap.add_argument("--pages", default="")
    ap.add_argument("--format", default="")
    ap.add_argument("--delay", type=float, default=1.0)
    ap.add_argument("--max-minutes", type=float, default=330)
    args = ap.parse_args()

    requested = [k.strip() for k in args.pages.split(",") if k.strip()] if args.pages else []
    for k in requested:
        if k not in PAGES:
            raise SystemExit(f"Unknown page '{k}'. Choose from: {', '.join(PAGES)}")

    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser, page = new_browser(p)
        try:
            if args.mode == "latest":
                run_latest(page, requested or list(PAGES))
            elif args.mode == "probe":
                d = date.fromisoformat(args.d_from or PROBE_DEFAULT)
                run_probe(page, [k for k in (requested or SEARCHABLE) if k in SEARCHABLE], d)
            else:
                today = datetime.now(BD_TZ).date()
                d_from = date.fromisoformat(args.d_from or "2022-09-12")
                d_to = date.fromisoformat(args.d_to) if args.d_to else today
                keys = [k for k in (requested or SEARCHABLE) if k in SEARCHABLE]
                run_backfill(page, keys, d_from, d_to, args.format or None,
                             time.time() + args.max_minutes * 60, args.delay)
        finally:
            browser.close()


if __name__ == "__main__":
    main()
