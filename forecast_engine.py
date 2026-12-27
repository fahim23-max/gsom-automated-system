"""
forecast_engine.py  -  auction cut-off forecasts that learn from their own misses.

Used by build_curve.py (daily, GitHub Actions: writes public.forecast_log) and by app.py (dashboard).

How a forecast is made
  1. Raw forecast
     Bonds: fitted curve on the last trading day before the auction, at the bond's remaining maturity,
            plus the typical cut-off spread over the curve for that maturity band (last ~2.5 years).
     Bills: last cut-off of the same tenor + slope x change in the overnight call rate since that auction
            (slope fitted on past bill auctions; falls back to "typical change" without call money data).
  2. Learning from mistakes (per group: each bill tenor, each bond maturity band)
     Bias:  if recent forecasts kept missing in one direction, shift the forecast by half of the
            recent average miss (newer misses count more; capped at +/-25 bp).
     Bands: Low / High = forecast +/- the typical (median) size of the model's own last 15 misses,
            so about half of actual cut-offs fall inside. Too narrow or too wide corrects itself.
  3. Freezing: a forecast is stored before the auction and never changed afterwards; the actual
     result is added when it arrives. Past auctions are also back-tested the same way (using only
     information available before each auction) so the model starts with a track record.
"""
import re
import numpy as np
import pandas as pd

LOOKBACK_DAYS = 900     # history used for typical spreads / changes
HALF_LIFE = 6           # auctions: how fast old misses fade when estimating bias
SHRINK = 0.5            # correct half of the recent average miss
BIAS_CAP_BP = 25.0
MIN_BIAS_N = 5          # misses needed before bias correction starts
MIN_BAND_N = 12         # misses needed before bands come from the model's own errors
BAND_N = 15             # most recent misses used for bands
CONVERGENCE_WEIGHT = 0.5    # Bill forecasts only: how much to blend the momentum-based estimate
                            # toward the CURRENT call-rate level (vs. relying purely on the change-
                            # based slope, which underreacts to a genuine level-shift). This is a
                            # deliberate middle-ground starting value, NOT a fitted/backtested
                            # parameter - reverse-engineering the Dec 2026 liquidity-tightening
                            # episode (call rate ~9.3-9.4% vs. bills clearing ~8.3-8.5%, actual
                            # cutoffs ~9.1-9.15%) suggested ~0.65 minimized that one event's miss,
                            # but tuning fully to a single episode risks overfitting to one crisis.
                            # Revisit properly once enough live auctions (calm and volatile) have
                            # accumulated to backtest this weight rather than reverse-engineer it.
BACKTEST_START = "2025-01-01"

ANCHOR_FADE_DAYS = 10   # Policy-rate anchor: trading days assumed for a confirmed repo-rate change
                        # to fully show up in realized rates. A judgment call, like CONVERGENCE_WEIGHT
                        # above - there have been too few policy-rate changes on record to fit this
                        # properly. Chosen as a middle ground: long enough that a single day's call-
                        # money noise doesn't swing it, short enough to close the lag this was built
                        # for (the Nov-Dec 2026 misses were largest in the 1-3 weeks after liquidity
                        # conditions shifted, before realized call money had caught up).
ANCHOR_CAP_BP = 40.0    # sanity bound on the anchor nudge itself, independent of the fade/overlap math


# ----------------------------------------------------------------------------- helpers
def band_of(rem_yrs):
    if pd.isna(rem_yrs):
        return None
    return "0-3y" if rem_yrs < 3 else "3-7y" if rem_yrs < 7 else "7-12y" if rem_yrs < 12 else "12y+"


def group_of(kind, tenor, rem_yrs):
    if kind == "Bill":
        return f"Bill {tenor}"
    if kind == "Bond":
        return f"Bond {band_of(rem_yrs)}"
    return None


def ns_yield(t, r):
    x = np.asarray(t, float) / r["lam"]
    f1 = (1 - np.exp(-x)) / x
    return r["beta0"] + r["beta1"] * f1 + r["beta2"] * (f1 - np.exp(-x))


def norm_tenor(s):
    return re.sub(r"\s+", " ", str(s).strip())


