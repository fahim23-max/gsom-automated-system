import os
import re
import io
from datetime import timedelta
import traceback

import numpy as np
import streamlit as st
import pandas as pd
from sqlalchemy import create_engine, text

try:
    # --- PAGE CONFIGURATION ---
    st.set_page_config(
        page_title="GSOM Treasury Dashboard",
        page_icon="📈",
        layout="wide"
    )

    # --- CUSTOM CSS STYLING ---
    st.markdown("""
        <style>
        .stApp {
            background-color: #f8fafc !important;
        }
        .main .block-container {
            padding-top: 1.5rem;
            padding-bottom: 2.5rem;
        }

        /* Summary Table Styling */
        .summary-card {
            background-color: #ffffff;
            border: 1px solid #cbd5e1;
            border-radius: 8px;
            padding: 0;
            overflow: hidden;
            box-shadow: 0 1px 3px rgba(0,0,0,0.06);
            margin-top: 6px;
        }

        .summary-table {
            width: 100%;
            border-collapse: collapse;
            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
            background-color: #ffffff;
            margin: 0;
        }
        .summary-table th {
            background-color: #e2e8f0;
            color: #0f172a;
            font-weight: 700;
            text-align: center;
            padding: 8px 4px;
            border: 1px solid #cbd5e1;
            font-size: 0.82rem;
            white-space: nowrap;
        }
        .summary-table td {
            text-align: center;
            padding: 10px 4px;
            border: 1px solid #e2e8f0;
            font-size: 0.90rem;
            font-weight: 600;
            color: #0f172a;
            vertical-align: middle;
            white-space: nowrap;
        }

        .bill-header { color: #dc2626; font-weight: bold; font-size: 1.05rem; margin-bottom: 4px; text-align: center; }
        .frtb-header { color: #059669; font-weight: bold; font-size: 1.05rem; margin-bottom: 4px; text-align: center; }
        .bond-header { color: #2563eb; font-weight: bold; font-size: 1.05rem; margin-bottom: 4px; text-align: center; }

        /* Isolated Scrollable Container for Side-by-Side Tables */
        .table-container-card {
            background-color: #ffffff;
            border: 1px solid #cbd5e1;
            border-radius: 10px;
            padding: 8px 10px 14px 10px;
            margin-top: 8px;
            margin-bottom: 14px;
            overflow-x: auto;
            max-width: 100%;
            box-shadow: 0 2px 4px rgba(0,0,0,0.04);
        }

        /* Universal Styled Data Table */
        .custom-data-table {
            width: 100%;
            border-collapse: collapse;
            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
            background-color: #ffffff;
        }
        .custom-data-table th {
            background-color: #e2e8f0 !important;
            color: #000000 !important;
            font-weight: 800 !important;
            text-align: center !important;
            vertical-align: middle !important;
            padding: 8px 10px !important;
            border: 1px solid #cbd5e1 !important;
            font-size: 0.80rem !important;
            letter-spacing: 0.02em;
            white-space: nowrap !important;
        }
        .custom-data-table td {
            text-align: center !important;
            vertical-align: middle !important;
            padding: 7px 10px !important;
            border: 1px solid #e2e8f0 !important;
            font-size: 0.84rem !important;
            color: #0f172a !important;
            white-space: nowrap !important;
        }
        .custom-data-table tr:nth-child(even) {
            background-color: #f8fafc;
        }
        .custom-data-table tr:hover {
            background-color: #f1f5f9;
        }

        .custom-metric-card {
            background-color: #ffffff !important;
            border: 1px solid #e2e8f0 !important;
            border-top: 4px solid #3b82f6 !important;
            border-radius: 10px !important;
            padding: 20px !important;
            text-align: center !important;
            box-shadow: 0 4px 6px -1px rgba(0, 0, 0, 0.05), 0 2px 4px -1px rgba(0, 0, 0, 0.03) !important;
            margin-bottom: 12px !important;
        }
        .custom-metric-card.bill-card { border-top-color: #dc2626 !important; }
        .custom-metric-card.bond-card { border-top-color: #2563eb !important; }
        .custom-metric-label {
            font-size: 0.9rem !important;
            color: #64748b !important;
            font-weight: 600 !important;
            text-transform: uppercase;
            letter-spacing: 0.03em;
            margin-bottom: 8px !important;
        }
        .custom-metric-value {
            font-size: 1.8rem !important;
            color: #0f172a !important;
            font-weight: 800 !important;
            margin-bottom: 8px !important;
        }
        .custom-metric-delta {
            font-size: 0.85rem !important;
            color: #1e293b !important;
            background-color: #f1f5f9 !important;
            display: inline-block;
            padding: 4px 12px;
            border-radius: 20px;
            font-weight: 600;
            border: 1px solid #e2e8f0;
        }
        </style>
    """, unsafe_allow_html=True)

    # --- DATABASE ENGINE ---
    DATABASE_URL = os.environ.get("DATABASE_URL")
    if not DATABASE_URL:
        st.error("DATABASE_URL secret is missing from Streamlit Secrets!")
        st.stop()

    engine = create_engine(DATABASE_URL, connect_args={'prepare_threshold': None})

    # --- HTML TABLE BUILDER (SCROLLABLE CARD CONTAINER) ---
    def render_centered_html_table(df, format_dict=None):
        if df.empty:
            return "<p style='text-align:center; color:#64748b; margin-top:8px;'>No data available.</p>"

        display_df = df.copy()
        html = ['<div class="table-container-card"><table class="custom-data-table">']

        if isinstance(display_df.columns, pd.MultiIndex):
            html.append('<thead><tr>')
            html.append('<th rowspan="2" style="vertical-align: middle;">Month Year</th>')
            for top in display_df.columns.get_level_values(0).unique():
                span = sum(1 for c in display_df.columns if c[0] == top)
                html.append(f'<th colspan="{span}">{top}</th>')
            html.append('</tr>')

            html.append('<tr>')
            for col in display_df.columns:
                html.append(f'<th>{col[1]}</th>')
            html.append('</tr></thead><tbody>')

            for idx, row in display_df.iterrows():
                html.append('<tr>')
                html.append(f'<td style="font-weight:700; background-color:#f8fafc;">{idx}</td>')
                for col_name, val in row.items():
                    sub_col = col_name[1]
                    if "Yield" in sub_col:
                        val_str = f"{val:.2f}%" if pd.notnull(val) and val > 0 else "-"
                    else:
                        val_str = f"{val:,.2f}" if pd.notnull(val) and val != 0 else "-"
                    html.append(f'<td>{val_str}</td>')
                html.append('</tr>')
            html.append('</tbody></table></div>')
        else:
            html.append('<thead><tr>')
            for col in display_df.columns:
                html.append(f'<th>{col}</th>')
            html.append('</tr></thead><tbody>')
            for _, row in display_df.iterrows():
                html.append('<tr>')
                for col, val in row.items():
                    if format_dict and col in format_dict:
                        val_str = format_dict[col].format(val) if pd.notnull(val) and isinstance(val, (int, float)) else str(val)
                    else:
                        if isinstance(val, float):
                            val_str = f"{val:,.2f}" if val != 0 else "-"
                        elif isinstance(val, int):
                            val_str = f"{val}"
                        else:
                            val_str = str(val) if pd.notnull(val) and str(val).strip() != "" else "-"
                    html.append(f'<td>{val_str}</td>')
                html.append('</tr>')
            html.append('</tbody></table></div>')

        return "".join(html)

    # --- EXCEL EXPORT HELPER ---
    def to_excel_bytes(df, sheet_name):
        buffer = io.BytesIO()
        export_df = df.copy()
        for col in export_df.columns:
            if isinstance(export_df[col].dtype, pd.DatetimeTZDtype):
                export_df[col] = export_df[col].dt.tz_localize(None)
        with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
            export_df.to_excel(writer, index=False, sheet_name=sheet_name[:31])
        return buffer.getvalue()

    # --- CACHED LATEST DATE RETRIEVAL ---
    @st.cache_data(ttl=60)
    def get_latest_dates():
        q_bills = text('SELECT MAX("Data_Date")::TEXT FROM public.daily_bills')
        q_secs = text('SELECT MAX("Data_Date")::TEXT FROM public.daily_securities')
        with engine.connect() as conn:
            latest_bill = conn.execute(q_bills).scalar()
            latest_sec = conn.execute(q_secs).scalar()
        return latest_bill, latest_sec

    latest_bill_date, latest_sec_date = get_latest_dates()

    # --- FAST SINGLE-SNAPSHOT LOADER ---
    @st.cache_data(ttl=60)
    def load_snapshot(table_name, target_date_str):
        if not target_date_str:
            return pd.DataFrame()
        q = text(f'SELECT * FROM public.{table_name} WHERE "Data_Date"::DATE = :d')
        return pd.read_sql(q, engine, params={"d": str(target_date_str)})

    # --- CACHED HISTORICAL RANGE LOADER ---
    @st.cache_data(ttl=60)
    def load_historical_range(table_name, start_d, end_d):
        if not start_d or not end_d:
            return pd.DataFrame()
        q = text(f'SELECT * FROM public.{table_name} WHERE "Data_Date"::DATE BETWEEN :s AND :e ORDER BY "Data_Date" DESC')
        return pd.read_sql(q, engine, params={"s": str(start_d), "e": str(end_d)})

    # --- SUMMARY BLOCK RENDERER ---
    def render_summary_block(df, actual_date, title, header_class, include_coupon=False):
        if df.empty:
            st.markdown(f'<div class="{header_class}">{title} <span style="font-size:0.82rem; color:#64748b; font-weight:normal;">(as of {actual_date})</span></div><div class="summary-card" style="padding:16px; text-align:center; color:#64748b;">No data available.</div>', unsafe_allow_html=True)
            return

        temp_df = df.drop_duplicates(subset=["ISIN"], keep="first").copy()
        count = int(temp_df["ISIN"].nunique())

        temp_df["Outstanding_Crore"] = pd.to_numeric(
            temp_df["Outstanding BDT (in Mill)"].astype(str).str.replace(",", "", regex=False), errors="coerce"
        ).fillna(0) / 10.0
        total_crore = temp_df["Outstanding_Crore"].sum()

        temp_df["Yield_Val"] = pd.to_numeric(
            temp_df["Market Yield"].astype(str).str.replace("%", "", regex=False).str.strip(), errors="coerce"
        ).fillna(0)

        valid_yields = temp_df[temp_df["Yield_Val"] > 0]
        if not valid_yields.empty and valid_yields["Outstanding_Crore"].sum() > 0:
            weighted_yield = (valid_yields["Yield_Val"] * valid_yields["Outstanding_Crore"]).sum() / valid_yields["Outstanding_Crore"].sum()
        else:
            weighted_yield = 0.0

        if include_coupon:
            coupon_col = next((c for c in temp_df.columns if "coupon" in c.lower() and "freq" not in c.lower() and "date" not in c.lower()), None)
            if coupon_col:
                temp_df["Coupon_Val"] = pd.to_numeric(
                    temp_df[coupon_col].astype(str).str.replace("%", "", regex=False).str.strip(), errors="coerce"
                ).fillna(0)
                valid_coupons = temp_df[temp_df["Coupon_Val"] > 0]
                if not valid_coupons.empty and valid_coupons["Outstanding_Crore"].sum() > 0:
                    weighted_coupon = (valid_coupons["Coupon_Val"] * valid_coupons["Outstanding_Crore"]).sum() / valid_coupons["Outstanding_Crore"].sum()
                    coupon_str = f"{weighted_coupon:.4f}%"
                else:
                    coupon_str = "0.0000%"
            else:
                coupon_str = "N/A"

            table_html = f'<div class="{header_class}">{title} <span style="font-size:0.82rem; color:#64748b; font-weight:normal;">(as of {actual_date})</span></div><div class="summary-card"><table class="summary-table"><thead><tr><th>Count</th><th>Amount (BDT Cr)</th><th>WA Yield</th><th>WA Coupon</th></tr></thead><tbody><tr><td>{count}</td><td>৳{total_crore:,.2f} Cr</td><td>{weighted_yield:.4f}%</td><td>{coupon_str}</td></tr></tbody></table></div>'
        else:
            table_html = f'<div class="{header_class}">{title} <span style="font-size:0.82rem; color:#64748b; font-weight:normal;">(as of {actual_date})</span></div><div class="summary-card"><table class="summary-table"><thead><tr><th>Count</th><th>Amount (BDT Cr)</th><th>WA Yield</th></tr></thead><tbody><tr><td>{count}</td><td>৳{total_crore:,.2f} Cr</td><td>{weighted_yield:.4f}%</td></tr></tbody></table></div>'

        st.markdown(table_html, unsafe_allow_html=True)

    # --- MATURITY DETAILS LOGIC ---
    def compute_maturity_detail(df, base_date_str, days=30, is_bond=False):
        if df.empty or "Maturity/ Expiry Date" not in df.columns or not base_date_str:
            return pd.DataFrame(), 0.0, 0

        snapshot = df.drop_duplicates(subset=["ISIN"], keep="first").copy()
        base_dt = pd.to_datetime(base_date_str, errors="coerce")
        mat_dt = pd.to_datetime(snapshot["Maturity/ Expiry Date"], format="mixed", errors="coerce")

        mask = (mat_dt >= base_dt) & (mat_dt <= base_dt + pd.Timedelta(days=days))
        maturing = snapshot[mask].copy()

        if maturing.empty:
            return maturing, 0.0, 0

        maturing["Outstanding (BDT Cr)"] = pd.to_numeric(
            maturing["Outstanding BDT (in Mill)"].astype(str).str.replace(",", "", regex=False), errors="coerce"
        ).fillna(0) / 10.0

        maturing["_mat_sort"] = pd.to_datetime(maturing["Maturity/ Expiry Date"], format="mixed", errors="coerce")
        maturing = maturing.sort_values(by="_mat_sort", ascending=True).drop(columns=["_mat_sort"])

        if "Market Yield" in maturing.columns:
            maturing["Market Yield"] = maturing["Market Yield"].astype(str).apply(lambda x: x if "%" in x else (f"{float(x):.2f}%" if x.replace(".", "", 1).isdigit() else x))

        if is_bond:
            coupon_col = next((c for c in maturing.columns if "coupon" in c.lower() and "freq" not in c.lower() and "date" not in c.lower()), None)
            if coupon_col and coupon_col in maturing.columns:
                maturing["Coupon Rate"] = maturing[coupon_col].astype(str).apply(lambda x: x if "%" in x else (f"{float(x):.2f}%" if x.replace(".", "", 1).isdigit() else x))
            else:
                maturing["Coupon Rate"] = "-"

            preferred_cols = [
                "ISIN", "Securities Name", "Issue Date",
                "Maturity/ Expiry Date", "Coupon Rate", "Market Yield",
                "Outstanding (BDT Cr)"
            ]
        else:
            preferred_cols = [
                "ISIN", "Securities Name", "Issue Date",
                "Maturity/ Expiry Date", "Market Yield",
                "Outstanding (BDT Cr)"
            ]

        display_df = maturing[[c for c in preferred_cols if c in maturing.columns]].copy()
        return display_df, float(maturing["Outstanding (BDT Cr)"].sum()), int(maturing["ISIN"].nunique())

    # --- MATURITY LADDERING (ANALYTICS) ---
    def compute_maturity_ladder(df, base_date_str):
        if df.empty or "Maturity/ Expiry Date" not in df.columns or not base_date_str:
            return pd.DataFrame()

        snapshot = df.drop_duplicates(subset=["ISIN"], keep="first").copy()
        base_dt = pd.to_datetime(base_date_str, errors="coerce")
        snapshot["Mat_Dt"] = pd.to_datetime(snapshot["Maturity/ Expiry Date"], format="mixed", errors="coerce")
        snapshot = snapshot.dropna(subset=["Mat_Dt"])
        snapshot["Days_To_Mat"] = (snapshot["Mat_Dt"] - base_dt).dt.days

        snapshot["Amt_Cr"] = pd.to_numeric(
            snapshot["Outstanding BDT (in Mill)"].astype(str).str.replace(",", "", regex=False), errors="coerce"
        ).fillna(0) / 10.0

        bins = [-float('inf'), 0, 30, 91, 182, 365, 730, 1825, 3650, float('inf')]
        labels = ["Overdue", "1-30 Days", "31-91 Days", "92-182 Days", "183-365 Days", "1-2 Years", "2-5 Years", "5-10 Years", "Over 10 Years"]

        snapshot["Bucket"] = pd.cut(snapshot["Days_To_Mat"], bins=bins, labels=labels)
        ladder = snapshot.groupby("Bucket", observed=False).agg(
            Count=("ISIN", "nunique"),
            Amount_Cr=("Amt_Cr", "sum")
        ).reset_index()

        ladder.columns = ["Time Bucket", "Active ISINs", "Outstanding (BDT Cr)"]
        return ladder

    # ==========================================================================
    # --- MONTHLY LEDGER (NEW / REISSUED / SETTLED) - CORRECTED LOGIC ---
    #
    # Fixes vs the previous version:
    #   1. Outstanding = 0 rows (scrape glitches / first day of a new ISIN) are ignored, so the
    #      amount returning the next day is no longer a "reissue" AND a new issue (double count).
    #   2. A new ISIN often shows only part of its amount on the first day; the top-up in the
    #      first days belongs to the initial issue, not to a reissue.
    #   3. "Newly Issued" uses the full initial amount, not the partial first-day amount.
    #   4. A dip that recovers (small buyback etc.) is not a reissue: only increases above the
    #      previous highest outstanding count.
    #   5. Treasury bills are never reissued (is_bill=True -> Reissued is always 0).
    #   6. The ledger and the drill-down share one event builder, so they always agree.
    # ==========================================================================
    INITIAL_WINDOW_DAYS = 5   # days after a new ISIN first appears in which top-ups = initial issue

    def _wa_yield(amounts, yields, groups):
        """Amount-weighted yield per group, ignoring rows with a missing (0) yield."""
        valid = yields > 0
        num = (amounts[valid] * yields[valid]).groupby(groups[valid]).sum()
        den = amounts[valid].groupby(groups[valid]).sum()
        return (num / den).reindex(amounts.groupby(groups).sum().index).fillna(0)

    def build_ledger_events(df, is_bill=False):
        """Cleaned frame (only rows with outstanding > 0) with the event columns used by the
        monthly ledger and the drill-down:
            Is_New_Issue  - ISIN was issued inside the loaded window
            Initial_Amt   - set on rows that belong to a new ISIN's initial issue
            Reissue_Amt   - increase above the previous highest outstanding
        is_bill=True: bills are never reissued, so Reissue_Amt is always 0 and every increase in
        a bill's outstanding (however late) belongs to its single initial issue.
        """
        t = df.copy()
        t["Amt_Cr"] = pd.to_numeric(
            t["Outstanding BDT (in Mill)"].astype(str).str.replace(",", "", regex=False), errors="coerce"
        ) / 10.0
        t["Yield_Val"] = pd.to_numeric(
            t["Market Yield"].astype(str).str.replace("%", "", regex=False).str.strip(), errors="coerce"
        ).fillna(0)
        t["Data_Dt"] = pd.to_datetime(t["Data_Date"], errors="coerce").dt.normalize()
        t["Issue_Dt"] = (pd.to_datetime(t["Issue Date"], format="mixed", errors="coerce").dt.normalize()
                         if "Issue Date" in t.columns else pd.NaT)
        t["Mat_Dt"] = (pd.to_datetime(t["Maturity/ Expiry Date"], format="mixed", errors="coerce").dt.normalize()
                       if "Maturity/ Expiry Date" in t.columns else pd.NaT)

        t = t.dropna(subset=["Data_Dt"])
        t = t[t["Amt_Cr"] > 0].sort_values(["ISIN", "Data_Dt"]).copy()   # zero / missing rows are not observations
        if t.empty:
            return t

        g = t.groupby("ISIN")
        loaded_min = t["Data_Dt"].min()
        t["First_Dt"] = g["Data_Dt"].transform("min")
        t["Days_Since_First"] = (t["Data_Dt"] - t["First_Dt"]).dt.days
        # new = issued inside the loaded window (works even if a gap in scraping delayed its first row)
        t["Is_New_Issue"] = t["Issue_Dt"] >= (loaded_min - pd.Timedelta(days=1))

        t["Prev_Max"] = g["Amt_Cr"].cummax().groupby(t["ISIN"]).shift(1)
        t["Rise"] = (t["Amt_Cr"] - t["Prev_Max"]).clip(lower=0)
        if is_bill:
            in_initial = t["Is_New_Issue"]                      # whole life = the one and only issue
            t["Reissue_Amt"] = 0.0                              # bills are never reissued
        else:
            in_initial = t["Is_New_Issue"] & (t["Days_Since_First"] <= INITIAL_WINDOW_DAYS)
            t["Reissue_Amt"] = np.where(t["Prev_Max"].isna() | in_initial, 0.0, t["Rise"])
        t["Initial_Amt"] = np.where(in_initial, t["Amt_Cr"], np.nan)
        return t

    def _new_issue_rows(t):
        """One row per newly issued ISIN: issue date, yield on first day, amount = highest in the initial issue."""
        w = t[t["Initial_Amt"].notna()]
        if w.empty:
            return w
        first = w.sort_values("Data_Dt").drop_duplicates("ISIN", keep="first").copy()
        first["Amt_Cr"] = first["ISIN"].map(w.groupby("ISIN")["Initial_Amt"].max())
        return first

    def calculate_monthly_metrics(df, start_d=None, end_d=None, is_bill=False):
        cols = ["Newly Issued", "New WA Yield", "Reissued", "Reissue WA Yield", "Settled"]
        if df.empty or "ISIN" not in df.columns or "Data_Date" not in df.columns:
            return pd.DataFrame(columns=cols)

        t = build_ledger_events(df, is_bill=is_bill)
        if t.empty:
            return pd.DataFrame(columns=cols)

        min_date = pd.to_datetime(start_d).normalize() if start_d else t["Data_Dt"].min()
        max_date = pd.to_datetime(end_d).normalize() if end_d else t["Data_Dt"].max()

        # 1. NEWLY ISSUED
        new = _new_issue_rows(t).dropna(subset=["Issue_Dt"])
        new = new[(new["Issue_Dt"] >= min_date) & (new["Issue_Dt"] <= max_date)].copy()
        new["Month"] = new["Issue_Dt"].dt.to_period("M")
        newly_issued = new.groupby("Month")["Amt_Cr"].sum().rename("Newly Issued")
        new_wa = (_wa_yield(new["Amt_Cr"], new["Yield_Val"], new["Month"]).rename("New WA Yield")
                  if not new.empty else pd.Series(dtype=float, name="New WA Yield"))

        # 2. REISSUED
        re = t[(t["Reissue_Amt"] > 0) & (t["Data_Dt"] >= min_date) & (t["Data_Dt"] <= max_date)].copy()
        re["Month"] = re["Data_Dt"].dt.to_period("M")
        reissued = re.groupby("Month")["Reissue_Amt"].sum().rename("Reissued")
        re_wa = (_wa_yield(re["Reissue_Amt"], re["Yield_Val"], re["Month"]).rename("Reissue WA Yield")
                 if not re.empty else pd.Series(dtype=float, name="Reissue WA Yield"))

        # 3. SETTLED / MATURED
        max_amt = t.groupby("ISIN")["Amt_Cr"].max().rename("Max_Amt")
        last = t.drop_duplicates("ISIN", keep="last")[["ISIN", "Mat_Dt"]].merge(max_amt, on="ISIN")
        last = last[(last["Mat_Dt"] >= min_date) & (last["Mat_Dt"] <= max_date)].copy()
        if not last.empty:
            last["Month"] = last["Mat_Dt"].dt.to_period("M")
            settled = last.groupby("Month")["Max_Amt"].sum().rename("Settled")
        else:
            settled = pd.Series(dtype=float, name="Settled")

        monthly = pd.concat([newly_issued, new_wa, reissued, re_wa, settled], axis=1).fillna(0)
        for c in cols:
            if c not in monthly.columns:
                monthly[c] = 0.0

        all_months = pd.period_range(start=min_date.to_period("M"), end=max_date.to_period("M"), freq="M")
        return monthly.reindex(all_months, fill_value=0.0)[cols]

    # --- DRILL-DOWN INSTRUMENT EXTRACTOR ---
    def get_monthly_drilldown_details(df, selected_month_period, event_type, instrument_label,
                                      start_d=None, end_d=None):
        if df.empty or "ISIN" not in df.columns:
            return pd.DataFrame()

        t = build_ledger_events(df, is_bill=(instrument_label == "Treasury Bills"))
        if t.empty:
            return pd.DataFrame()
        min_date = pd.to_datetime(start_d).normalize() if start_d else t["Data_Dt"].min()
        max_date = pd.to_datetime(end_d).normalize() if end_d else t["Data_Dt"].max()

        coupon_col = next((c for c in t.columns if "coupon" in c.lower() and "freq" not in c.lower() and "date" not in c.lower()), None)
        rem_mat_col = next((c for c in t.columns if "remaining" in c.lower()), "Remaining Maturity")

        match = pd.DataFrame()
        if event_type == "Newly Issued":
            new = _new_issue_rows(t).dropna(subset=["Issue_Dt"])
            match = new[(new["Issue_Dt"].dt.to_period("M") == selected_month_period)
                        & (new["Issue_Dt"] >= min_date) & (new["Issue_Dt"] <= max_date)].copy()
            if not match.empty:
                match["Event Amount (BDT Cr)"] = match["Amt_Cr"]
                match["Event Date"] = match["Issue_Dt"].dt.strftime("%Y-%m-%d")
                match["Category"] = "New Issue"

        elif event_type == "Reissued":
            re = t[(t["Reissue_Amt"] > 0) & (t["Data_Dt"].dt.to_period("M") == selected_month_period)
                   & (t["Data_Dt"] >= min_date) & (t["Data_Dt"] <= max_date)]
            match = re.copy()
            if not match.empty:
                match["Event Amount (BDT Cr)"] = match["Reissue_Amt"]
                match["Event Date"] = match["Data_Dt"].dt.strftime("%Y-%m-%d")
                match["Category"] = "Reissue"

        elif event_type == "Settled":
            max_amt = t.groupby("ISIN")["Amt_Cr"].max().rename("Max_Amt")
            last = t.drop_duplicates("ISIN", keep="last").merge(max_amt, on="ISIN")
            last = last.dropna(subset=["Mat_Dt"])
            match = last[(last["Mat_Dt"].dt.to_period("M") == selected_month_period)
                         & (last["Mat_Dt"] >= min_date) & (last["Mat_Dt"] <= max_date)].copy()
            if not match.empty:
                match["Event Amount (BDT Cr)"] = match["Max_Amt"]
                match["Event Date"] = match["Mat_Dt"].dt.strftime("%Y-%m-%d")
                match["Category"] = "Maturity / Settlement"

        if not match.empty:
            if instrument_label != "Treasury Bills":
                match["Coupon Rate"] = match[coupon_col] if coupon_col and coupon_col in match.columns else "-"
            match["Remaining Maturity"] = match[rem_mat_col] if rem_mat_col and rem_mat_col in match.columns else "-"

        return match

    # ==========================================
    # --- SIDEBAR NAVIGATION ---
    # ==========================================
    with st.sidebar:
        st.markdown("## 🏛️ GSOM Treasury")
        menu_selection = st.radio(
            "Go to Menu:",
            ["📊 Latest Market Summary", "📈 Analytics & Gap Ladder", "📉 Yield Curve & Auctions", "📁 Historical Data Export"],
            index=0
        )
        st.markdown("---")
        st.caption(f"**Latest Bill Date:** {latest_bill_date or 'N/A'}")
        st.caption(f"**Latest Bond Date:** {latest_sec_date or 'N/A'}")

    # ==========================================
    # --- 1. LATEST MARKET SUMMARY (DEFAULT) ---
    # ==========================================
    if menu_selection == "📊 Latest Market Summary":
        st.markdown("""
            <div style="margin-bottom: 1.5rem; text-align: center;">
                <h2 style="margin-bottom: 0; text-align: center;">🏛️ GSOM Daily</h2>
                <p style="color:#64748b; font-size:1.05rem; margin-top:0.35rem; text-align: center;">
                    Treasury Bills, FRTBs, and Treasury Bonds
                </p>
            </div>
        """, unsafe_allow_html=True)

        df_latest_bills = load_snapshot("daily_bills", latest_bill_date)
        df_latest_secs = load_snapshot("daily_securities", latest_sec_date)

        if not df_latest_secs.empty:
            frtb_mask = df_latest_secs.apply(lambda row: row.astype(str).str.contains('FRTB', case=False).any(), axis=1)
            df_latest_frtbs = df_latest_secs[frtb_mask]
            df_latest_bonds = df_latest_secs[~frtb_mask]
        else:
            df_latest_frtbs = pd.DataFrame()
            df_latest_bonds = pd.DataFrame()

        # Render 3 summary blocks uniformly via Streamlit columns with built-in medium gaps
        sum_col1, sum_col2, sum_col3 = st.columns(3, gap="medium")
        with sum_col1:
            render_summary_block(df_latest_bills, latest_bill_date, "Treasury Bills", "bill-header", include_coupon=False)
        with sum_col2:
            render_summary_block(df_latest_frtbs, latest_sec_date, "FRTBs", "frtb-header", include_coupon=True)
        with sum_col3:
            render_summary_block(df_latest_bonds, latest_sec_date, "Treasury Bonds", "bond-header", include_coupon=True)

        st.markdown("<hr style='margin: 18px 0; border: 0; border-top: 1px solid #e2e8f0;'>", unsafe_allow_html=True)

        # Maturity Snapshot (30 Days)
        st.markdown("#### ⏰ Upcoming Maturity Snapshot (Next 30 Days)")
        bills_mat, bills_mat_cr, bills_mat_cnt = compute_maturity_detail(df_latest_bills, latest_bill_date, days=30, is_bond=False)
        secs_mat, secs_mat_cr, secs_mat_cnt = compute_maturity_detail(df_latest_secs, latest_sec_date, days=30, is_bond=True)

        mat_col1, mat_col2 = st.columns(2, gap="large")
        with mat_col1:
            st.markdown(f"""
                <div class="custom-metric-card bill-card">
                    <div class="custom-metric-label">T-Bills Maturing (from {latest_bill_date})</div>
                    <div class="custom-metric-value">৳ {bills_mat_cr:,.2f} Cr</div>
                    <div class="custom-metric-delta">📌 {bills_mat_cnt} ISINs Maturing</div>
                </div>
            """, unsafe_allow_html=True)
            if not bills_mat.empty:
                st.markdown(render_centered_html_table(bills_mat, format_dict={"Outstanding (BDT Cr)": "{:,.2f}"}), unsafe_allow_html=True)
            else:
                st.caption("No T-Bill ISINs maturing in the next 30 days.")

        with mat_col2:
            st.markdown(f"""
                <div class="custom-metric-card bond-card">
                    <div class="custom-metric-label">Bonds/FRTBs Maturing (from {latest_sec_date})</div>
                    <div class="custom-metric-value">৳ {secs_mat_cr:,.2f} Cr</div>
                    <div class="custom-metric-delta">📌 {secs_mat_cnt} ISINs Maturing</div>
                </div>
            """, unsafe_allow_html=True)
            if not secs_mat.empty:
                st.markdown(render_centered_html_table(secs_mat, format_dict={"Outstanding (BDT Cr)": "{:,.2f}"}), unsafe_allow_html=True)
            else:
                st.caption("No Bond/FRTB ISINs maturing in the next 30 days.")

        st.markdown("<hr style='margin: 18px 0; border: 0; border-top: 1px solid #e2e8f0;'>", unsafe_allow_html=True)

        # Active Holdings Raw View
        st.markdown("#### 📑 AVAILABLE SECURITIES IN THE MARKET")
        tab1, tab2 = st.tabs(["📉 Treasury Bills", "📈 Bonds & FRTBs"])

        cols_to_strip_bills = ["id", "ID", "Id", "created_at", "Category", "Sl. No.", "sl. no.", "sl_no", "sl no"]
        cols_to_strip_bonds = ["id", "ID", "Id", "created_at", "Sl. No.", "sl. no.", "sl_no", "sl no"]

        with tab1:
            if not df_latest_bills.empty:
                disp_b = df_latest_bills.drop(columns=[c for c in cols_to_strip_bills if c in df_latest_bills.columns], errors="ignore").copy()

                if "Outstanding BDT (in Mill)" in disp_b.columns:
                    disp_b["Outstanding (BDT Cr)"] = pd.to_numeric(
                        disp_b["Outstanding BDT (in Mill)"].astype(str).str.replace(",", "", regex=False), errors="coerce"
                    ).fillna(0) / 10.0
                    disp_b = disp_b.drop(columns=["Outstanding BDT (in Mill)"])

                for num_col in ["Issue Price", "Market Price", "Market Yield", "Remaining Maturity"]:
                    if num_col in disp_b.columns:
                        disp_b[num_col] = pd.to_numeric(
                            disp_b[num_col].astype(str).str.replace("%", "", regex=False).str.replace(",", "", regex=False).str.strip(),
                            errors="coerce"
                        )

                format_dict_b = {}
                if "Outstanding (BDT Cr)" in disp_b.columns: format_dict_b["Outstanding (BDT Cr)"] = "{:,.2f}"
                if "Issue Price" in disp_b.columns: format_dict_b["Issue Price"] = "{:,.4f}"
                if "Market Price" in disp_b.columns: format_dict_b["Market Price"] = "{:,.4f}"
                if "Market Yield" in disp_b.columns: format_dict_b["Market Yield"] = "{:.4f}%"
                if "Remaining Maturity" in disp_b.columns: format_dict_b["Remaining Maturity"] = "{:.4f}"

                st.dataframe(
                    disp_b.style.format(format_dict_b, na_rep="-"),
                    hide_index=True,
                    width="stretch"
                )
            else:
                st.info("No T-Bill data available.")

        with tab2:
            if not df_latest_secs.empty:
                disp_s = df_latest_secs.drop(columns=[c for c in cols_to_strip_bonds if c in df_latest_secs.columns], errors="ignore").copy()

                if "Outstanding BDT (in Mill)" in disp_s.columns:
                    disp_s["Outstanding (BDT Cr)"] = pd.to_numeric(
                        disp_s["Outstanding BDT (in Mill)"].astype(str).str.replace(",", "", regex=False), errors="coerce"
                    ).fillna(0) / 10.0
                    disp_s = disp_s.drop(columns=["Outstanding BDT (in Mill)"])

                for num_col in ["Issue Price", "Market Price", "Market Yield", "Coupon Rate", "Remaining Maturity"]:
                    if num_col in disp_s.columns:
                        disp_s[num_col] = pd.to_numeric(
                            disp_s[num_col].astype(str).str.replace("%", "", regex=False).str.replace(",", "", regex=False).str.strip(),
                            errors="coerce"
                        )

                format_dict_s = {}
                if "Outstanding (BDT Cr)" in disp_s.columns: format_dict_s["Outstanding (BDT Cr)"] = "{:,.2f}"
                if "Issue Price" in disp_s.columns: format_dict_s["Issue Price"] = "{:,.4f}"
                if "Market Price" in disp_s.columns: format_dict_s["Market Price"] = "{:,.4f}"
                if "Market Yield" in disp_s.columns: format_dict_s["Market Yield"] = "{:.4f}%"
                if "Coupon Rate" in disp_s.columns: format_dict_s["Coupon Rate"] = "{:.2f}%"
                if "Remaining Maturity" in disp_s.columns: format_dict_s["Remaining Maturity"] = "{:.4f}"

                st.dataframe(
                    disp_s.style.format(format_dict_s, na_rep="-"),
                    hide_index=True,
                    width="stretch"
                )
            else:
                st.info("No Securities data available.")

    # ==========================================
    # --- 2. ANALYTICS & GAP LADDER ---
    # ==========================================
    elif menu_selection == "📈 Analytics & Gap Ladder":
        st.markdown("""
            <div style="margin-bottom: 1.25rem;">
                <h2 style="margin-bottom: 0;">📈 Treasury Analytics &amp; ALM Laddering</h2>
                <p style="color:#64748b; font-size:1rem; margin-top:0.25rem;">
                    Maturity gap laddering and interactive monthly ledger drill-down.
                </p>
            </div>
        """, unsafe_allow_html=True)

        ana_tab1, ana_tab2 = st.tabs(["🪜 Maturity Gap Ladder", "📅 Monthly Issuance & Settlement Ledger"])

        # TAB 1: MATURITY GAP LADDER
        with ana_tab1:
            st.markdown("#### 🪜 Maturity Bucket Distribution (as of Latest Date)")
            df_latest_bills = load_snapshot("daily_bills", latest_bill_date)
            df_latest_secs = load_snapshot("daily_securities", latest_sec_date)

            col_lad1, col_lad2 = st.columns(2, gap="large")
            with col_lad1:
                st.markdown(f"<div style='text-align:center; font-weight:700; color:#0f172a; margin-bottom:6px;'>Treasury Bills Ladder <span style='font-weight:normal; color:#64748b;'>(as of {latest_bill_date})</span></div>", unsafe_allow_html=True)
                bill_ladder = compute_maturity_ladder(df_latest_bills, latest_bill_date)
                if not bill_ladder.empty:
                    st.markdown(
                        render_centered_html_table(bill_ladder, format_dict={"Outstanding (BDT Cr)": "{:,.2f}"}),
                        unsafe_allow_html=True
                    )
                else:
                    st.info("No data available.")

            with col_lad2:
                st.markdown(f"<div style='text-align:center; font-weight:700; color:#0f172a; margin-bottom:6px;'>Bonds & FRTBs Ladder <span style='font-weight:normal; color:#64748b;'>(as of {latest_sec_date})</span></div>", unsafe_allow_html=True)
                bond_ladder = compute_maturity_ladder(df_latest_secs, latest_sec_date)
                if not bond_ladder.empty:
                    st.markdown(
                        render_centered_html_table(bond_ladder, format_dict={"Outstanding (BDT Cr)": "{:,.2f}"}),
                        unsafe_allow_html=True
                    )
                else:
                    st.info("No data available.")

        # TAB 2: MONTHLY ISSUANCE & SETTLEMENT LEDGER (FORM-ISOLATED SEARCH)
        with ana_tab2:
            st.markdown("#### 📅 Monthly Issuance, Reissuance & Settlement Ledger (BDT Cr)")
            with st.form("analytics_range_form"):
                col_a1, col_a2 = st.columns(2)
                with col_a1:
                    ana_start = st.date_input("Start Date", value=pd.to_datetime(latest_bill_date or "2026-01-01").date() - timedelta(days=240))
                with col_a2:
                    ana_end = st.date_input("End Date", value=pd.to_datetime(latest_bill_date or "2026-08-27").date())
                run_ledger = st.form_submit_button("📊 Compute Ledger", type="primary")

            if run_ledger:
                st.session_state["ana_start"] = str(ana_start)
                st.session_state["ana_end"] = str(ana_end)

            if "ana_start" in st.session_state and "ana_end" in st.session_state:
                s_d = st.session_state["ana_start"]
                e_d = st.session_state["ana_end"]

                with st.spinner("Computing monthly volume across selected history..."):
                    # Load 10 extra days before the start date so a reissue on the first day of the
                    # range can be compared with the day before it.
                    buf_start = (pd.to_datetime(s_d) - pd.Timedelta(days=10)).date()
                    df_ana_bills = load_historical_range("daily_bills", buf_start, e_d)
                    df_ana_secs = load_historical_range("daily_securities", buf_start, e_d)

                    if not df_ana_secs.empty:
                        frtb_mask_ana = df_ana_secs.apply(lambda row: row.astype(str).str.contains('FRTB', case=False).any(), axis=1)
                        df_ana_frtbs = df_ana_secs[frtb_mask_ana]
                        df_ana_bonds = df_ana_secs[~frtb_mask_ana]
                    else:
                        df_ana_frtbs = pd.DataFrame()
                        df_ana_bonds = pd.DataFrame()

                    sub_cols = ["Newly Issued", "New WA Yield", "Reissued", "Reissue WA Yield", "Settled"]

                    bills_monthly = calculate_monthly_metrics(df_ana_bills, s_d, e_d, is_bill=True)   # bills are never reissued
                    frtbs_monthly = calculate_monthly_metrics(df_ana_frtbs, s_d, e_d)
                    bonds_monthly = calculate_monthly_metrics(df_ana_bonds, s_d, e_d)

                    dfs_to_join = []

                    if not bills_monthly.empty:
                        b_df = bills_monthly.copy()
                        b_df.columns = pd.MultiIndex.from_product([["Treasury Bills"], sub_cols])
                        dfs_to_join.append(b_df)
                    else:
                        empty_idx = pd.MultiIndex.from_product([["Treasury Bills"], sub_cols])
                        dfs_to_join.append(pd.DataFrame(columns=empty_idx))

                    if not frtbs_monthly.empty:
                        f_df = frtbs_monthly.copy()
                        f_df.columns = pd.MultiIndex.from_product([["FRTBs"], sub_cols])
                        dfs_to_join.append(f_df)
                    else:
                        empty_idx = pd.MultiIndex.from_product([["FRTBs"], sub_cols])
                        dfs_to_join.append(pd.DataFrame(columns=empty_idx))

                    if not bonds_monthly.empty:
                        bd_df = bonds_monthly.copy()
                        bd_df.columns = pd.MultiIndex.from_product([["Treasury Bonds"], sub_cols])
                        dfs_to_join.append(bd_df)
                    else:
                        empty_idx = pd.MultiIndex.from_product([["Treasury Bonds"], sub_cols])
                        dfs_to_join.append(pd.DataFrame(columns=empty_idx))

                    combined_monthly = dfs_to_join[0]
                    for d in dfs_to_join[1:]:
                        combined_monthly = combined_monthly.join(d, how="outer")

                    combined_monthly = combined_monthly.fillna(0)
                    combined_monthly.sort_index(ascending=False, inplace=True)

                    if not combined_monthly.empty:
                        month_periods = combined_monthly.index.tolist()
                        combined_display = combined_monthly.copy()
                        combined_display.index = combined_display.index.strftime("%b-%y")
                        combined_display.index.name = "Month Year"

                        # 1. Render Multi-Tier HTML Table
                        st.markdown(
                            render_centered_html_table(combined_display),
                            unsafe_allow_html=True
                        )

                        # 2. Form-Isolated Drill-Down Section
                        st.markdown("---")
                        st.markdown("#### 🔍 Inspect Underlyings / Instrument Breakdown")

                        with st.form("drilldown_form"):
                            c1, c2, c3 = st.columns(3)
                            with c1:
                                selected_label = st.selectbox("Select Month", combined_display.index.tolist())
                            with c2:
                                inst_choice = st.selectbox("Select Instrument", ["Treasury Bills", "FRTBs", "Treasury Bonds"])
                            with c3:
                                event_choice = st.selectbox("Select Event Type", ["Newly Issued", "Reissued", "Settled"])

                            search_drilldown = st.form_submit_button("🔍 Search Breakdown", type="primary")

                        if search_drilldown:
                            st.session_state["drill_month"] = selected_label
                            st.session_state["drill_inst"] = inst_choice
                            st.session_state["drill_event"] = event_choice

                        if "drill_month" in st.session_state:
                            d_month = st.session_state["drill_month"]
                            d_inst = st.session_state["drill_inst"]
                            d_event = st.session_state["drill_event"]

                            if d_month in combined_display.index.tolist():
                                selected_idx = combined_display.index.tolist().index(d_month)
                                selected_period = month_periods[selected_idx]
                                target_df = df_ana_bills if d_inst == "Treasury Bills" else (df_ana_frtbs if d_inst == "FRTBs" else df_ana_bonds)

                                details_df = get_monthly_drilldown_details(target_df, selected_period, d_event, d_inst, s_d, e_d)

                                if not details_df.empty:
                                    total_event_cr = details_df["Event Amount (BDT Cr)"].sum()
                                    st.success(f"**{d_inst}** | **{d_event}** in **{d_month}**: **৳ {total_event_cr:,.2f} Cr** across **{details_df['ISIN'].nunique()} ISINs**")

                                    if d_inst == "Treasury Bills":
                                        preferred_cols = [
                                            "ISIN", "Securities Name", "Category", "Event Date",
                                            "Event Amount (BDT Cr)", "Market Yield",
                                            "Remaining Maturity", "Issue Date", "Maturity/ Expiry Date",
                                            "Outstanding BDT (in Mill)"
                                        ]
                                    else:
                                        preferred_cols = [
                                            "ISIN", "Securities Name", "Category", "Event Date",
                                            "Event Amount (BDT Cr)", "Market Yield",
                                            "Remaining Maturity", "Issue Date", "Maturity/ Expiry Date",
                                            "Outstanding BDT (in Mill)"
                                        ]

                                    display_cols = [c for c in preferred_cols if c in details_df.columns]

                                    st.markdown(
                                        render_centered_html_table(details_df[display_cols], format_dict={"Event Amount (BDT Cr)": "{:,.2f}"}),
                                        unsafe_allow_html=True
                                    )

                                    st.download_button(
                                        f"⬇️ Download {d_month} {d_inst} {d_event} (Excel)",
                                        data=to_excel_bytes(details_df, f"{d_month}_{d_event}"),
                                        file_name=f"details_{d_month}_{d_inst}_{d_event}.xlsx",
                                        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                                    )
                                else:
                                    st.info(f"No {d_inst} recorded as {d_event} in {d_month}.")
                    else:
                        st.info("No records found in this range.")

    # ==========================================
    # --- 3. HISTORICAL DATA EXPORT ---
    # ==========================================
    elif menu_selection == "📁 Historical Data Export":
        st.markdown("""
            <div style="margin-bottom: 1.25rem;">
                <h2 style="margin-bottom: 0;">📁 Historical Data Browser &amp; Export</h2>
                <p style="color:#64748b; font-size:1rem; margin-top:0.25rem;">
                    Filter and download raw records for Treasury Bills, FRTBs, and Treasury Bonds across custom date ranges.
                </p>
            </div>
        """, unsafe_allow_html=True)

        with st.form("historical_export_form"):
            col_h1, col_h2 = st.columns(2)
            with col_h1:
                hist_start = st.date_input("From Date", value=pd.to_datetime(latest_bill_date or "2026-07-28").date() - timedelta(days=30))
            with col_h2:
                hist_end = st.date_input("To Date", value=pd.to_datetime(latest_bill_date or "2026-08-27").date())
            load_hist = st.form_submit_button("🔎 Load Records", type="primary")

        if load_hist:
            with st.spinner("Fetching historical records from database..."):
                df_hist_bills = load_historical_range("daily_bills", hist_start, hist_end)
                df_hist_secs = load_historical_range("daily_securities", hist_start, hist_end)

                h_tab1, h_tab2 = st.tabs(["📉 Treasury Bills", "📈 Bonds & FRTBs"])
                with h_tab1:
                    st.subheader(f"Treasury Bills ({hist_start} to {hist_end})")
                    if not df_hist_bills.empty:
                        disp_bills = df_hist_bills.drop(columns=[c for c in ["id", "ID", "Id"] if c in df_hist_bills.columns], errors="ignore")
                        st.dataframe(disp_bills, width="stretch")
                        st.download_button(
                            "⬇️ Download T-Bills (Excel)",
                            data=to_excel_bytes(df_hist_bills, "T-Bills"),
                            file_name=f"tbills_{hist_start}_to_{hist_end}.xlsx",
                            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        )
                    else:
                        st.info("No T-Bill records found for this date range.")

                with h_tab2:
                    st.subheader(f"Bonds & FRTBs ({hist_start} to {hist_end})")
                    if not df_hist_secs.empty:
                        disp_secs = df_hist_secs.drop(columns=[c for c in ["id", "ID", "Id"] if c in df_hist_secs.columns], errors="ignore")
                        st.dataframe(disp_secs, width="stretch")
                        st.download_button(
                            "⬇️ Download Bonds/FRTBs (Excel)",
                            data=to_excel_bytes(df_hist_secs, "Bonds_FRTB"),
                            file_name=f"bonds_frtb_{hist_start}_to_{hist_end}.xlsx",
                            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        )
                    else:
                        st.info("No Bond/FRTB records found for this date range.")

    # ==========================================
    # --- 4. YIELD CURVE & AUCTIONS ---
    # (tables written daily by build_curve.py in the "Scrape GSOM Data" workflow)
    # ==========================================
    elif menu_selection == "📉 Yield Curve & Auctions":
        import altair as alt

        st.markdown("""
            <div style="margin-bottom: 1.25rem;">
                <h2 style="margin-bottom: 0;">📉 Government Yield Curve &amp; Auction Analysis</h2>
                <p style="color:#64748b; font-size:1rem; margin-top:0.25rem;">
                    Fitted curve from fixed-rate Treasury Bonds, each bond's spread to the curve,
                    and auction cut-offs against the curve on the day before.
                </p>
            </div>
        """, unsafe_allow_html=True)

        TCOLS = ["y_0_5", "y_1", "y_2", "y_3", "y_5", "y_7", "y_10", "y_15", "y_20"]
        tenor_label = lambda c: c.replace("y_", "").replace("_", ".") + "Y"

        @st.cache_data(ttl=600)
        def load_curve_sql(sql, params=None):
            return pd.read_sql(text(sql), engine, params=params or {})

        def ns_curve(t, r):
            x = np.asarray(t, float) / r["lam"]
            f1 = (1 - np.exp(-x)) / x
            return r["beta0"] + r["beta1"] * f1 + r["beta2"] * (f1 - np.exp(-x))

        try:
            curve = load_curve_sql("SELECT * FROM public.curve_daily ORDER BY curve_date")
        except Exception:
            curve = pd.DataFrame()
        if curve.empty:
            st.info("The curve tables are not built yet. Run the 'Scrape GSOM Data' workflow once in GitHub Actions.")
            st.stop()

        curve["curve_date"] = pd.to_datetime(curve["curve_date"])
        latest = curve.iloc[-1]
        month_ago = curve[curve["curve_date"] <= latest["curve_date"] - pd.Timedelta(days=30)]

        st.caption(f"Latest curve: **{latest['curve_date']:%d %b %Y}** · {int(latest['n_bonds'])} bonds · "
                   f"average fit error {latest['rmse_bp']:.0f} bp")
        cards = st.columns(5, gap="medium")
        for col, (lab, c) in zip(cards, [("2 Year", "y_2"), ("5 Year", "y_5"), ("10 Year", "y_10"), ("20 Year", "y_20")]):
            delta = f"{(latest[c] - month_ago.iloc[-1][c]) * 100:+.0f} bp vs 1M" if len(month_ago) else "—"
            col.markdown(f"""
                <div class="custom-metric-card bond-card">
                    <div class="custom-metric-label">{lab}</div>
                    <div class="custom-metric-value">{latest[c]:.2f}%</div>
                    <div class="custom-metric-delta">{delta}</div>
                </div>""", unsafe_allow_html=True)
        cards[4].markdown(f"""
            <div class="custom-metric-card">
                <div class="custom-metric-label">2Y–10Y Slope</div>
                <div class="custom-metric-value">{latest['slope_2s10s_bp']:.0f} bp</div>
                <div class="custom-metric-delta">10Y minus 2Y</div>
            </div>""", unsafe_allow_html=True)

        yc_tab1, yc_tab2, yc_tab3, yc_tab5, yc_tab4 = st.tabs(["📉 Yield Curve", "⚖️ Bond Rich / Cheap", "🏦 Auctions vs Curve", "📅 Monthly Cut-offs", "🗓️ Upcoming Auctions"])

        # TAB 1: CURVE
        with yc_tab1:
            c1, c2 = st.columns(2, gap="large")
            with c1:
                st.markdown("#### Curve shape")
                back = {"1 week ago": 7, "1 month ago": 30, "3 months ago": 91, "6 months ago": 182, "1 year ago": 365}
                pick = st.multiselect("Compare with", list(back), default=["1 month ago", "3 months ago"])
                grid = np.linspace(0.25, 20, 80)
                lines = [pd.DataFrame({"Years": grid, "Yield": ns_curve(grid, latest),
                                       "Curve": f"Latest ({latest['curve_date']:%d %b %Y})"})]
                for p in pick:
                    old = curve[curve["curve_date"] <= latest["curve_date"] - pd.Timedelta(days=back[p])]
                    if len(old):
                        r = old.iloc[-1]
                        lines.append(pd.DataFrame({"Years": grid, "Yield": ns_curve(grid, r),
                                                   "Curve": f"{p} ({r['curve_date']:%d %b %Y})"}))
                st.altair_chart(alt.Chart(pd.concat(lines)).mark_line(strokeWidth=2.5).encode(
                    x=alt.X("Years:Q", title="Remaining maturity (years)"),
                    y=alt.Y("Yield:Q", title="Yield %", scale=alt.Scale(zero=False)),
                    color=alt.Color("Curve:N", legend=alt.Legend(orient="bottom", title=None, columns=1, labelLimit=400)),
                    tooltip=["Curve", alt.Tooltip("Years:Q", format=".1f"), alt.Tooltip("Yield:Q", format=".3f")],
                ).properties(height=380), width="stretch")
            with c2:
                st.markdown("#### Tenor history")
                sel = st.multiselect("Tenors", TCOLS, default=["y_2", "y_5", "y_10", "y_20"], format_func=tenor_label)
                h = curve.melt(id_vars="curve_date", value_vars=sel, var_name="Tenor", value_name="Yield")
                h["Tenor"] = h["Tenor"].map(tenor_label)
                st.altair_chart(alt.Chart(h).mark_line().encode(
                    x=alt.X("curve_date:T", title=None),
                    y=alt.Y("Yield:Q", title="Yield %", scale=alt.Scale(zero=False)),
                    color=alt.Color("Tenor:N", sort=[tenor_label(c) for c in TCOLS], legend=alt.Legend(orient="bottom", title=None)),
                    tooltip=[alt.Tooltip("curve_date:T", title="Date"), "Tenor", alt.Tooltip("Yield:Q", format=".3f")],
                ).properties(height=380), width="stretch")

            ct = curve.tail(30).iloc[::-1][["curve_date"] + TCOLS + ["slope_2s10s_bp", "rmse_bp", "n_bonds"]].copy()
            ct["curve_date"] = ct["curve_date"].dt.strftime("%Y-%m-%d")
            ct.columns = ["Date"] + [tenor_label(c) for c in TCOLS] + ["2Y–10Y (bp)", "Fit error (bp)", "Bonds"]
            with st.expander("Curve table (last 30 trading days)"):
                st.markdown(render_centered_html_table(ct, format_dict={**{tenor_label(c): "{:.3f}%" for c in TCOLS},
                            "2Y–10Y (bp)": "{:.0f}", "Fit error (bp)": "{:.0f}", "Bonds": "{:.0f}"}), unsafe_allow_html=True)
            st.download_button("⬇️ Download full curve history (Excel)", data=to_excel_bytes(curve, "Yield Curve"),
                               file_name="yield_curve_history.xlsx",
                               mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

        # TAB 2: RICH / CHEAP
        with yc_tab2:
            dates = load_curve_sql("SELECT DISTINCT curve_date FROM public.bond_rich_cheap ORDER BY curve_date DESC")["curve_date"]
            d_sel = st.selectbox("Date", [str(pd.to_datetime(x).date()) for x in dates], index=0)
            rc = load_curve_sql("SELECT * FROM public.bond_rich_cheap WHERE curve_date = :d", {"d": d_sel})
            rc["curve_date"] = rc["curve_date"].astype(str)
            st.caption("Spread = market yield − curve yield at the same remaining maturity. "
                       "Red (positive) = cheap, yields more than the curve. Blue (negative) = rich, yields less. "
                       "Pred. Next-Day Yield blends today's spread toward (or away from) the curve using how much "
                       "spreads have historically closed overnight — not a guarantee, just the model's best estimate.")
            st.altair_chart(alt.Chart(rc).mark_circle(size=70, opacity=0.8).encode(
                x=alt.X("remmat:Q", title="Remaining maturity (years)"),
                y=alt.Y("spread_bp:Q", title="Spread to curve (bp)"),
                color=alt.condition("datum.spread_bp > 0", alt.value("#dc2626"), alt.value("#2563eb")),
                tooltip=[alt.Tooltip("name:N", title="Security"), "isin", alt.Tooltip("remmat:Q", format=".2f", title="Rem. mat."),
                         "coupon", alt.Tooltip("yield:Q", title="Market yield"), alt.Tooltip("fit_yield:Q", title="Curve yield"),
                         alt.Tooltip("spread_bp:Q", title="Spread bp"), alt.Tooltip("outstandingmn:Q", title="Outstanding (mn)"),
                         alt.Tooltip("pred_yield:Q", format=".4f", title="Pred. next-day yield")],
            ).properties(height=380), width="stretch")
            show = rc[["name", "isin", "remmat", "coupon", "yield", "fit_yield", "spread_bp", "pred_yield", "outstandingmn"]].copy()
            show["outstandingmn"] = show["outstandingmn"] / 10.0
            show.columns = ["Securities Name", "ISIN", "Rem. Maturity", "Coupon", "Market Yield", "Curve Yield", "Spread (bp)",
                             "Pred. Next-Day Yield", "Outstanding (BDT Cr)"]
            fmt = {"Rem. Maturity": "{:.2f}", "Coupon": "{:.2f}%", "Market Yield": "{:.4f}%", "Curve Yield": "{:.4f}%",
                   "Spread (bp)": "{:+.1f}", "Pred. Next-Day Yield": "{:.4f}%", "Outstanding (BDT Cr)": "{:,.2f}"}
            r1, r2 = st.columns(2, gap="large")
            with r1:
                st.markdown("<div class='bill-header'>Cheapest 15</div>", unsafe_allow_html=True)
                st.markdown(render_centered_html_table(show.nlargest(15, "Spread (bp)"), format_dict=fmt), unsafe_allow_html=True)
            with r2:
                st.markdown("<div class='bond-header'>Richest 15</div>", unsafe_allow_html=True)
                st.markdown(render_centered_html_table(show.nsmallest(15, "Spread (bp)"), format_dict=fmt), unsafe_allow_html=True)
            st.download_button(f"⬇️ Download all bonds for {d_sel} (Excel)", data=to_excel_bytes(show, "Rich_Cheap"),
                               file_name=f"bond_rich_cheap_{d_sel}.xlsx",
                               mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

        # TAB 3: AUCTIONS VS CURVE
        with yc_tab3:
            av = load_curve_sql("SELECT * FROM public.auction_vs_curve ORDER BY auction_date")
            av["auction_date"] = pd.to_datetime(av["auction_date"])
            st.caption("Cut-off yield minus the curve on the last trading day before the auction (what was known when bidding). "
                       "Bill figures are extended from the bond curve, so treat them as approximate. 3-year FRTBs have no curve figure.")
            order = ["14 days", "28 days", "91 days", "182 days", "364 days", "2yr", "3yr", "5yr", "10yr", "15yr", "20yr"]
            present = set(av["bucket"].dropna())
            buckets = [b for b in order if b in present] + sorted(present - set(order))

            has = av.dropna(subset=["cutoff_vs_curve_bp"])
            summ = (has.groupby("bucket")
                    .agg(**{"Auctions": ("isin", "size"),
                            "Median vs Curve (bp)": ("cutoff_vs_curve_bp", "median"),
                            "25th pct (bp)": ("cutoff_vs_curve_bp", lambda x: x.quantile(.25)),
                            "75th pct (bp)": ("cutoff_vs_curve_bp", lambda x: x.quantile(.75)),
                            "Median vs Same Bond (bp)": ("cutoff_vs_same_isin_bp", "median"),
                            "Median Bid-to-Cover": ("bid_to_cover", "median"),
                            "Median Accepted Range (bp)": ("accepted_range_bp", "median")})
                    .reindex([b for b in buckets if b in set(has["bucket"])]).reset_index()
                    .rename(columns={"bucket": "Tenor"}))
            summ = summ.astype(object).where(summ.notna(), "-")   # show "-" where there is no figure
            st.markdown("#### Summary by tenor (since June 2024)")
            st.markdown(render_centered_html_table(summ, format_dict={c: "{:+.1f}" for c in summ.columns if "bp" in c}
                        | {"Median Bid-to-Cover": "{:.2f}", "Auctions": "{:.0f}"}), unsafe_allow_html=True)

            bsel = st.multiselect("Tenors to show", buckets,
                                  default=[b for b in ["2yr", "5yr", "10yr", "15yr", "20yr"] if b in buckets])
            v = av[av["bucket"].isin(bsel)]
            st.altair_chart(alt.Chart(v.dropna(subset=["cutoff_vs_curve_bp"])).mark_circle(size=60).encode(
                x=alt.X("auction_date:T", title=None),
                y=alt.Y("cutoff_vs_curve_bp:Q", title="Cut-off minus curve (bp)"),
                color=alt.Color("bucket:N", sort=order, legend=alt.Legend(orient="bottom", title=None)),
                tooltip=[alt.Tooltip("auction_date:T", title="Date"), alt.Tooltip("securities_name:N", title="Security"),
                         alt.Tooltip("cut_off_yield:Q", title="Cut-off"), alt.Tooltip("curve_yield:Q", title="Curve"),
                         alt.Tooltip("cutoff_vs_curve_bp:Q", title="Spread bp"), alt.Tooltip("bid_to_cover:Q", title="Bid-to-cover")],
            ).properties(height=360), width="stretch")

            at = v.sort_values(["auction_date", "rem_yrs"])[["auction_date", "securities_name", "rem_yrs", "face_value_received", "face_value_accepted",
                               "bid_to_cover", "cut_off_yield", "curve_yield", "cutoff_vs_curve_bp",
                               "same_isin_mkt_yield", "cutoff_vs_same_isin_bp"]].copy()
            at["auction_date"] = at["auction_date"].dt.strftime("%Y-%m-%d")
            at.columns = ["Auction Date", "Security", "Rem. Yrs", "Received (Cr)", "Accepted (Cr)", "Bid-to-Cover",
                          "Cut-off %", "Curve %", "vs Curve (bp)", "Same Bond Mkt %", "vs Same Bond (bp)"]
            st.dataframe(at, hide_index=True, width="stretch")
            st.download_button("⬇️ Download auctions vs curve (Excel)", data=to_excel_bytes(at, "Auctions_vs_Curve"),
                               file_name="auctions_vs_curve.xlsx",
                               mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

        # TAB 5: MONTHLY CUT-OFF REPORT
        # Every security's auction cut-off month by month, and the change over one month.
        with yc_tab5:
            mr = load_curve_sql("SELECT auction_date, isin, securities_name, type, bucket, rem_yrs, "
                                "cut_off_yield, face_value_accepted FROM public.auction_vs_curve ORDER BY auction_date")
            mr["auction_date"] = pd.to_datetime(mr["auction_date"])
            mr = mr.dropna(subset=["auction_date", "cut_off_yield"])
            if mr.empty:
                st.info("No auction results stored yet.")
            else:
                st.caption("Cut-off yields from Bangladesh Bank auctions, grouped by security. Bonds are re-issued with "
                           "different remaining maturities, so by default they are grouped like Bangladesh Bank's auction "
                           "calendar: by remaining maturity (a 10-year bond with 5.46 years left counts as 5yr).")
                last_db = mr["auction_date"].max()
                o1, o2, o3 = st.columns([1, 1, 1.6], gap="medium")
                today_bd = (pd.Timestamp.now(tz="UTC") + pd.Timedelta(hours=6)).date()   # Bangladesh date
                ref_date = o1.date_input("As of date", value=today_bd,
                                         min_value=mr["auction_date"].min().date(), key="mcr_date")
                cmp_date = o2.date_input("Compare with", value=(pd.Timestamp(ref_date) - pd.DateOffset(months=1)).date(),
                                         min_value=mr["auction_date"].min().date(), key=f"mcr_cmp_{ref_date}")
                bond_grp = o3.radio("Group bonds by", ["Remaining maturity (BB calendar)", "Original tenor"],
                                    horizontal=True, key="mcr_grp")

                STD = [2, 5, 10, 15, 20]

                def sec_label(r):
                    name = str(r["securities_name"]).upper()
                    if r["type"] == "Bill" or "BILL" in name:
                        return str(r["bucket"])
                    if "FRT" in name:
                        return f"{r['bucket']} FRTB"
                    if bond_grp.startswith("Remaining") and pd.notna(r["rem_yrs"]):
                        n = min(STD, key=lambda t: abs(t - float(r["rem_yrs"])))
                        return f"{n}yr"
                    return str(r["bucket"])

                mr["Security"] = mr.apply(sec_label, axis=1)

                def _chg_color(v):
                    if pd.isna(v) or abs(v) < 0.5:
                        return ""
                    return "color:#b91c1c;font-weight:600" if v > 0 else "color:#15803d;font-weight:600"

                ORDER = ["14 days", "28 days", "91 days", "182 days", "364 days", "2yr", "3yr", "3yr FRTB", "5yr",
                         "10yr", "15yr", "20yr"]
                secs = [x for x in ORDER if x in set(mr["Security"])] + sorted(set(mr["Security"]) - set(ORDER))
                ref = pd.Timestamp(ref_date)
                cmpd = pd.Timestamp(cmp_date)
                upto = mr[mr["auction_date"] <= ref]

                # ---- 1. rate in force on two dates (the last auction on or before each date is carried forward)
                st.markdown(f"#### Cut-off rates as of {ref:%d %b %Y} and {cmpd:%d %b %Y}")

                def as_of(sname, d):
                    g = mr[(mr["Security"] == sname) & (mr["auction_date"] <= d)].sort_values("auction_date")
                    return g.iloc[-1] if len(g) else None

                rows = []
                for sname in secs:
                    a, c = as_of(sname, ref), as_of(sname, cmpd)
                    if a is None and c is None:
                        continue
                    rows.append({
                        "Security": sname,
                        f"Rate on {ref:%d %b %Y} %": a["cut_off_yield"] if a is not None else np.nan,
                        "From Auction of": a["auction_date"].strftime("%d %b %Y") if a is not None else "-",
                        f"Rate on {cmpd:%d %b %Y} %": c["cut_off_yield"] if c is not None else np.nan,
                        "From Auction of ": c["auction_date"].strftime("%d %b %Y") if c is not None else "-",
                        "Change (bp)": (a["cut_off_yield"] - c["cut_off_yield"]) * 100
                                       if a is not None and c is not None else np.nan,
                        "_stale": a is not None and a["auction_date"] < ref - pd.DateOffset(months=3),
                    })
                cmp_df = pd.DataFrame(rows)
                if cmp_df.empty:
                    st.info("No auctions on or before these dates.")
                    wide = pd.DataFrame()
                else:
                    stale = cmp_df.pop("_stale")
                    MAIN = ["91 days", "182 days", "364 days", "2yr", "5yr", "10yr", "15yr", "20yr"]
                    show_extra = st.checkbox("Also show other securities (14/28-day bills, FRTB)", value=False,
                                             key="mcr_extra")
                    sub = cmp_df if show_extra else cmp_df[cmp_df["Security"].isin(MAIN)]
                    head = {s_: (f"{s_} T.Bill" if "days" in s_ else s_.replace(" FRTB", " FRTB") if "FRTB" in s_
                                 else f"{s_} T.Bond") for s_ in sub["Security"]}
                    r_new, r_old = f"Rate on {ref:%d %b %Y} %", f"Rate on {cmpd:%d %b %Y} %"

                    def _pct(v):
                        return "-" if pd.isna(v) else f"{v:.2f}%"

                    def _chg(v):
                        if pd.isna(v):
                            return "-"
                        col = "#b91c1c" if v > 0.00005 else "#15803d" if v < -0.00005 else "#334155"
                        return f'<span style="color:{col};font-weight:700">{v:+.2f}%</span>'

                    lab_old = f"{cmpd.day}{'th' if 11 <= cmpd.day <= 13 else {1:'st',2:'nd',3:'rd'}.get(cmpd.day % 10,'th')} {cmpd:%B %Y}"
                    lab_new = f"{ref.day}{'th' if 11 <= ref.day <= 13 else {1:'st',2:'nd',3:'rd'}.get(ref.day % 10,'th')} {ref:%B %Y}"
                    wide = pd.DataFrame(
                        [[lab_old] + [_pct(v) for v in sub[r_old]],
                         [lab_new] + [_pct(v) for v in sub[r_new]],
                         ["Change (+/-)"] + [_chg((n - o)) if pd.notna(n) and pd.notna(o) else "-"
                                             for n, o in zip(sub[r_new], sub[r_old])]],
                        columns=["Yield Curve"] + [head[x] for x in sub["Security"]])
                    st.markdown(render_centered_html_table(wide), unsafe_allow_html=True)

                    note = ("Each rate is the cut-off of that security's last auction on or before the date "
                            "(e.g. an auction on 7 Dec with none after it gives the rate for 9 Dec). "
                            "Change in percentage points: red = yield went up, green = came down.")
                    if (stale & cmp_df["Security"].isin(sub["Security"])).any():
                        note += (" Not auctioned in the 3 months before the date: "
                                 + ", ".join(cmp_df.loc[stale & cmp_df["Security"].isin(sub["Security"]), "Security"]) + ".")
                    st.caption(note)
                    with st.expander("Which auction each rate comes from"):
                        rate_cols = [c for c in cmp_df.columns if c.startswith("Rate on")]
                        st.dataframe(cmp_df.style.format({**{c: "{:.4f}" for c in rate_cols}, "Change (bp)": "{:+.1f}"},
                                                         na_rep="-").map(_chg_color, subset=["Change (bp)"]),
                                     hide_index=True, width="stretch")

                month_val = st.radio("Monthly figure", ["Last auction of the month",
                                                        "Average of the month (weighted by amount accepted)"],
                                     horizontal=True, key="mcr_val")
                n_months = st.slider("Months to show", 3, 24, 12, key="mcr_months")

                # ---- 2. month-by-month table
                st.markdown("#### Month by month")
                first_month = (ref.to_period("M") - (n_months - 1)).to_timestamp()
                win = upto[upto["auction_date"] >= first_month].copy()
                win["Month"] = win["auction_date"].dt.to_period("M")
                if month_val.startswith("Last"):
                    mv = win.sort_values("auction_date").groupby(["Security", "Month"])["cut_off_yield"].last()
                else:
                    w = win["face_value_accepted"].fillna(0).clip(lower=0)
                    win["_wy"] = win["cut_off_yield"] * w
                    win["_w"] = w
                    agg = win.groupby(["Security", "Month"])[["_wy", "_w"]].sum()
                    simple = win.groupby(["Security", "Month"])["cut_off_yield"].mean()
                    mv = (agg["_wy"] / agg["_w"]).where(agg["_w"] > 0, simple)
                months = pd.period_range(first_month, ref, freq="M")
                mt = mv.unstack("Month").reindex(index=[x for x in secs if x in mv.index.get_level_values(0)],
                                                 columns=months)
                mt.columns = [m.strftime("%b-%y") for m in mt.columns]
                mt.index.name = "Security"
                chg = (mt.T.ffill().T.diff(axis=1) * 100).where(mt.notna())   # vs the latest earlier month with an auction
                mt_show = mt.reset_index()
                chg_show = chg.iloc[:, 1:].reset_index()
                cnt = win.groupby(["Security", "Month"]).size().unstack("Month").reindex(index=mt.index, columns=months)

                st.markdown("**Cut-off yield (%)**")
                st.dataframe(mt_show.style.format({c: "{:.4f}" for c in mt.columns}, na_rep="-"),
                             hide_index=True, width="stretch")
                st.markdown("**Change from the previous month with an auction (bp)**")
                st.dataframe(chg_show.style.format({c: "{:+.1f}" for c in chg_show.columns if c != "Security"}, na_rep="-")
                             .map(_chg_color,
                                  subset=[c for c in chg_show.columns if c != "Security"]),
                             hide_index=True, width="stretch")
                st.caption("\"-\" = no auction of that security in that month. A change is measured against the most "
                           "recent earlier month in which the security was auctioned.")

                # ---- 3. chart
                csel = st.multiselect("Securities in the chart", list(mt.index),
                                      default=[x for x in ["91 days", "182 days", "364 days", "2yr", "5yr", "10yr"]
                                               if x in mt.index], key="mcr_chart")
                long = mv.reset_index()
                long = long[long["Security"].isin(csel)].copy()
                long["Month"] = long["Month"].dt.to_timestamp()
                if len(long):
                    st.altair_chart(alt.Chart(long).mark_line(point=True).encode(
                        x=alt.X("Month:T", title=None, axis=alt.Axis(format="%b-%y")),
                        y=alt.Y("cut_off_yield:Q", title="Cut-off yield (%)", scale=alt.Scale(zero=False)),
                        color=alt.Color("Security:N", sort=secs, legend=alt.Legend(orient="bottom", title=None)),
                        tooltip=[alt.Tooltip("Security:N"), alt.Tooltip("Month:T", format="%b %Y"),
                                 alt.Tooltip("cut_off_yield:Q", title="Cut-off %", format=".4f")],
                    ).properties(height=340), width="stretch")

                # ---- Excel (all three tables)
                _buf = io.BytesIO()
                with pd.ExcelWriter(_buf, engine="openpyxl") as _xw:
                    if not wide.empty:
                        wide.replace(r"<[^>]+>", "", regex=True).to_excel(_xw, index=False, sheet_name="Rates on two dates")
                        cmp_df.to_excel(_xw, index=False, sheet_name="Source auctions")
                    else:
                        pd.DataFrame({"Note": ["No auctions"]}).to_excel(_xw, index=False, sheet_name="Rates on two dates")
                    mt_show.to_excel(_xw, index=False, sheet_name="Monthly cut-off %")
                    chg_show.to_excel(_xw, index=False, sheet_name="Monthly change bp")
                    cnt.fillna(0).astype(int).set_axis([m.strftime("%b-%y") for m in months], axis=1).reset_index() \
                        .to_excel(_xw, index=False, sheet_name="Auctions per month")
                    upto[upto["auction_date"] >= first_month][["auction_date", "Security", "securities_name", "isin",
                                                                "rem_yrs", "cut_off_yield", "face_value_accepted"]] \
                        .rename(columns={"auction_date": "Auction Date", "securities_name": "Security Name", "isin": "ISIN",
                                         "rem_yrs": "Rem. Yrs", "cut_off_yield": "Cut-off %",
                                         "face_value_accepted": "Accepted (Cr)"}) \
                        .to_excel(_xw, index=False, sheet_name="All auctions")
                st.download_button("⬇️ Download monthly cut-off report (Excel)", data=_buf.getvalue(),
                                   file_name=f"monthly_cutoff_report_{ref:%Y-%m-%d}.xlsx",
                                   mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


        # TAB 4: UPCOMING AUCTIONS
        # The calendar is kept in public.notified_amounts. Upload Bangladesh Bank's PDF (or type rows),
        # check the table, press Save. Forecasts are worked out right here from the curve.
        with yc_tab4:
            import re as _re
            import io as _io

            CAL_COLS = ["auction_date", "type", "tenor", "isin", "maturity_date", "coupon", "notified_cr"]
            _MON = r"\d{1,2}-[A-Za-z]{3}-\d{2,4}"

            def parse_bb_calendar(pdf_bytes):
                from pypdf import PdfReader
                txt = "\n".join((p.extract_text() or "") for p in PdfReader(_io.BytesIO(pdf_bytes)).pages)
                txt = _re.sub(r"[ \t]+", " ", txt)
                out = []
                pat = (r"(?m)^\s*\d{1,2}\s+(\d{1,3})\s*(?:Y(?:ears?|rs?)?)?\s*(FRTB)?.*?(BD\d{10})\s+(" + _MON + r")\s+("
                       + _MON + r")\s+(?:([\d.]+)\s*%\s+)?(" + _MON + r")\s+([\d,]+(?:\.\d+)?)")
                for m in _re.finditer(pat, txt, _re.S):
                    tn, frtb, isin, _iss, mat, cpn, auc, amt = m.groups()
                    out.append(dict(auction_date=pd.to_datetime(auc, format="mixed", dayfirst=True).date(),
                                    type="FRTB" if (frtb or "FRTB" in m.group(0)) else "Bond", tenor=f"{int(tn)}yr",
                                    isin=isin, maturity_date=pd.to_datetime(mat, format="mixed", dayfirst=True).date(),
                                    coupon=float(cpn) if cpn else None, notified_cr=float(amt.replace(",", ""))))
                return pd.DataFrame(out, columns=CAL_COLS)

            def load_calendar():
                try:
                    with engine.connect() as conn:
                        d = pd.read_sql(text("SELECT * FROM public.notified_amounts"), conn)
                except Exception:
                    d = pd.DataFrame(columns=CAL_COLS)
                for c in ["auction_date", "maturity_date"]:
                    d[c] = pd.to_datetime(d[c], errors="coerce").dt.date
                return d.reindex(columns=CAL_COLS)

            # Re-read the saved calendar on every page run (so rows added elsewhere show up at once),
            # except while a just-uploaded PDF is waiting to be reviewed and saved.
            if "cal_df" not in st.session_state or not st.session_state.get("cal_dirty", False):
                st.session_state["cal_df"] = load_calendar()

            # ---------- add / edit the calendar
            upload_pw = os.environ.get("UPLOAD_PASSWORD")
            with st.expander("➕ Add or edit auctions (upload Bangladesh Bank's calendar PDF)",
                             expanded=st.session_state["cal_df"].empty):
                pw_ok = True
                if upload_pw:
                    pw_ok = st.text_input("Password", type="password") == upload_pw
                if pw_ok:
                    up_file = st.file_uploader("Calendar PDF (T-bond re-issuance / auction calendar)", type=["pdf"])
                    if up_file is not None and st.session_state.get("cal_last_file") != up_file.file_id:
                        try:
                            new_rows = parse_bb_calendar(up_file.getvalue())
                        except Exception as ex:
                            new_rows = pd.DataFrame()
                            st.error(f"Could not read that PDF: {ex}")
                        st.session_state["cal_last_file"] = up_file.file_id
                        if new_rows.empty:
                            st.warning("No auctions found in that PDF. You can type the rows into the table below instead.")
                        else:
                            merged = pd.concat([st.session_state["cal_df"], new_rows], ignore_index=True)
                            merged["_k"] = merged["auction_date"].astype(str) + "|" + merged["isin"].fillna(merged["tenor"]).astype(str)
                            st.session_state["cal_df"] = merged.drop_duplicates("_k", keep="last").drop(columns="_k").reset_index(drop=True)
                            st.session_state["cal_dirty"] = True
                            st.success(f"Read {len(new_rows)} auctions from the PDF. Check them below, then press 💾 Save.")

                    st.caption("Edit any cell, add a row with the + at the bottom, or tick rows and press the bin to delete. "
                               "For T-bills: Type = Bill, Tenor = 91 days / 182 days / 364 days, leave ISIN, maturity and coupon blank.")
                    edited = st.data_editor(
                        st.session_state["cal_df"].sort_values("auction_date", na_position="last").reset_index(drop=True),
                        num_rows="dynamic", hide_index=True, width="stretch", key="cal_editor",
                        column_config={
                            "auction_date": st.column_config.DateColumn("Auction Date", format="DD MMM YYYY", required=True),
                            "type": st.column_config.SelectboxColumn("Type", options=["Bond", "Bill", "FRTB"], required=True),
                            "tenor": st.column_config.SelectboxColumn("Tenor", options=["91 days", "182 days", "364 days", "2yr", "3yr",
                                                                                         "5yr", "10yr", "15yr", "20yr"], required=True),
                            "isin": st.column_config.TextColumn("ISIN"),
                            "maturity_date": st.column_config.DateColumn("Maturity Date", format="DD MMM YYYY"),
                            "coupon": st.column_config.NumberColumn("Coupon %", format="%.2f"),
                            "notified_cr": st.column_config.NumberColumn("Notified (Cr)", format="%,.0f", required=True),
                        })
                    if st.button("💾 Save calendar", type="primary"):
                        save = edited.dropna(subset=["auction_date", "type", "tenor", "notified_cr"]).copy()
                        save["isin"] = save["isin"].replace("", None)
                        save.to_sql("notified_amounts", engine, schema="public", if_exists="replace", index=False)
                        st.session_state["cal_df"] = load_calendar()
                        st.session_state["cal_dirty"] = False
                        st.success(f"Saved {len(save)} auctions.")
                        st.rerun()
                else:
                    st.info("Enter the password to add or edit auctions.")

            # ---------- forecasts (shared engine: forecast_engine.py, also used by the daily GitHub run)
            import forecast_engine as fe

            try:
                flog = load_curve_sql("SELECT * FROM public.forecast_log")
                flog["auction_date"] = pd.to_datetime(flog["auction_date"])
            except Exception:
                flog = pd.DataFrame(columns=fe.LOG_COLS)
            try:
                cm_rows = load_curve_sql("SELECT data_date, rate_avg FROM public.call_money WHERE product = 'Overnight'")
            except Exception:
                cm_rows = None
            try:
                war = load_curve_sql("SELECT issue_date, tenor, weighted_avg_yield FROM public.treasury_war")
                war["issue_date"] = pd.to_datetime(war["issue_date"])
                war["tenor_norm"] = war["tenor"].str.lower()
            except Exception:
                war = pd.DataFrame(columns=["issue_date", "tenor_norm", "weighted_avg_yield"])
            try:
                pol_rows = load_curve_sql("SELECT effective_date, repo_rate, slf_rate, sdf_rate FROM public.policy_rates")
            except Exception:
                pol_rows = None
            P = fe.prepare(curve, load_curve_sql("SELECT * FROM public.auction_vs_curve"), cm_rows, pol_rows)
            today = pd.Timestamp.now(tz="Asia/Dhaka").tz_localize(None).normalize()

            st.caption("How the forecast learns: each forecast is saved before the auction and compared with the result. "
                       "If recent forecasts for a tenor kept missing in one direction, the next one is shifted by half of that "
                       "recent average miss (\"Learned Adj.\"). Low / High = forecast ± the typical size of its last 15 misses, so about "
                       "half of results should land inside. Bonds start from the curve on the day before the auction; bills from the "
                       "last cut-off plus the call money move. Pay-as-bid: bids near Low pay most but are often cut; near High are "
                       "usually accepted.")
            if flog.empty:
                st.info("The forecast log is built by the daily GitHub run. Until it has run once, forecasts are shown without "
                        "the learning step.")

            def fmt_table(t, cols, names, extra_fmt=None):
                t = t[cols].copy()
                t.columns = names
                t = t.astype(object).where(t.notna(), "-")
                f = {n: "{:.2f}%" for n in names if n.endswith("%")}
                f.update({"Rem. Yrs": "{:.2f}", "Notified (Cr)": "{:,.0f}", "Accepted (Cr)": "{:,.0f}",
                          "Call Rate Chg (bp)": "{:+.0f}", "Learned Adj. (bp)": "{:+.1f}", "Miss (bp)": "{:+.1f}",
                          "Last Cut-off Rule Miss (bp)": "{:+.1f}"})
                f.update(extra_fmt or {})
                return render_centered_html_table(t, format_dict=f)

            # upcoming
            cal = st.session_state["cal_df"].dropna(subset=["auction_date"]).copy()   # rows without an amount are still forecast
            cal["auction_date"] = pd.to_datetime(cal["auction_date"])
            cal_up = cal[cal["auction_date"] >= today]
            st.markdown("#### 🗓️ Upcoming auctions")
            if cal_up.empty:
                st.info("No upcoming auctions. Upload next month's calendar above.")
                up = pd.DataFrame()
            else:
                up = fe.forecast_calendar(cal_up, P, flog).sort_values(["auction_date", "kind", "rem_yrs"])
                mkt_now = load_snapshot("daily_securities", latest_sec_date)
                mkt = (mkt_now.drop_duplicates("ISIN").set_index("ISIN")["Market Yield"].astype(str)
                       .str.replace("%", "", regex=False).pipe(pd.to_numeric, errors="coerce")
                       if not mkt_now.empty else pd.Series(dtype=float))
                # market yield: bonds -> that bond's own GSOM yield (curve if not traded); bills -> GSOM bill yield at the tenor
                bills_now = load_snapshot("daily_bills", latest_bill_date)
                bill_curve = pd.DataFrame()
                if not bills_now.empty and {"Remaining Maturity", "Market Yield"} <= set(bills_now.columns):
                    bill_curve = pd.DataFrame({
                        "days": pd.to_numeric(bills_now["Remaining Maturity"], errors="coerce"),
                        "y": pd.to_numeric(bills_now["Market Yield"].astype(str).str.replace("%", "", regex=False),
                                           errors="coerce")}).dropna()
                    bill_curve = bill_curve[(bill_curve["days"] > 0) & (bill_curve["y"] > 0)].sort_values("days")

                def market_yield(r):
                    if r["kind"] == "Bond":
                        v = mkt.get(r["isin"], np.nan) if isinstance(r["isin"], str) else np.nan
                        return v if pd.notna(v) else r["curve_yield"]
                    if r["kind"] == "Bill" and len(bill_curve) >= 3:
                        d = pd.to_numeric(re.sub(r"\D", "", str(r["tenor"])) or np.nan)
                        return float(np.interp(d, bill_curve["days"], bill_curve["y"])) if pd.notna(d) else np.nan
                    return np.nan

                up["market_yield"] = up.apply(market_yield, axis=1)
                up["date_str"] = up["auction_date"].dt.strftime("%d %b %Y")
                up["isin_show"] = [i if isinstance(i, str) and i else "new issue" for i in up["isin"]]
                up["curve_show"] = [c if k == "Bond" else "not used for bills" for k, c in zip(up["kind"], up["curve_yield"])]
                up["call_show"] = [c if k == "Bill" else "not used for bonds" for k, c in zip(up["kind"], up["call_chg_bp"])]

                # Premium/discount: bonds pay a fixed coupon, so whether it sells above or below
                # par depends on the predicted yield vs that coupon - predicted yield below the
                # coupon means the bond is worth more than par (premium), above means less (discount).
                # Bills carry no coupon (they're pure discount instruments by construction, always
                # priced below face value), so this isn't a meaningful comparison for them - left blank.
                def prem_disc(r):
                    if r["kind"] != "Bond" or pd.isna(r.get("coupon")) or pd.isna(r["central"]):
                        return ""
                    diff_bp = (r["coupon"] - r["central"]) * 100
                    if abs(diff_bp) < 1:
                        return "Par"
                    return f"Premium (+{diff_bp:.0f}bp)" if diff_bp > 0 else f"Discount ({diff_bp:.0f}bp)"

                if "coupon" not in up.columns:
                    up["coupon"] = np.nan   # forecast_engine.py on this deploy predates the coupon pass-through
                up["coupon_show"] = [c if k == "Bond" and pd.notna(c) else "-" for k, c in zip(up["kind"], up["coupon"])]
                up["prem_disc"] = up.apply(prem_disc, axis=1)

                # WAR forecast for bills: predicted cutoff minus the typical historical gap between
                # cutoff and WAR for that tenor - reuses the cutoff model (including its call-rate
                # sensitivity) rather than fitting a separate model from the small amount of WAR
                # history collected so far. The gap itself is re-estimated from whatever WAR data
                # exists, so it recalibrates automatically as more live auctions accumulate.
                war_fc = pd.DataFrame(columns=["war_central"])
                if len(war) and flog is not None and len(flog):
                    fl = flog[flog["actual_cutoff"].notna()].copy()
                    fl["tenor_norm"] = fl["tenor"].str.lower()
                    spread_hist = fl.merge(war[["issue_date", "tenor_norm", "weighted_avg_yield"]],
                                            left_on=["auction_date", "tenor_norm"], right_on=["issue_date", "tenor_norm"])
                    spread_hist["gap_bp"] = (spread_hist["actual_cutoff"] - spread_hist["weighted_avg_yield"]) * 100
                    gap_by_tenor = spread_hist.groupby("tenor_norm")["gap_bp"].median()
                    gap_overall = spread_hist["gap_bp"].median() if len(spread_hist) else np.nan
                    n_by_tenor = spread_hist.groupby("tenor_norm")["gap_bp"].size()

                    def war_gap(tenor_norm):
                        if tenor_norm in gap_by_tenor.index:
                            return gap_by_tenor[tenor_norm], int(n_by_tenor[tenor_norm])
                        return gap_overall, 0

                    gaps = up["tenor"].str.lower().map(lambda t: war_gap(t)[0])
                    up["war_central"] = np.where(up["kind"] == "Bill", up["central"] - gaps / 100, np.nan)
                else:
                    up["war_central"] = np.nan

                st.markdown(fmt_table(
                    up,
                    ["date_str", "kind", "tenor", "isin_show", "rem_yrs", "notified_cr", "naive", "market_yield",
                     "curve_show", "call_show", "bias_bp", "low", "central", "high", "war_central", "coupon_show",
                     "prem_disc"],
                    ["Auction Date", "Type", "Tenor", "ISIN", "Rem. Yrs", "Notified (Cr)", "Last Cut-off %",
                     "Market Yield %", "Curve %", "Call Rate Chg (bp)", "Learned Adj. (bp)", "Low %", "Central %",
                     "High %", "War Central %", "Coupon %", "Premium/Discount"]), unsafe_allow_html=True)
                st.caption("Last Cut-off = previous auction of the same tenor. Market Yield = the bond's own GSOM yield "
                           "(curve if it did not trade) or, for bills, the GSOM bill yield at that tenor. War Central = "
                           "the cut-off forecast minus the typical historical gap between cut-off and WAR for that "
                           "tenor - bills only, and based on very little WAR history so far, so treat it as rough "
                           "until more live auctions accumulate. Premium/Discount compares the predicted central "
                           "yield to the bond's own coupon - bills carry no coupon, so this is bonds only.")
                if cm_rows is not None and len(cm_rows):
                    cm_last = pd.to_datetime(cm_rows["data_date"]).max()
                    if (today - cm_last).days > 4:
                        st.caption(f"Note: call money data was last updated {cm_last:%d %b %Y}, so bill forecasts include "
                                   "call-rate moves only up to that date.")

            # completed (frozen forecasts from the log, never recalculated)
            done = flog[flog["actual_cutoff"].notna() & flog["central"].notna()].sort_values(["auction_date", "kind", "rem_yrs"])
            if not done.empty:
                st.markdown("#### ✅ Completed: forecast vs actual")
                st.caption("These forecasts were frozen before each auction. \"Back-test\" rows are past auctions forecast "
                           "the same way using only information available before them; \"Live\" rows were saved by the daily run.")
                c1, c2 = st.columns([1, 3])
                with c1:
                    show_n = st.selectbox("Show", [20, 50, 100, 300], index=0, format_func=lambda n: f"Last {n} auctions")
                d = done.tail(show_n).copy()          # most recent N, shown oldest first
                d["date_str"] = d["auction_date"].dt.strftime("%d %b %Y")
                d["inside"] = np.where(d["in_band"] == 1, "✓", "✗")
                d["record"] = d["source"].map({"live": "Live", "back-test": "Back-test"})
                d["tenor_norm"] = d["tenor"].str.lower()
                d = d.merge(war[["issue_date", "tenor_norm", "weighted_avg_yield"]],
                            left_on=["auction_date", "tenor_norm"], right_on=["issue_date", "tenor_norm"], how="left")
                st.markdown(fmt_table(
                    d,
                    ["date_str", "kind", "tenor", "isin", "low", "central", "high", "actual_cutoff", "weighted_avg_yield",
                     "miss_bp", "inside", "naive_miss_bp", "record"],
                    ["Auction Date", "Type", "Tenor", "ISIN", "Low %", "Central %", "High %", "Actual %", "WAR %",
                     "Miss (bp)", "In Band", "Last Cut-off Rule Miss (bp)", "Record"]), unsafe_allow_html=True)
                st.caption("WAR = Weighted Average Rate across all accepted bids (from Bangladesh Bank's auction "
                           "press release). T-bills only for now; blank for bonds and for auctions before this was added.")

                # scorecard
                st.markdown("#### 📊 Scorecard")
                period = st.selectbox("Period", ["Last 3 months", "Last 6 months", "Last 12 months", "Since Jan 2025"], index=1)
                since = {"Last 3 months": today - pd.Timedelta(days=91), "Last 6 months": today - pd.Timedelta(days=182),
                         "Last 12 months": today - pd.Timedelta(days=365), "Since Jan 2025": pd.Timestamp("2025-01-01")}[period]
                sc = fe.scorecard(flog, since)
                if sc.empty:
                    st.info("No completed auctions in this period.")
                else:
                    st.caption("Avg Miss = average size of miss after learning. Direction: negative = actual came in below the "
                               "forecast. Inside Band % should be near 50. \"Before Learning\" and \"Last Cut-off Rule\" are the "
                               "same auctions forecast without the learning step, and by simply repeating the last cut-off.")
                    st.markdown(render_centered_html_table(sc, format_dict={
                        "Auctions": "{:.0f}", "Avg Miss (bp)": "{:.1f}", "Direction (bp)": "{:+.1f}", "Inside Band %": "{:.0f}%",
                        "Before Learning (bp)": "{:.1f}", "Last Cut-off Rule (bp)": "{:.1f}"}), unsafe_allow_html=True)
                    worse = sc[(sc["Group"] != "All") & (sc["Auctions"] >= 5) & (sc["Avg Miss (bp)"] > sc["Last Cut-off Rule (bp)"])]
                    if len(worse):
                        st.warning("The model is doing worse than simply repeating the last cut-off for: "
                                   + ", ".join(worse["Group"]) + ". Treat those forecasts with extra caution.")

            dl = pd.concat([up.drop(columns=["date_str"], errors="ignore"), flog], ignore_index=True)
            st.download_button("⬇️ Download forecasts and track record (Excel)", data=to_excel_bytes(dl, "Forecasts"),
                               file_name="auction_forecasts_track_record.xlsx",
                               mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


except Exception as e:
    st.error("🚨 An unhandled exception occurred in the app:")
    st.code(traceback.format_exc())
