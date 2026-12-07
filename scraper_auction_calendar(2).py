"""
Reads Bangladesh Bank's auction calendar page and adds the upcoming auctions to
public.notified_amounts (the calendar the dashboard and the forecasts use).

  https://www.bb.org.bd/en/index.php/monetaryactivity/auc_calendar

Rules (nothing you typed or uploaded is ever deleted):
  * T-bills: one row per auction date and tenor (91 / 182 / 364 days). If the row already exists,
    only its notified amount is updated to the official figure.
  * T-bonds: the calendar only says "5yr 2,000 Cr" (by REMAINING maturity), not which bond.
    - If that date already has a bond row (e.g. from the re-issuance PDF, with ISIN and maturity),
      it is kept as it is - it is more precise.
    - If not, a row is added with an approximate maturity (auction date + the tenor), so a forecast
      can still be made. Upload the re-issuance PDF later and the exact bond replaces nothing -
      just delete the approximate row in the dashboard if you want.
  * The auction notice page (auc_notice) gives each bond's exact remaining years and coupon.
    When a calendar bond line matches a notice (same amount, published shortly before),
    the exact maturity (auction date + remaining years) and coupon are used.
  * Only auctions from today onwards are added.

The calendar is read by its column headings (91 days, 182 days, 2 yr, 5 yr ...), not by position,
so small layout changes on the website do not break it.
"""
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone

import pandas as pd
from bs4 import BeautifulSoup

CAL_URL = "https://www.bb.org.bd/en/index.php/monetaryactivity/auc_calendar"
TABLE = "notified_amounts"
SCHEMA = "public"
CAL_COLS = ["auction_date", "type", "tenor", "isin", "maturity_date", "coupon", "notified_cr"]
BD_TZ = timezone(timedelta(hours=6))
DEBUG_DIR = "debug_output"
BLOCK_WORDS = ["testing whether you are a human", "captcha", "access denied", "forbidden",
               "too many requests", "just a moment", "attention required"]

DATE_RE = re.compile(
    r"\d{1,2}[-/. ][A-Za-z]{3,9}[-/. ,]+\d{2,4}"      # 08-Dec-2026, 08 Dec 2026, 8 December, 2026
    r"|\d{1,2}[-/.]\d{1,2}[-/.]\d{2,4}"              # 08/12/2026, 08.12.2026
    r"|[A-Za-z]{3,9}\.?\s+\d{1,2},?\s+\d{4}"         # December 8, 2026
)
BILL_RE = re.compile(r"(\d{2,3})\s*-?\s*d(?:ays?)?\b", re.I)
BOND_RE = re.compile(r"(\d{1,2})\s*-?\s*(?:years?|yrs?|y)\b", re.I)


# ----------------------------------------------------------------------------- parsing
def _cell_date(txt):
    m = DATE_RE.search(txt or "")
    if not m:
        return None
    try:
        d = pd.to_datetime(m.group(0).replace(".", "-") if re.match(r"\d{1,2}\.\d", m.group(0)) else m.group(0),
                           dayfirst=True, errors="coerce")
    except Exception:
        return None
    return None if pd.isna(d) else d.date()


def _amount(txt):
    t = (txt or "").replace(",", "").strip()
    m = re.fullmatch(r"(\d+(?:\.\d+)?)", t)
    return float(m.group(1)) if m else None


def _grid(table):
    """Table -> list of rows of cell texts, with colspan/rowspan expanded so columns line up."""
    grid, pending = [], {}   # pending[(row, col)] = text from a rowspan above
    for r, tr in enumerate(table.find_all("tr")):
        row, c = [], 0
        cells = tr.find_all(["td", "th"])
        ci = 0
        while ci < len(cells) or (r, c) in pending:
            if (r, c) in pending:
                row.append(pending.pop((r, c)))
                c += 1
                continue
            cell = cells[ci]
            ci += 1
            txt = cell.get_text(" ", strip=True)
            cs = int(cell.get("colspan", 1) or 1)
            rs = int(cell.get("rowspan", 1) or 1)
            for k in range(cs):
                row.append(txt)
                for rr in range(1, rs):
                    pending[(r + rr, c + k)] = txt
            c += cs
        grid.append(row)
    return grid