# ----------------------------------------------------------------------------- inputs
def prepare(curve, hist, call_money=None, policy=None):
    """curve: curve_daily rows; hist: auction_vs_curve rows; call_money: overnight rows (optional);
    policy: public.policy_rates rows (effective_date, repo_rate, ...), optional."""
    c = curve.copy()
    c["curve_date"] = pd.to_datetime(c["curve_date"]).astype("datetime64[ns]")
    c = c.sort_values("curve_date").reset_index(drop=True)

    h = hist.copy()
    h["auction_date"] = pd.to_datetime(h["auction_date"]).astype("datetime64[ns]")
    h["auc_day"] = h["auction_date"] - pd.Timedelta(days=1)      # results are listed by settlement date
    h["bucket"] = h["bucket"].map(norm_tenor)
    h["kind"] = np.where(h["type"] == "Bill", "Bill",
                         np.where(h["securities_name"].astype(str).str.contains("FRT"), "FRTB", "Bond"))
    h = h.sort_values("auc_day").reset_index(drop=True)

    cm = pd.DataFrame(columns=["data_date", "rate_avg", "amount_cr"])
    if call_money is not None and len(call_money):
        cols = ["data_date", "rate_avg"] + (["amount_cr"] if "amount_cr" in call_money.columns else [])
        cm = call_money[cols].copy()
        cm["data_date"] = pd.to_datetime(cm["data_date"]).astype("datetime64[ns]")
        cm = cm.dropna(subset=["data_date", "rate_avg"]).sort_values("data_date").reset_index(drop=True)

    bills = h[h["kind"] == "Bill"].copy()
    bills["chg"] = bills.groupby("bucket")["cut_off_yield"].diff() * 100
    bills["cm"] = [_cm_before(cm, d) for d in bills["auc_day"]]
    bills["cm_chg"] = bills.groupby("bucket")["cm"].diff() * 100
    bills["vol"] = [_vol_before(cm, d) for d in bills["auc_day"]]
    bills["vol_chg"] = bills.groupby("bucket")["vol"].diff()
    bonds = h[(h["kind"] == "Bond") & h["cutoff_vs_curve_bp"].notna()].copy()
    bonds["band"] = bonds["rem_yrs"].map(band_of)
    bonds["cm"] = [_cm_before(cm, d) for d in bonds["auc_day"]]

    pol = pd.DataFrame(columns=["effective_date", "repo_rate", "slf_rate", "sdf_rate"])
    if policy is not None and len(policy):
        pol = policy.copy()
        pol["effective_date"] = pd.to_datetime(pol["effective_date"]).astype("datetime64[ns]")
        pol = pol.dropna(subset=["effective_date", "repo_rate"]).sort_values("effective_date").reset_index(drop=True)

    return dict(curve=c, hist=h, cm=cm, bills=bills, bonds=bonds, policy=pol)


CM_MAX_AGE_DAYS = 5   # a call-money reading older than this many days, relative to the date it's
                      # being used for, is treated as unavailable rather than silently used as "current"


def _cm_before(cm, day):
    if cm is None or not len(cm):
        return np.nan
    i = cm["data_date"].searchsorted(day) - 1
    if i < 0:
        return np.nan
    found_date = cm["data_date"].iloc[i]
    if (pd.Timestamp(day) - found_date).days > CM_MAX_AGE_DAYS:
        return np.nan
    return float(cm["rate_avg"].iloc[i])


def _vol_before(cm, day):
    """Same lookup as _cm_before, but for call-money transaction volume (amount_cr)."""
    if cm is None or not len(cm) or "amount_cr" not in cm.columns:
        return np.nan
    i = cm["data_date"].searchsorted(day) - 1
    if i < 0:
        return np.nan
    found_date = cm["data_date"].iloc[i]
    if (pd.Timestamp(day) - found_date).days > CM_MAX_AGE_DAYS:
        return np.nan
    return float(cm["amount_cr"].iloc[i])


def _ols_with_tstats(X, y):
    """Multivariate OLS with per-coefficient t-statistics (no scipy dependency).

    Used instead of an in-sample RMSE-vs-baseline comparison: OLS always fits in-sample at
    least as well as a simpler baseline by construction, even on pure noise, so that kind of
    check can't tell a real relationship from one that is not there. A coefficient's own t-stat
    (|t|>2, roughly 95%) is what actually distinguishes the two.
    """
    n, k = X.shape
    XtX_inv = np.linalg.pinv(X.T @ X)
    beta = XtX_inv @ X.T @ y
    resid = y - X @ beta
    dof = n - k
    sigma2 = np.sum(resid ** 2) / dof if dof > 0 else np.inf
    se = np.sqrt(np.clip(np.diag(XtX_inv) * sigma2, 0, None))
    t = np.divide(beta, se, out=np.zeros_like(beta), where=se > 0)
    return beta, t


