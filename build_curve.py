"""
build_curve.py  -  runs daily in GitHub Actions after the GSOM scrapers.

Reads   public.daily_securities        (GSOM bonds, from scraper.py)
        public.treasury_auctions       (BB auction results, ~20 yrs, cleaned)
Writes  public.curve_daily             one fitted yield curve per trading day
        public.bond_rich_cheap         each bond's yield vs the curve (bp)
        public.auction_vs_curve        each auction's cut-off vs the day-before curve

Needs the DATABASE_URL environment variable (same secret the scrapers use).
"""
import os, re
import numpy as np
import pandas as pd
from sqlalchemy import create_engine

url = os.environ["DATABASE_URL"]
if url.startswith("postgres://"):
    url = url.replace("postgres://", "postgresql://", 1)
engine = create_engine(url)

TENORS = [0.5, 1, 2, 3, 5, 7, 10, 15, 20]


def ns_basis(t, lam):
    x = np.asarray(t, float) / lam
    f1 = (1 - np.exp(-x)) / x
    return np.column_stack([np.ones_like(x), f1, f1 - np.exp(-x)])


def ns_yield(t, b0, b1, b2, lam):
    x = np.asarray(t, float) / lam
    f1 = (1 - np.exp(-x)) / x
    return b0 + b1 * f1 + b2 * (f1 - np.exp(-x))


# ---------------------------------------------------------------- bonds
b = pd.read_sql(
    'SELECT "ISIN", "Securities Name", "Maturity/ Expiry Date", "Coupon Rate", '
    '"Remaining Maturity", "Market Yield", "Market Price", '
    '"Outstanding BDT (in Mill)", "Data_Date" FROM public.daily_securities',
    engine,
)
b.columns = ["ISIN", "Name", "Maturity", "Coupon", "RemMat", "Yield", "Price", "OutstandingMn", "Date"]
for c in ["Coupon", "RemMat", "Yield", "Price", "OutstandingMn"]:
    b[c] = pd.to_numeric(b[c], errors="coerce")
b["Date"] = pd.to_datetime(b["Date"])
b = b.dropna(subset=["RemMat", "Yield"]).sort_values(["Date", "RemMat"])

# skip Fri/Sat and snapshots identical to the previous day (scraper carry-forward)
skip, prev = set(), None
for d, g in b.groupby("Date"):
    snap = g[["ISIN", "Yield", "Price"]].sort_values("ISIN").reset_index(drop=True)
    if d.day_of_week in (4, 5) or (prev is not None and snap.equals(prev)):
        skip.add(d)
    prev = snap
fixed = b[~b["Date"].isin(skip) & ~b["Name"].str.contains("FRTB", na=False)]

curve_rows, rc = [], []
for d, g in fixed.groupby("Date"):
    g = g[(g.RemMat > 0.05) & (g.Yield > 0)]
    if len(g) < 10:
        continue
    t, y = g.RemMat.values, g.Yield.values
    w = np.sqrt(np.clip(g.OutstandingMn.fillna(1).values, 1, None))
    best = None
    for lam in np.linspace(0.3, 10, 98):
        X = ns_basis(t, lam)
        beta, *_ = np.linalg.lstsq(X * w[:, None], y * w, rcond=None)
        err = np.sum(w * (y - X @ beta) ** 2)
        if best is None or err < best[0]:
            best = (err, lam, beta)
    _, lam, beta = best
    fit = ns_basis(t, lam) @ beta
    row = dict(curve_date=d.date(), n_bonds=len(g), beta0=beta[0], beta1=beta[1],
               beta2=beta[2], lam=lam, rmse_bp=round(float(np.sqrt(np.mean((y - fit) ** 2)) * 100), 1))
    for T, v in zip(TENORS, ns_basis(TENORS, lam) @ beta):
        row[f"y_{str(T).replace('.', '_')}"] = round(float(v), 4)
    curve_rows.append(row)
    out = g[["ISIN", "Name", "RemMat", "Coupon", "Yield", "Price", "OutstandingMn"]].copy()
    out.insert(0, "curve_date", d.date())
    out["fit_yield"] = fit.round(4)
    out["spread_bp"] = ((y - fit) * 100).round(1)
    rc.append(out)

curve = pd.DataFrame(curve_rows)
curve["slope_2s10s_bp"] = ((curve.y_10 - curve.y_2) * 100).round(1)
rich_cheap = pd.concat(rc)
rich_cheap.columns = [c.lower() for c in rich_cheap.columns]

# ---------------------------------------------------------------- auctions
AUCTIONS_TABLE = os.environ.get("AUCTIONS_TABLE", "treasury_auctions")
a = pd.read_sql(f"SELECT * FROM public.{AUCTIONS_TABLE}", engine)
a["AuctionDate"] = pd.to_datetime(a["Issue_Date"], dayfirst=True, errors="coerce")
a = a.dropna(subset=["AuctionDate"])
a["AuctionDate"] = a["AuctionDate"].astype("datetime64[ns]")
for c in ["Face_Value_Received", "Face_Value_Accepted", "Cut_Off_Yield", "Bids_Received"]:
    a[c] = pd.to_numeric(a[c], errors="coerce")
