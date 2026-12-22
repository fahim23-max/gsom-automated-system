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

# ---------------------------------------------------------------- next-day yield prediction
# A bond's spread to the fitted curve (how rich/cheap it trades) tends to partly persist and
# partly fade back toward the curve from one trading day to the next. Fit how much, pooled
# across every bond and date (too little history for any one ISIN to fit on its own), then use
# it to predict tomorrow's market yield for every row: predicted yield = today's curve fit +
# predicted next-day spread.
#
# Liquidity tag: a bond's spread doesn't move in a vacuum - under tight call money, cheap bonds
# tend to get cheaper and rich ones richer (same mechanism behind the bond-auction liquidity
# adjustment in forecast_engine.py), so the call-money level as of today is added as a second
# regressor alongside today's spread. Its own coefficient is only trusted if it's statistically
# significant (|t|>2) on top of the persistence term - an in-sample RMSE-vs-baseline comparison
# doesn't work here (OLS always fits in-sample at least as well as either naive baseline by
# construction, even on pure noise), so a proper t-statistic is used instead, same fix as the
# bond-auction liquidity adjustment.
def _ols_with_tstats(X, y):
    n, k = X.shape
    XtX_inv = np.linalg.pinv(X.T @ X)
    beta = XtX_inv @ X.T @ y
    resid = y - X @ beta
    dof = n - k
    sigma2 = np.sum(resid ** 2) / dof if dof > 0 else np.inf
    se = np.sqrt(np.clip(np.diag(XtX_inv) * sigma2, 0, None))
    t = np.divide(beta, se, out=np.zeros_like(beta), where=se > 0)
    return beta, t

rc_sorted = rich_cheap.sort_values(["isin", "curve_date"]).copy()
rc_sorted["next_spread_bp"] = rc_sorted.groupby("isin")["spread_bp"].shift(-1)
rc_sorted["next_curve_date"] = rc_sorted.groupby("isin")["curve_date"].shift(-1)
# only keep pairs that are genuinely consecutive trading days for that bond (gap of a few
# calendar days at most), so a bond that went quiet for weeks isn't treated as "one day later"
gap_days = (pd.to_datetime(rc_sorted["next_curve_date"]) - pd.to_datetime(rc_sorted["curve_date"])).dt.days
pairs = rc_sorted[gap_days.between(1, 4) & rc_sorted["next_spread_bp"].notna()]

cm = pd.read_sql("SELECT data_date, rate_avg FROM public.call_money WHERE product = 'Overnight'", engine)
cm["data_date"] = pd.to_datetime(cm["data_date"])
cm = cm.dropna().sort_values("data_date").reset_index(drop=True)

def cm_before(d):
    """Most recent call-money reading on or before date d (no future leak)."""
    d = pd.Timestamp(d)
    i = cm["data_date"].searchsorted(d, side="right") - 1
    return float(cm["rate_avg"].iloc[i]) if i >= 0 and len(cm) else np.nan

MIN_PAIRS_FOR_FIT = 30
MIN_PAIRS_FOR_LIQ = 60       # need more data before trusting a second regressor
beta_liq = 0.0
cm_mean = np.nan
if len(pairs) >= MIN_PAIRS_FOR_FIT:
    x, y = pairs["spread_bp"].values, pairs["next_spread_bp"].values
    beta, alpha = np.polyfit(x, y, 1)
    rmse_fit = np.sqrt(np.mean((y - (alpha + beta * x)) ** 2))
    rmse_persist = np.sqrt(np.mean((y - x) ** 2))      # "tomorrow's spread = today's" (beta=1, alpha=0)
    rmse_revert = np.sqrt(np.mean((y - 0) ** 2))       # "tomorrow it's back at fair value" (beta=0)
    print(f"next-day spread fit: beta={beta:.3f} alpha={alpha:.2f}bp  n={len(pairs)}  "
          f"RMSE fit={rmse_fit:.1f}bp vs persist={rmse_persist:.1f}bp vs full-reversion={rmse_revert:.1f}bp")

    if len(pairs) >= MIN_PAIRS_FOR_LIQ and len(cm):
        cm_vals = pairs["curve_date"].map(cm_before)
        mask = cm_vals.notna()
        if mask.sum() >= MIN_PAIRS_FOR_LIQ:
            cm_mean = float(cm_vals[mask].mean())
            X = np.column_stack([np.ones(mask.sum()), x[mask.values], cm_vals[mask].values - cm_mean])
            (alpha2, beta2, beta_liq2), tstats = _ols_with_tstats(X, y[mask.values])
            if abs(tstats[2]) > 2:
                alpha, beta, beta_liq = alpha2, beta2, beta_liq2
                print(f"  + liquidity tag: {beta_liq:+.2f}bp per 1pt call rate above avg "
                      f"{cm_mean:.2f}% (t={tstats[2]:.2f}, n={mask.sum()}) - kept")
            else:
                print(f"  liquidity term tested (t={tstats[2]:.2f}, n={mask.sum()}) - not significant, dropped")
else:
    beta, alpha = 1.0, 0.0   # not enough paired history yet: fall back to "spread persists unchanged"
    print(f"next-day spread fit: only {len(pairs)} paired observations (<{MIN_PAIRS_FOR_FIT}) - "
          f"using naive persistence (beta=1, alpha=0) until more history accumulates")

if beta_liq and len(cm):
    rich_cheap["cm_now"] = rich_cheap["curve_date"].map(cm_before)
    liq_shift = np.where(rich_cheap["cm_now"].notna(), beta_liq * (rich_cheap["cm_now"] - cm_mean), 0.0)
else:
    liq_shift = 0.0

rich_cheap["pred_spread_bp"] = (alpha + beta * rich_cheap["spread_bp"] + liq_shift).round(1)
rich_cheap["pred_yield"] = (rich_cheap["fit_yield"] + rich_cheap["pred_spread_bp"] / 100).round(4)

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

# ---------------------------------------------------------------- write
curve.to_sql("curve_daily", engine, schema=None if engine.dialect.name == "sqlite" else "public",
             if_exists="replace", index=False, chunksize=1000, method="multi")
av.to_sql("auction_vs_curve", engine, schema=None if engine.dialect.name == "sqlite" else "public",
          if_exists="replace", index=False, chunksize=1000, method="multi")
rich_cheap.to_sql("bond_rich_cheap", engine, schema=None if engine.dialect.name == "sqlite" else "public",
                  if_exists="replace", index=False, chunksize=2000, method="multi")
print(f"curve_daily: {len(curve)} days | auction_vs_curve: {len(av)} | bond_rich_cheap: {len(rich_cheap)}")
print("latest curve:", curve.iloc[-1][["curve_date", "y_2", "y_5", "y_10", "y_20", "rmse_bp"]].to_dict())

# ---------------------------------------------------------------- forecasts that learn (forecast_engine.py)
# Freezes forecasts for upcoming calendar auctions, adds results as they arrive, and rebuilds the back-test.
import traceback
import forecast_engine
try:
    forecast_engine.update_log(engine)
except Exception:
    traceback.print_exc()
    raise