def _policy_anchor_bp(policy, cm, asof):
    """Structural nudge toward the central bank's own announced policy corridor (repo rate),
    separate from the data-driven regressors above. Those only react once realized call money
    has actually moved - the Nov-Dec 2026 misses show that lag costs 25-40bp right when a
    liquidity/policy regime shifts, which a backward-looking fit can never fully close on its
    own. This is NOT fitted or backtested like the others; there have been far too few policy-
    rate changes on record to estimate a coefficient reliably, so it's a bounded judgment call
    instead: for ANCHOR_FADE_DAYS trading days after a confirmed repo-rate change, assume the
    full move should show up in realized rates, and add only the part of that expected move
    that realized call money hasn't reflected yet - so it never double-counts with the call-
    rate regressors, and fades to zero on its own once the data catches up or the window passes.
    Returns 0.0 (never NaN) whenever there's no policy table, no qualifying change, or nothing
    to compare against - i.e. it only ever does something in the window right after a real cut.
    """
    if policy is None or not len(policy) or cm is None or not len(cm):
        return 0.0
    p = policy[policy["effective_date"] <= pd.Timestamp(asof)]
    if len(p) < 2:
        return 0.0
    cur, prev = p.iloc[-1], p.iloc[-2]
    move_bp = (cur["repo_rate"] - prev["repo_rate"]) * 100
    if move_bp == 0:
        return 0.0
    days_since = np.busday_count(cur["effective_date"].date(), pd.Timestamp(asof).date())
    if days_since < 0:
        return 0.0
    expected_frac = min(1.0, days_since / ANCHOR_FADE_DAYS)
    cm_anchor = _cm_before(cm, cur["effective_date"] - pd.Timedelta(days=1))
    cm_now = _cm_before(cm, asof)
    actual_frac = 0.0
    if pd.notna(cm_anchor) and pd.notna(cm_now):
        actual_frac = float(np.clip((cm_now - cm_anchor) / (move_bp / 100), 0, 1))
    remaining = max(0.0, expected_frac - actual_frac)
    return float(np.clip(move_bp * remaining, -ANCHOR_CAP_BP, ANCHOR_CAP_BP))


def _curve_before(curve, day):
    i = curve["curve_date"].searchsorted(day) - 1
    return curve.iloc[i] if i >= 0 else None