a["_k"] = a["ISIN"].fillna(a["Securities_Name"].str.extract(r"^(\d+\s*(?:days|yr))")[0])
a = a.sort_values("id").drop_duplicates(["_k", "Issue_Date", "Face_Value_Accepted", "Cut_Off_Yield"], keep="last")


def rem_from_name(s):
    s = str(s)
    m = re.search(r"Re-issuanc\w*:\s*([\d.]+)", s)
    if m:
        return float(m.group(1))
    m = re.match(r"\s*(\d+)\s*days", s)
    if m:
        return int(m.group(1)) / 365
    m = re.match(r"\s*0?(\d+)\s*yr", s)
    return float(m.group(1)) if m else np.nan


a["RemYrs"] = a["Securities_Name"].map(rem_from_name)
mat = pd.to_datetime(b.drop_duplicates("ISIN").set_index("ISIN")["Maturity"], format="%d-%b-%Y", errors="coerce")
m = a["ISIN"].map(mat)
a.loc[m.notna(), "RemYrs"] = ((m - a["AuctionDate"]).dt.days / 365.25)[m.notna()]
a["Type"] = np.where(a["Securities_Name"].str.contains("Bill", na=False), "Bill", "Bond")
a["Bucket"] = a["Securities_Name"].str.extract(r"^\s*0?(\d+\s*(?:days|yr))")[0].str.replace(" ", " ")

c = curve.copy()
c["curve_date"] = pd.to_datetime(c["curve_date"]).astype("datetime64[ns]")
a = a[a["AuctionDate"] > c["curve_date"].min()].sort_values("AuctionDate")
a = pd.merge_asof(a, c, left_on="AuctionDate", right_on="curve_date", allow_exact_matches=False)
a["CurveYield"] = ns_yield(a.RemYrs, a.beta0, a.beta1, a.beta2, a.lam).round(4)
a.loc[a["Securities_Name"].str.contains("FRT", na=False), "CurveYield"] = np.nan  # floating rate

b["Date"] = b["Date"].astype("datetime64[ns]")
mk = b[["ISIN", "Date", "Yield"]].rename(columns={"Date": "MktDate", "Yield": "SameISIN_MktYield"}).sort_values("MktDate")
a = pd.merge_asof(a.sort_values("AuctionDate"), mk, left_on="AuctionDate", right_on="MktDate",
                  by="ISIN", allow_exact_matches=False)
low = pd.to_numeric(a["Range_Yields_Accepted"].astype(str).str.split("-").str[0], errors="coerce")
av = pd.DataFrame({
    "auction_date": a["AuctionDate"].dt.date,
    "isin": a["ISIN"],
    "securities_name": a["Securities_Name"],
    "type": a["Type"],
    "bucket": a["Bucket"],
    "rem_yrs": a["RemYrs"].round(3),
    "bids_received": a["Bids_Received"],
    "face_value_received": a["Face_Value_Received"],
    "face_value_accepted": a["Face_Value_Accepted"],
    "bid_to_cover": (a["Face_Value_Received"] / a["Face_Value_Accepted"]).round(2),
    "accepted_low": low,
    "cut_off_yield": a["Cut_Off_Yield"],
    "accepted_range_bp": ((a["Cut_Off_Yield"] - low) * 100).round(1),
    "curve_date": a["curve_date"].dt.date,
    "curve_yield": a["CurveYield"],
    "cutoff_vs_curve_bp": ((a["Cut_Off_Yield"] - a["CurveYield"]) * 100).round(1),
    "same_isin_mkt_yield": a["SameISIN_MktYield"],
    "cutoff_vs_same_isin_bp": ((a["Cut_Off_Yield"] - a["SameISIN_MktYield"]) * 100).round(1),
})