def _column_kind(label):
    """Header text -> ('Bill', '91 days') / ('Bond', '5yr') / ('FRTB', '5yr') / None."""
    low = label.lower()
    if "total" in low and not (BILL_RE.search(label) or BOND_RE.search(label)):
        return None
    m = BILL_RE.search(label)
    if m and int(m.group(1)) in (91, 182, 364):
        return ("Bill", f"{int(m.group(1))} days")
    m = BOND_RE.search(label)
    if m and 1 <= int(m.group(1)) <= 30:
        return ("FRTB" if "frtb" in low else "Bond", f"{int(m.group(1))}yr")
    return None


def _blocks_from_tables(soup):
    """Real <table> layouts: (column labels, data rows)."""
    for table in soup.find_all("table"):
        grid = _grid(table)
        header_rows, data_rows = [], []
        for row in grid:
            (data_rows if any(_cell_date(x) for x in row) else header_rows).append(row)
        if data_rows:
            ncol = max(len(r) for r in grid)
            labels = [" ".join(dict.fromkeys(h[c] for h in header_rows if c < len(h) and h[c])) for c in range(ncol)]
            yield labels, data_rows


def _blocks_from_divs(soup):
    """Layouts built from boxes (<div>/<span>) instead of a table - this is what bb.org.bd uses.
    A header row is any element whose direct children include a cell reading 'Auction Date'.
    Its data rows are the later elements (before the next header) with the same number of
    children, one of which is a date."""
    elems = list(soup.find_all(True))
    pos = {id(e): i for i, e in enumerate(elems)}

    def cells(e):
        return [k.get_text(" ", strip=True) for k in e.find_all(recursive=False)]

    headers = []
    for e in elems:
        if e.name in ("table", "thead", "tbody", "tr"):
            continue
        cs = cells(e)
        if len(cs) >= 3 and any(re.fullmatch(r"auction\s*date", c, re.I) for c in cs):
            headers.append((e, cs))
    for n, (h, labels) in enumerate(headers):
        lo = pos[id(h)]
        hi = pos[id(headers[n + 1][0])] if n + 1 < len(headers) else len(elems)
        rows = []
        for e in elems[lo + 1:hi]:
            cs = cells(e)
            if len(cs) == len(labels) and any(_cell_date(c) for c in cs):
                rows.append(cs)
        if rows:
            yield labels, rows


def parse_calendar_html(html):
    """Every (auction_date, type, tenor, notified_cr) found on the page."""
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for labels, data_rows in list(_blocks_from_tables(soup)) + list(_blocks_from_divs(soup)):
        kinds = {}
        for c, lab in enumerate(labels):
            k = _column_kind(lab)
            if k is None and re.fullmatch(r"\s*\d{1,3}\s*", lab or "") and int(lab) in (91, 182, 364):
                k = ("Bill", f"{int(lab)} days")
            if k:
                kinds[c] = k
        if not kinds:
            continue
        for row in data_rows:
            d = next((_cell_date(x) for x in row if _cell_date(x)), None)
            for c, (typ, tenor) in kinds.items():
                if c < len(row):
                    amt = _amount(row[c])
                    if amt and amt > 0:
                        out.append(dict(auction_date=d, type=typ, tenor=tenor, notified_cr=amt))
    df = pd.DataFrame(out, columns=["auction_date", "type", "tenor", "notified_cr"])
    return df.drop_duplicates(["auction_date", "type", "tenor"], keep="last").reset_index(drop=True)


NOTICE_URL = "https://www.bb.org.bd/en/index.php/monetaryactivity/auc_notice"
NOTICE_RE = re.compile(
    r"(\d{1,2}/\d{1,2}/\d{4})\s*Auction notice for Sale\s*"
    r"(?:\(\s*Re-?\s*Issue for remaining\s*([\d.]+)\s*years?\s*\)\s*)?"
    r"of\s*(\d{1,2})\s*Years?\s*(BGTB|FRTB)\s*amounting\s*BDT\s*([\d,]+(?:\.\d+)?)\s*crore"
    r"(?:\s*bearing coupon rate\s*([\d.]+)\s*%)?", re.I)


def parse_notices(html):
    """Bond auction notices: notice date, remaining years, original tenor, type, amount, coupon."""
    txt = re.sub(r"\s+", " ", BeautifulSoup(html or "", "html.parser").get_text(" "))
    out = []
    for m in NOTICE_RE.finditer(txt):
        nd, rem, ten, kind, amt, cpn = m.groups()
        out.append(dict(notice_date=pd.to_datetime(nd, dayfirst=True).date(),
                        rem_yrs=float(rem) if rem else float(ten), orig_tenor=f"{int(ten)}yr",
                        type="FRTB" if kind.upper() == "FRTB" else "Bond",
                        notified_cr=float(amt.replace(",", "")), coupon=float(cpn) if cpn else None))
    return pd.DataFrame(out, columns=["notice_date", "rem_yrs", "orig_tenor", "type", "notified_cr", "coupon"])