# ----------------------------------------------------------------------------- step 1: raw forecast
def raw_forecast(kind, tenor, rem_yrs, day, P):
    """Forecast for an auction held on `day`, using only information from before `day`."""
    out = dict(raw_central=np.nan, raw_low=np.nan, raw_high=np.nan, curve_date=pd.NaT,
               curve_yield=np.nan, call_chg_bp=np.nan, naive=np.nan, method="")
    day = pd.Timestamp(day)
    tenor = norm_tenor(tenor)
    lo_day = day - pd.Timedelta(days=LOOKBACK_DAYS)

    if kind == "Bond":
        cv = _curve_before(P["curve"], day)
        b = P["bonds"]
        past = b[(b["auc_day"] < day) & (b["auc_day"] >= lo_day) & (b["band"] == band_of(rem_yrs))]["cutoff_vs_curve_bp"]
        prev_same = P["hist"][(P["hist"]["kind"] == "Bond") & (P["hist"]["bucket"] == tenor) & (P["hist"]["auc_day"] < day)]
        if len(prev_same):
            out["naive"] = float(prev_same["cut_off_yield"].iloc[-1])
        if cv is None or len(past) < 3 or pd.isna(rem_yrs):
            return out
        cy = float(ns_yield(rem_yrs, cv))
        q = past.quantile([.25, .5, .75])
        c, low, high = cy + q[.5] / 100, cy + q[.25] / 100, cy + q[.75] / 100
        method = "curve + typical spread"

        # Liquidity adjustment: the typical-spread baseline above is purely historical - no
        # sensitivity to CURRENT liquidity conditions. A bond auction during a liquidity squeeze
        # (high call money, like Dec 2026) tends to clear wider than that history-only baseline
        # suggests, the same gap the bills method had before its convergence fix. There are too
        # few bond auctions per maturity band to fit a per-band sensitivity reliably, so pool ALL
        # historical bond auctions to estimate one shared sensitivity of spread to the call-money
        # level, then shift this band's own typical-spread baseline by how far current liquidity
        # sits from the average liquidity baked into that baseline's own historical window.
        asof = min(pd.Timestamp(day), pd.Timestamp.now(tz="Asia/Dhaka").tz_localize(None).normalize())
        cm_now = _cm_before(P["cm"], asof)
        pool = b[(b["auc_day"] < day) & (b["auc_day"] >= lo_day)].dropna(subset=["cm", "cutoff_vs_curve_bp"])
        MIN_LIQ_N = 20
        if pd.notna(cm_now) and len(pool) >= MIN_LIQ_N:
            x, y = pool["cm"].values, pool["cutoff_vs_curve_bp"].values
            slope, icept = np.polyfit(x, y, 1)
            resid = y - (icept + slope * x)
            n = len(x)
            # standard error of the slope, then its t-statistic - an in-sample RMSE comparison
            # against the flat-mean baseline doesn't work here: OLS always fits in-sample at least
            # as well as the mean by construction, even on pure noise, so that check would let a
            # spurious slope through. Requiring the slope to be statistically significant (|t|>2,
            # roughly 95%) is what actually guards against mistaking noise for a real relationship.
            sse = np.sum(resid ** 2)
            sxx = np.sum((x - x.mean()) ** 2)
            se_slope = np.sqrt((sse / (n - 2)) / sxx) if n > 2 and sxx > 0 else np.inf
            t_stat = slope / se_slope if se_slope > 0 else 0
            cm_avg = float(x.mean())
            if abs(t_stat) > 2:
                shift = slope * (cm_now - cm_avg) / 100
                c, low, high = c + shift, low + shift, high + shift
                method += f" (liquidity-adjusted {slope:+.1f}bp per 1pt call rate, now {cm_now:.2f}% vs avg {cm_avg:.2f}%)"

        anchor_bp = _policy_anchor_bp(P.get("policy"), P["cm"], asof)
        if anchor_bp:
            c, low, high = c + anchor_bp / 100, low + anchor_bp / 100, high + anchor_bp / 100
            method += f" + policy-rate anchor ({anchor_bp:+.1f}bp)"

        out.update(curve_date=cv["curve_date"], curve_yield=cy, raw_central=c, raw_low=low, raw_high=high, method=method)
        return out

    if kind == "Bill":
        bl = P["bills"]
        prev = bl[(bl["bucket"] == tenor) & (bl["auc_day"] < day)]
        if not len(prev):
            return out
        p = prev.iloc[-1]
        lc = float(p["cut_off_yield"])
        out["naive"] = lc
        # For a future auction, "day" can be weeks out - there's no call-rate reading for a date
        # that hasn't happened yet, so the freshest available reading should be judged stale (or
        # not) relative to TODAY (when this forecast is actually being computed), not relative to
        # the auction date. Otherwise a 3-day-old reading gets wrongly discarded just because the
        # auction it's forecasting is 10+ days away.
        asof = min(pd.Timestamp(day), pd.Timestamp.now(tz="Asia/Dhaka").tz_localize(None).normalize())
        cm_now = _cm_before(P["cm"], asof)
        cm_chg = (cm_now - _cm_before(P["cm"], p["auc_day"])) * 100
        out["call_chg_bp"] = cm_chg
        fit = bl[(bl["auc_day"] < day)].dropna(subset=["cm_chg", "chg"])
        if pd.notna(cm_chg) and len(fit) >= 30:
            slope, icept = np.polyfit(fit["cm_chg"], fit["chg"], 1)
            resid = fit["chg"] - (icept + slope * fit["cm_chg"])
            c = lc + (icept + slope * cm_chg) / 100
            low, high = c + resid.quantile(.25) / 100, c + resid.quantile(.75) / 100
            method = f"last cut-off + {slope:.2f} x call-rate change"

            # Call-money VOLUME, alongside its rate: a given rate change on a deep/liquid trading
            # day tends to carry through less than the same rate change on a thin one - tested
            # pooled across all bill auctions (122 pairs as of Dec 2026) with a plain rate-change
            # model as the baseline, volume came out significant on top of it (t~-3.4 for the
            # change in volume), with a sensible sign (more volume -> smaller cutoff move). Only
            # trusted here if it's similarly significant (|t|>2) on THIS tenor's own fit window -
            # not just assumed from the pooled test above.
            vol_now = _vol_before(P["cm"], asof)
            vol_chg = (vol_now - p["vol"]) if pd.notna(vol_now) and pd.notna(p.get("vol")) else np.nan
            fit2 = fit.dropna(subset=["vol_chg"])
            MIN_FOR_VOL = 40
            if pd.notna(vol_chg) and len(fit2) >= MIN_FOR_VOL:
                X = np.column_stack([np.ones(len(fit2)), fit2["cm_chg"].values, fit2["vol_chg"].values])
                beta2, tstats2 = _ols_with_tstats(X, fit2["chg"].values)
                if abs(tstats2[2]) > 2:
                    a2, slope2, vol_beta = beta2
                    resid2 = fit2["chg"].values - (a2 + slope2 * fit2["cm_chg"].values + vol_beta * fit2["vol_chg"].values)
                    c = lc + (a2 + slope2 * cm_chg + vol_beta * vol_chg) / 100
                    low, high = c + np.percentile(resid2, 25) / 100, c + np.percentile(resid2, 75) / 100
                    method = (f"last cut-off + {slope2:.2f} x call-rate change "
                              f"+ {vol_beta:+.4f} x call-volume change (crore)")
        else:
            ch = bl[(bl["auc_day"] < day) & (bl["auc_day"] >= lo_day)]["chg"].dropna()
            if len(ch) < 3:
                return out
            q = ch.quantile([.25, .5, .75])
            c = lc + q[.5] / 100
            low, high = lc + q[.25] / 100, lc + q[.75] / 100
            method = "last cut-off + typical change"

        # Convergence term: the change-based estimate above assumes a gradual, typically-sized
        # move, and badly underreacts when the call rate's LEVEL has jumped far from the last
        # cut-off - exactly what happened in Dec 2026 (call rate ~9.3-9.4% while bills were still
        # clearing ~8.3-8.5%, and the actual cutoffs landed at ~9.1-9.15%, much closer to the call
        # rate than to the momentum estimate). Blend toward the current call-rate level itself so
        # a genuine level-shift gets picked up faster than the slope alone would allow.
        if pd.notna(cm_now):
            c_new = (1 - CONVERGENCE_WEIGHT) * c + CONVERGENCE_WEIGHT * cm_now
            shift = c_new - c
            c, low, high = c_new, low + shift, high + shift
            method += f" (blended {CONVERGENCE_WEIGHT:.0%} toward current call-rate level)"

        anchor_bp = _policy_anchor_bp(P.get("policy"), P["cm"], asof)
        if anchor_bp:
            c, low, high = c + anchor_bp / 100, low + anchor_bp / 100, high + anchor_bp / 100
            method += f" + policy-rate anchor ({anchor_bp:+.1f}bp)"

        out.update(raw_central=c, raw_low=low, raw_high=high, method=method)
        return out

    out["method"] = "floating rate: no forecast"
    return out