# ---------------------------------------------------------------- upcoming auction forecasts
# notified_amounts.csv (in the repo, next to this script) holds Bangladesh Bank's monthly
# auction calendar: auction_date,type,tenor,isin,maturity_date,coupon,notified_cr
cal_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "notified_amounts.csv")
forecast = pd.DataFrame()
if os.path.exists(cal_path):
    cal = pd.read_csv(cal_path, dtype={"isin": str})
    cal["auction_date"] = pd.to_datetime(cal["auction_date"]).astype("datetime64[ns]")
    cal["maturity_date"] = pd.to_datetime(cal["maturity_date"], errors="coerce")
    days = cal["tenor"].astype(str).str.extract(r"(\d+)\s*days")[0].astype(float)
    cal["rem_yrs"] = np.where(cal["maturity_date"].notna(),
                              (cal["maturity_date"] - cal["auction_date"]).dt.days / 365.25, days / 365)

    def band(r):
        return "0-3y" if r < 3 else "3-7y" if r < 7 else "7-12y" if r < 12 else "12y+"

    hist = av.copy()
    hist["auction_date"] = pd.to_datetime(hist["auction_date"])
    since = hist["auction_date"].max() - pd.Timedelta(days=900)          # roughly the last 2.5 years
    bonds_hist = hist[(hist["type"] == "Bond") & hist["cutoff_vs_curve_bp"].notna() & (hist["auction_date"] >= since)].copy()
    bonds_hist["band"] = bonds_hist["rem_yrs"].map(band)
    bq = bonds_hist.groupby("band")["cutoff_vs_curve_bp"].quantile([.25, .5, .75]).unstack()

    # bills: change in cut-off between consecutive auctions of the same tenor
    bills_hist = hist[hist["type"] == "Bill"].sort_values("auction_date").copy()
    bills_hist["chg_bp"] = bills_hist.groupby("bucket")["cut_off_yield"].diff() * 100
    bill_q = bills_hist[bills_hist["auction_date"] >= since]["chg_bp"].quantile([.25, .5, .75])
    last_bill = bills_hist.groupby("bucket").tail(1).set_index("bucket")

    cs = c.sort_values("curve_date")
    mk_all = b[["ISIN", "Date", "Yield"]].sort_values("Date")
    rows = []
    for _, r in cal.iterrows():
        before = cs[cs["curve_date"] < r["auction_date"]]
        cv = before.iloc[-1] if len(before) else cs.iloc[-1]
        out = dict(auction_date=r["auction_date"].date(), type=r["type"], tenor=r["tenor"], isin=r.get("isin"),
                   rem_yrs=round(float(r["rem_yrs"]), 2), notified_cr=r["notified_cr"], curve_date=cv["curve_date"].date(),
                   curve_yield=np.nan, same_isin_mkt_yield=np.nan, low=np.nan, central=np.nan, high=np.nan,
                   method="")
        if isinstance(r.get("isin"), str):
            m_isin = mk_all[(mk_all["ISIN"] == r["isin"]) & (mk_all["Date"] < r["auction_date"])]
            if len(m_isin):
                out["same_isin_mkt_yield"] = float(m_isin.iloc[-1]["Yield"])
        if r["type"] == "Bond":
            cy = float(ns_yield(r["rem_yrs"], cv["beta0"], cv["beta1"], cv["beta2"], cv["lam"]))
            q = bq.loc[band(r["rem_yrs"])]
            out.update(curve_yield=round(cy, 4), low=round(cy + q[.25] / 100, 4), central=round(cy + q[.5] / 100, 4),
                       high=round(cy + q[.75] / 100, 4), method="curve + past spread (same maturity band)")
        elif r["type"] == "Bill":
            key = re.sub(r"\s+", " ", str(r["tenor"]).strip())
            if key in last_bill.index:
                lc = float(last_bill.loc[key, "cut_off_yield"])
                out.update(low=round(lc + bill_q[.25] / 100, 4), central=round(lc + bill_q[.5] / 100, 4),
                           high=round(lc + bill_q[.75] / 100, 4), method=f"last {key} cut-off + typical change")
        else:
            out["method"] = "floating rate: no forecast"
        rows.append(out)
    forecast = pd.DataFrame(rows)

    # attach the actual result once the auction has happened (results are listed by settlement date)
    act = av.copy()
    act["auction_date"] = pd.to_datetime(act["auction_date"])
    forecast["actual_cutoff"] = np.nan
    forecast["accepted_cr"] = np.nan
    for i, r in forecast.iterrows():
        d0 = pd.Timestamp(r["auction_date"])
        win = act[(act["auction_date"] >= d0) & (act["auction_date"] <= d0 + pd.Timedelta(days=3))]
        if isinstance(r["isin"], str):
            hit = win[win["isin"] == r["isin"]]
        else:
            hit = win[win["bucket"] == re.sub(r"\s+", " ", str(r["tenor"]).strip())]
        if len(hit):
            forecast.loc[i, "actual_cutoff"] = hit.iloc[0]["cut_off_yield"]
            forecast.loc[i, "accepted_cr"] = hit.iloc[0]["face_value_accepted"]
    forecast["miss_bp"] = ((forecast["actual_cutoff"] - forecast["central"]) * 100).round(1)
    print(f"auction_forecast: {len(forecast)} rows")
else:
    print("notified_amounts.csv not found - skipping auction forecasts")

# ---------------------------------------------------------------- write
curve.to_sql("curve_daily", engine, schema=None if engine.dialect.name == "sqlite" else "public",
             if_exists="replace", index=False, chunksize=1000, method="multi")
av.to_sql("auction_vs_curve", engine, schema=None if engine.dialect.name == "sqlite" else "public",
          if_exists="replace", index=False, chunksize=1000, method="multi")
if not forecast.empty:
    forecast.to_sql("auction_forecast", engine, schema=None if engine.dialect.name == "sqlite" else "public",
                    if_exists="replace", index=False, method="multi")
rich_cheap.to_sql("bond_rich_cheap", engine, schema=None if engine.dialect.name == "sqlite" else "public",
                  if_exists="replace", index=False, chunksize=2000, method="multi")
print(f"curve_daily: {len(curve)} days | auction_vs_curve: {len(av)} | bond_rich_cheap: {len(rich_cheap)}")
print("latest curve:", curve.iloc[-1][["curve_date", "y_2", "y_5", "y_10", "y_20", "rmse_bp"]].to_dict())