def match_notice(notices, d, typ, n_yrs, amount):
    """The notice for a calendar bond line: same type and amount, published up to 14 days before
    the auction, remaining maturity closest to the calendar's tenor column."""
    if notices is None or notices.empty:
        return None
    nd = pd.to_datetime(notices["notice_date"])
    c = notices[(notices["type"] == typ) & ((notices["notified_cr"] - amount).abs() < 0.5)
                & (nd <= pd.Timestamp(d) + pd.Timedelta(days=7)) & (nd >= pd.Timestamp(d) - pd.Timedelta(days=14))]
    if c.empty:
        return None
    return c.loc[(c["rem_yrs"] - n_yrs).abs().idxmin()]


# ----------------------------------------------------------------------------- merging
def _rem_yrs(row):
    mat = pd.to_datetime(row.get("maturity_date"), errors="coerce")
    if pd.isna(mat):
        m = re.match(r"(\d+)", str(row.get("tenor")))
        return float(m.group(1)) if m else None
    return (mat - pd.Timestamp(row["auction_date"])).days / 365.25


def merge_calendar(existing, found, today, notices=None):
    """Return (new table, summary). Existing rows are never removed."""
    cal = existing.reindex(columns=CAL_COLS).copy()
    for c in ["auction_date", "maturity_date"]:
        cal[c] = pd.to_datetime(cal[c], errors="coerce").dt.date
    cal["notified_cr"] = pd.to_numeric(cal["notified_cr"], errors="coerce")
    cal["coupon"] = pd.to_numeric(cal["coupon"], errors="coerce")
    found = found[pd.to_datetime(found["auction_date"]).dt.date >= today]
    added, updated = [], 0

    # bills
    for _, f in found[found["type"] == "Bill"].iterrows():
        hit = (cal["auction_date"] == f["auction_date"]) & (cal["type"] == "Bill") & (cal["tenor"] == f["tenor"])
        if hit.any():
            if not (cal.loc[hit, "notified_cr"] == f["notified_cr"]).all():
                cal.loc[hit, "notified_cr"] = f["notified_cr"]
                updated += int(hit.sum())
        else:
            added.append(dict(auction_date=f["auction_date"], type="Bill", tenor=f["tenor"], isin=None,
                              maturity_date=None, coupon=None, notified_cr=f["notified_cr"]))

    # bonds: match by date, then by nearest remaining maturity
    for d, grp in found[found["type"] != "Bill"].groupby("auction_date"):
        mine = cal[(cal["auction_date"] == d) & (cal["type"].isin(["Bond", "FRTB"]))].copy()
        mine["_rem"] = [_rem_yrs(r) for _, r in mine.iterrows()]
        free = list(mine.index)
        for _, f in grp.sort_values("tenor").iterrows():
            n = float(re.match(r"(\d+)", f["tenor"]).group(1))
            cands = [i for i in free if mine.loc[i, "type"] == f["type"] or f["type"] == "Bond"]
            if cands:
                best = min(cands, key=lambda i: abs((mine.loc[i, "_rem"] or n) - n))
                free.remove(best)
                if pd.isna(cal.loc[best, "notified_cr"]):
                    cal.loc[best, "notified_cr"] = f["notified_cr"]
                    updated += 1
                # a row this script added earlier (no ISIN, no coupon) gets the exact maturity once the notice is out
                nt = match_notice(notices, d, f["type"], n, f["notified_cr"])
                if nt is not None and not isinstance(cal.loc[best, "isin"], str) and pd.isna(cal.loc[best, "coupon"]):
                    cal.loc[best, "maturity_date"] = (pd.Timestamp(d) + pd.Timedelta(days=round(nt["rem_yrs"] * 365.25))).date()
                    cal.loc[best, "coupon"] = nt["coupon"]
                    cal.loc[best, "tenor"] = nt["orig_tenor"]
                    updated += 1
                continue
            nt = match_notice(notices, d, f["type"], n, f["notified_cr"])
            if nt is not None:   # exact: auction date + remaining years from the notice
                mat = (pd.Timestamp(d) + pd.Timedelta(days=round(nt["rem_yrs"] * 365.25))).date()
                tenor, cpn = nt["orig_tenor"], nt["coupon"]
            else:                # approximate until the notice is published
                mat = (pd.Timestamp(d) + pd.DateOffset(years=int(n))).date()
                tenor, cpn = f["tenor"], None
            added.append(dict(auction_date=d, type=f["type"], tenor=tenor, isin=None,
                              maturity_date=mat, coupon=cpn, notified_cr=f["notified_cr"]))

    if added:
        cal = pd.concat([cal, pd.DataFrame(added, columns=CAL_COLS)], ignore_index=True)
    cal = cal.sort_values(["auction_date", "type", "tenor"], na_position="last").reset_index(drop=True)
    return cal, dict(found=len(found), added=len(added), updated=updated)