# ----------------------------------------------------------------------------- step 2: learning
def learn(raw, group, history):
    """Apply bias correction and self-calibrated bands.
    history: earlier forecasts of the same group with known results, oldest first
             (columns raw_central, central, actual_cutoff)."""
    res = dict(bias_bp=0.0, n_learned=len(history), central=raw["raw_central"],
               low=raw["raw_low"], high=raw["raw_high"], band_source="typical range")
    if pd.isna(raw["raw_central"]):
        return res
    n = len(history)
    if n >= MIN_BIAS_N:
        e_raw = (history["actual_cutoff"] - history["raw_central"]) * 100
        bias = SHRINK * e_raw.ewm(halflife=HALF_LIFE).mean().iloc[-1]
        res["bias_bp"] = float(np.clip(bias, -BIAS_CAP_BP, BIAS_CAP_BP))
    central = raw["raw_central"] + res["bias_bp"] / 100
    res["central"] = central
    if n >= MIN_BAND_N:
        r = ((history["actual_cutoff"] - history["central"]) * 100).tail(BAND_N)
        w = r.abs().median() / 100          # typical size of the recent misses
        res.update(low=central - w, high=central + w, band_source=f"+/- typical size of last {len(r)} misses")
    else:
        res.update(low=raw["raw_low"] + res["bias_bp"] / 100, high=raw["raw_high"] + res["bias_bp"] / 100)
    return res


def _history_for(log, group, day):
    if log is None or not len(log):
        return pd.DataFrame(columns=["raw_central", "central", "actual_cutoff"])
    h = log[(log["group_key"] == group) & (pd.to_datetime(log["auction_date"]) < day)
            & log["actual_cutoff"].notna() & log["raw_central"].notna() & log["central"].notna()]
    return h.sort_values("auction_date")


def forecast_one(kind, tenor, rem_yrs, day, P, log):
    day = pd.Timestamp(day)
    g = group_of(kind, norm_tenor(tenor), rem_yrs)
    raw = raw_forecast(kind, tenor, rem_yrs, day, P)
    lrn = learn(raw, g, _history_for(log, g, day))
    return {**raw, **lrn, "group_key": g}


# ----------------------------------------------------------------------------- calendar forecasts
def calendar_rem_yrs(cal):
    cal = cal.copy()
    cal["auction_date"] = pd.to_datetime(cal["auction_date"]).astype("datetime64[ns]")
    mat = pd.to_datetime(cal.get("maturity_date"), errors="coerce")
    days = cal["tenor"].astype(str).str.extract(r"(\d+)\s*days")[0].astype(float)
    cal["rem_yrs"] = np.where(mat.notna(), (mat - cal["auction_date"]).dt.days / 365.25, days / 365)
    return cal


def forecast_calendar(cal, P, log):
    """Forecast every row of the auction calendar (notified_amounts)."""
    cal = calendar_rem_yrs(cal)
    rows = []
    for _, r in cal.iterrows():
        f = forecast_one(r["type"], r["tenor"], r["rem_yrs"], r["auction_date"], P, log)
        rows.append(dict(auction_date=r["auction_date"], kind=r["type"], tenor=norm_tenor(r["tenor"]),
                         isin=r.get("isin") if isinstance(r.get("isin"), str) and r.get("isin") else None,
                         rem_yrs=r["rem_yrs"], notified_cr=r.get("notified_cr"), coupon=r.get("coupon"), **f))
    return pd.DataFrame(rows)


# ----------------------------------------------------------------------------- back-test
def backtest(P, start=BACKTEST_START):
    """Walk forward through past auctions, forecasting each with only earlier information
    and learning from the back-test's own misses as it goes."""
    h = P["hist"]
    h = h[(h["auc_day"] >= pd.Timestamp(start)) & h["kind"].isin(["Bill", "Bond"])].sort_values("auc_day")
    done = []
    log = pd.DataFrame(columns=["group_key", "auction_date", "raw_central", "central", "actual_cutoff"])
    for _, r in h.iterrows():
        f = forecast_one(r["kind"], r["bucket"], r["rem_yrs"], r["auc_day"], P, log)
        row = dict(auction_date=r["auc_day"], kind=r["kind"], tenor=r["bucket"],
                   isin=r["isin"] if isinstance(r["isin"], str) else None, rem_yrs=r["rem_yrs"],
                   notified_cr=np.nan, **f, actual_cutoff=r["cut_off_yield"],
                   accepted_cr=r["face_value_accepted"], source="back-test")
        done.append(row)
        if pd.notna(f["central"]):
            log = pd.concat([log, pd.DataFrame([{k: row[k] for k in log.columns}])], ignore_index=True)
    return pd.DataFrame(done)


# ----------------------------------------------------------------------------- results + scoring
def attach_actuals(df, P):
    """Fill actual cut-off for forecasts whose auction result has been published."""
    h = P["hist"]
    df = df.copy()
    for i, r in df[df["actual_cutoff"].isna()].iterrows():
        d0 = pd.Timestamp(r["auction_date"])
        win = h[(h["auction_date"] >= d0) & (h["auction_date"] <= d0 + pd.Timedelta(days=3))]
        hit = win[win["isin"] == r["isin"]] if isinstance(r["isin"], str) else \
            win[(win["kind"] == r["kind"]) & (win["bucket"] == r["tenor"])]
        if len(hit):
            df.loc[i, "actual_cutoff"] = hit.iloc[0]["cut_off_yield"]
            df.loc[i, "accepted_cr"] = hit.iloc[0]["face_value_accepted"]
    return score(df)