# ----------------------------------------------------------------------------- fetching
def fetch_html(url=CAL_URL, must_have="auction date"):
    from playwright.sync_api import sync_playwright
    last = ""
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=["--disable-blink-features=AutomationControlled",
                                                         "--no-sandbox", "--disable-setuid-sandbox"])
        for attempt in range(3):
            ctx = browser.new_context(
                user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                           "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
                viewport={"width": 1920, "height": 1080}, locale="en-US", timezone_id="Asia/Dhaka")
            ctx.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined});")
            page = ctx.new_page()
            try:
                page.goto(url, timeout=60000, wait_until="domcontentloaded")
                try:
                    page.wait_for_load_state("networkidle", timeout=15000)
                except Exception:
                    pass
                last = page.content()
                if must_have in last.lower() and not any(w in last.lower() for w in BLOCK_WORDS):
                    ctx.close()
                    break
                print(f"Attempt {attempt + 1}: {url} not readable yet (blocked or still loading).", flush=True)
            except Exception as e:
                print(f"Attempt {attempt + 1}: {str(e).splitlines()[0][:200]}", flush=True)
            ctx.close()
            time.sleep(10 * (attempt + 1))
        browser.close()
    return last


def save_debug(html):
    try:
        os.makedirs(DEBUG_DIR, exist_ok=True)
        with open(f"{DEBUG_DIR}/auction_calendar.html", "w", encoding="utf-8") as f:
            f.write(html or "")
    except Exception:
        pass


def main():
    from sqlalchemy import create_engine, text
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise ValueError("DATABASE_URL secret is missing!")
    engine = create_engine(url, connect_args={"prepare_threshold": None})

    html = fetch_html()
    if any(w in (html or "").lower() for w in BLOCK_WORDS):
        save_debug(html)
        print("The calendar page asked for a 'human check' (captcha). Nothing changed - will try again next run.")
        sys.exit(1)
    found = parse_calendar_html(html)
    print(f"Calendar page: {len(found)} auction lines found.")
    if found.empty:
        save_debug(html)
        print("ERROR: no auctions could be read from the page (layout may have changed). Nothing changed.")
        sys.exit(1)
    print(found.to_string(index=False))

    notices = None
    try:   # optional: exact remaining maturity + coupon for the bonds
        nhtml = fetch_html(NOTICE_URL, "auction notice for sale")
        notices = parse_notices(nhtml)
        print(f"Auction notice page: {len(notices)} bond notices found.")
    except Exception as e:
        print(f"Auction notice page could not be read ({str(e)[:150]}) - bonds use approximate maturities.")

    try:
        existing = pd.read_sql(text(f"SELECT * FROM {SCHEMA}.{TABLE}"), engine)
        table_exists = True
    except Exception:
        existing, table_exists = pd.DataFrame(columns=CAL_COLS), False

    today = datetime.now(BD_TZ).date()
    cal, s = merge_calendar(existing, found, today, notices)
    print(f"Upcoming lines: {s['found']} | added: {s['added']} | amounts updated: {s['updated']}")
    if s["added"] == 0 and s["updated"] == 0:
        print("Calendar already up to date.")
        return

    with engine.begin() as conn:
        if table_exists:
            conn.execute(text(f"DELETE FROM {SCHEMA}.{TABLE}"))
        cal.to_sql(TABLE, conn, schema=SCHEMA, if_exists="append", index=False)
    print(f"Saved. Calendar now has {len(cal)} rows.")


if __name__ == "__main__":
    main()