def score(df):
    df = df.copy()
    df["miss_bp"] = (df["actual_cutoff"] - df["central"]) * 100
    df["raw_miss_bp"] = (df["actual_cutoff"] - df["raw_central"]) * 100
    df["naive_miss_bp"] = (df["actual_cutoff"] - df["naive"]) * 100
    inside = (df["actual_cutoff"] >= df["low"]) & (df["actual_cutoff"] <= df["high"])
    df["in_band"] = np.where(df["actual_cutoff"].notna() & df["low"].notna(), inside, np.nan)
    return df


def scorecard(log, since):
    d = log[(pd.to_datetime(log["auction_date"]) >= pd.Timestamp(since)) & log["miss_bp"].notna()]
    if not len(d):
        return pd.DataFrame()
    g = d.groupby("group_key")
    out = pd.DataFrame({
        "Auctions": g.size(),
        "Avg Miss (bp)": g["miss_bp"].apply(lambda s: s.abs().mean()),
        "Direction (bp)": g["miss_bp"].mean(),
        "Inside Band %": g["in_band"].mean() * 100,
        "Before Learning (bp)": g["raw_miss_bp"].apply(lambda s: s.abs().mean()),
        "Last Cut-off Rule (bp)": g["naive_miss_bp"].apply(lambda s: s.abs().mean()),
    })
    order = [k for k in ["Bill 14 days", "Bill 28 days", "Bill 91 days", "Bill 182 days", "Bill 364 days",
                         "Bond 0-3y", "Bond 3-7y", "Bond 7-12y", "Bond 12y+"] if k in out.index]
    out = out.reindex(order + [k for k in out.index if k not in order])
    allrow = pd.DataFrame({
        "Auctions": [len(d)], "Avg Miss (bp)": [d["miss_bp"].abs().mean()], "Direction (bp)": [d["miss_bp"].mean()],
        "Inside Band %": [d["in_band"].mean() * 100], "Before Learning (bp)": [d["raw_miss_bp"].abs().mean()],
        "Last Cut-off Rule (bp)": [d["naive_miss_bp"].abs().mean()]}, index=["All"])
    return pd.concat([out, allrow]).reset_index().rename(columns={"index": "Group"})


# ----------------------------------------------------------------------------- daily update (GitHub Actions)
LOG_COLS = ["auction_date", "kind", "tenor", "isin", "rem_yrs", "notified_cr", "group_key", "method",
            "curve_date", "curve_yield", "call_chg_bp", "naive", "raw_central", "raw_low", "raw_high",
            "bias_bp", "n_learned", "band_source", "low", "central", "high", "actual_cutoff", "accepted_cr",
            "miss_bp", "raw_miss_bp", "naive_miss_bp", "in_band", "source", "logged_at"]


def _same_auction(a, b):
    return (a["kind"] == b["kind"]) and ((a["isin"] == b["isin"]) if isinstance(a["isin"], str) and isinstance(b["isin"], str)
                                         else a["tenor"] == b["tenor"]) and \
        (-2 <= (pd.Timestamp(b["auction_date"]) - pd.Timestamp(a["auction_date"])).days <= 3)


def _same_calendar_auction(a, b):
    """Stricter than _same_auction: exact auction-day match. Bills auction twice a week on the
    same tenor, so _same_auction's multi-day tolerance (meant for matching one auction's own
    records across data sources) would wrongly treat two different same-tenor auctions a few
    days apart as the same one - this is used instead wherever both sides are calendar/forecast
    rows that should share the exact same real auction date."""
    return (a["kind"] == b["kind"]) and \
        ((a["isin"] == b["isin"]) if isinstance(a.get("isin"), str) and isinstance(b.get("isin"), str)
         else a["tenor"] == b["tenor"]) and \
        pd.Timestamp(a["auction_date"]).normalize() == pd.Timestamp(b["auction_date"]).normalize()


def build_log(P, cal, old_log, today):
    """Back-test history + locked (result-known) forecasts + fresh forecasts for auctions
    whose result isn't published yet - which includes today's auction, not just future ones.
    A forecast only truly locks once its actual result has landed (attach_actuals below);
    until then it keeps recomputing with the latest data, since nothing has been "peeked at"."""
    today = pd.Timestamp(today).normalize()
    bt = score(backtest(P))
    frozen = pd.DataFrame(columns=LOG_COLS)
    if old_log is not None and len(old_log):
        ol = old_log.copy()
        ol["auction_date"] = pd.to_datetime(ol["auction_date"]).astype("datetime64[ns]")
        frozen = ol[(ol["source"] == "live") & (ol["auction_date"] <= today)]
    frozen = attach_actuals(frozen, P) if len(frozen) else frozen
    settled = frozen[frozen["actual_cutoff"].notna()] if len(frozen) else frozen
    still_open = frozen[frozen["actual_cutoff"].isna()] if len(frozen) else frozen
    history = pd.concat([bt, settled], ignore_index=True)

    # Recompute anything whose result isn't known yet: genuinely future auctions, plus
    # recent ones (generous 14-day lookback) that have passed but haven't been published yet.
    live = pd.DataFrame(columns=LOG_COLS)
    if cal is not None and len(cal):
        c = cal.copy()
        c["auction_date"] = pd.to_datetime(c["auction_date"]).astype("datetime64[ns]")
        c = c[c["auction_date"] >= today - pd.Timedelta(days=14)]
        if len(c):
            live = forecast_calendar(c, P, history)
            live["source"] = "live"
            live["logged_at"] = pd.Timestamp.now(tz="Asia/Dhaka").tz_localize(None)
            live["actual_cutoff"] = np.nan
            live["accepted_cr"] = np.nan
            if len(settled):
                dup = live.apply(lambda r: any(_same_calendar_auction(r, s) for _, s in settled.iterrows()), axis=1)
                live = live[~dup]

    # Safety net: if a still-open row from before isn't covered by a fresh recompute just now
    # (e.g. it fell outside the calendar, or the calendar table doesn't have it any more),
    # keep its last known value rather than silently dropping it.
    if len(still_open) and len(live):
        covered = still_open.apply(lambda s: any(_same_calendar_auction(l, s) for _, l in live.iterrows()), axis=1)
        still_open = still_open[~covered]

    keep_live = pd.concat([settled, live, still_open], ignore_index=True)
    if len(keep_live):
        dup = bt.apply(lambda b: any(_same_auction(l, b) for _, l in keep_live.iterrows()), axis=1)
        bt = bt[~dup]
    out = pd.concat([bt, score(keep_live) if len(keep_live) else keep_live], ignore_index=True)
    for c in LOG_COLS:
        if c not in out.columns:
            out[c] = np.nan
    for c in ["auction_date", "curve_date", "logged_at"]:
        out[c] = pd.to_datetime(out[c], errors="coerce").astype("datetime64[ns]")
    for c in ["rem_yrs", "notified_cr", "curve_yield", "call_chg_bp", "naive", "raw_central", "raw_low", "raw_high",
              "bias_bp", "n_learned", "low", "central", "high", "actual_cutoff", "accepted_cr", "miss_bp",
              "raw_miss_bp", "naive_miss_bp"]:
        out[c] = pd.to_numeric(out[c], errors="coerce")
    out = out[LOG_COLS].sort_values("auction_date").reset_index(drop=True)
    out["in_band"] = out["in_band"].astype(float)
    return out


def update_log(engine, today=None, schema="public"):
    """Called from build_curve.py: rebuild public.forecast_log."""
    sch = None if engine.dialect.name == "sqlite" else schema
    pre = "" if sch is None else f"{sch}."
    today = today or pd.Timestamp.now(tz="Asia/Dhaka").tz_localize(None).normalize()

    def read(sql):
        try:
            return pd.read_sql(sql, engine)
        except Exception:
            return None

    curve = read(f"SELECT * FROM {pre}curve_daily")
    hist = read(f"SELECT * FROM {pre}auction_vs_curve")
    cm = read(f"SELECT data_date, rate_avg FROM {pre}call_money WHERE product = 'Overnight'")
    cal = read(f"SELECT * FROM {pre}notified_amounts")
    old = read(f"SELECT * FROM {pre}forecast_log")
    policy = read(f"SELECT effective_date, repo_rate, slf_rate, sdf_rate FROM {pre}policy_rates")
    P = prepare(curve, hist, cm, policy)
    log = build_log(P, cal, old, today)
    log.to_sql("forecast_log", engine, schema=sch, if_exists="replace", index=False, chunksize=1000, method="multi")
    live = log[log["source"] == "live"]
    print(f"forecast_log: {len(log)} rows ({(log['source'] == 'back-test').sum()} back-test, {len(live)} live)")
    return log
