import streamlit as st
import sqlite3
import pandas as pd
import os
import calendar
from datetime import datetime, date, timedelta

st.set_page_config(page_title="V11 Quant Dashboard", layout="wide")

st.title("📈 V11 Engine Command Center")

# --- 0. DTE & ENGINE SCHEDULE (22 to 8 DTE WINDOW) ---
def get_last_tuesday(year, month):
    last_day = calendar.monthrange(year, month)[1]
    d = date(year, month, last_day)
    while d.weekday() != 1:  # 1 = Tuesday
        d -= timedelta(days=1)
    return d

today = datetime.now().date()
expiry_date = get_last_tuesday(today.year, today.month)
dte = (expiry_date - today).days

# If we are past the 8 DTE cutoff for this month, roll over to next month's cycle
if dte < 8:
    next_month = today.month + 1 if today.month < 12 else 1
    next_year = today.year if today.month < 12 else today.year + 1
    expiry_date = get_last_tuesday(next_year, next_month)
    dte = (expiry_date - today).days

window_start = expiry_date - timedelta(days=22)
window_end = expiry_date - timedelta(days=8)
is_active_window = 8 <= dte <= 22

st.subheader("🗓️ Cycle Schedule & DTE Window")
c1, c2, c3, c4 = st.columns(4)
c1.metric("Target Expiry", expiry_date.strftime("%d %b %Y"))
c2.metric("Current DTE", f"{dte} Days")
c3.metric("Active Window (22–8 DTE)", f"{window_start.strftime('%d %b')} – {window_end.strftime('%d %b')}")
c4.metric("Engine Status", "🟢 ACTIVE" if is_active_window else "⏸️ STANDBY")

if is_active_window:
    st.success(f"**ACTIVE WINDOW:** Today is **{dte} DTE**. Refresh your Kite token and run the engine today!")
else:
    days_to_wait = (window_start - today).days
    st.info(
        f"**STANDBY MODE:** No need to refresh Kite tokens today. "
        f"Start the engine on **{window_start.strftime('%A, %d %b %Y')}** (in **{days_to_wait} days**)."
    )

st.divider()

# --- 1. TOKEN BRIDGE ---
with st.expander("🔑 Daily API Authorization", expanded=False):
    st.write("Zerodha tokens expire at 6:00 AM IST. Paste the fresh daily token below.")
    new_token = st.text_input("Kite Request Token:", type="password")
    if st.button("Update Token for Engine"):
        if new_token:
            with open("kite_token.txt", "w") as f:
                f.write(new_token.strip())
            st.success("Token locked in. The AWS engine will read this at 9:15 AM.")
        else:
            st.error("Please paste a valid token.")

st.divider()

# --- 2. LIVE DATABASE TELEMETRY ---
st.subheader("📡 Live Market Telemetry")
st.button("🔄 Refresh Data")

if os.path.exists("paper_trades.db"):
    try:
        conn = sqlite3.connect("paper_trades.db", timeout=10)
        
        # --- TRADES SECTION ---
        try:
            df = pd.read_sql_query("SELECT * FROM trades", conn)
        except Exception:
            df = pd.DataFrame()

        if not df.empty:
            open_trades = df[df['status'] == 'OPEN'].copy()
            closed_trades = df[df['status'] != 'OPEN'].copy()
            
            col1, col2, col3 = st.columns(3)
            col1.metric("Active Positions", len(open_trades))
            col2.metric("Closed Trades", len(closed_trades))
            
            realized_pnl = closed_trades['net_pnl'].sum() if not closed_trades.empty else 0.0
            col3.metric("Realized PnL (INR)", f"₹ {realized_pnl:,.2f}")
            
            st.write("### 🟢 Active Open Positions")
            if not open_trades.empty:
                display_cols = ['symbol', 'direction', 'qty', 'entry_price', 'current_stop_pct', 'mfe_pct', 'tsl_active', 'entry_time']
                st.dataframe(open_trades[display_cols], use_container_width=True, hide_index=True)
            else:
                st.info("No open positions. Engine is hunting.")
                
            st.write("### 🔴 Trade History")
            if not closed_trades.empty:
                hist_cols = ['symbol', 'direction', 'net_pnl', 'entry_price', 'exit_price', 'status', 'exit_time']
                closed_trades = closed_trades.sort_values(by='id', ascending=False)
                st.dataframe(closed_trades[hist_cols], use_container_width=True, hide_index=True)
            else:
                st.write("No closed trades yet.")
        else:
            st.info("Database is connected, but no trades have been logged yet.")

        st.divider()

        # --- 3. LIVE SCANNER & PROXIMITY RADAR ---
        st.subheader("🎯 Live Scanner & Proximity Radar")
        try:
            scan_df = pd.read_sql_query("SELECT * FROM live_scan", conn)
        except Exception:
            scan_df = pd.DataFrame()

        if not scan_df.empty:
            m1, m2, m3, m4 = st.columns(4)
            m1.metric("Scrips Scanned", scan_df['symbol'].nunique())
            m2.metric("🔥 Watching (Valid Wall)", len(scan_df[scan_df['status'] == 'WATCHING']))
            m3.metric("⚡ Signals Triggered", len(scan_df[scan_df['status'] == 'SIGNAL']))
            m4.metric("🚫 Ignored", len(scan_df[scan_df['status'] == 'IGNORED']))

            # Closest to Trigger Table
            st.write("### 🔥 Closest to Trigger (Passed DTE & ≥25% Concentration)")
            radar_df = scan_df[scan_df['status'].isin(['SIGNAL', 'WATCHING'])].copy()
            if not radar_df.empty:
                radar_df = radar_df.sort_values(by='dist_pct', ascending=True)
                st.dataframe(
                    radar_df[['symbol', 'option_type', 'spot', 'wall_strike', 'dist_pct', 'concentration_pct', 'dte', 'status', 'reason', 'updated_at']],
                    use_container_width=True,
                    hide_index=True
                )
            else:
                st.info("No stocks currently meet both DTE and ≥25% Concentration criteria.")

            # Full Scanner Feed with Search & Filter
            st.write("### 📋 Full Scanner Feed")
            f1, f2 = st.columns([1, 2])
            status_filter = f1.selectbox("Filter by Status", ["ALL", "WATCHING", "SIGNAL", "IGNORED"])
            search_sym = f2.text_input("Search Symbol (e.g. RELIANCE, HDFCBANK)").strip().upper()

            filtered_df = scan_df.copy()
            if status_filter != "ALL":
                filtered_df = filtered_df[filtered_df['status'] == status_filter]
            if search_sym:
                filtered_df = filtered_df[filtered_df['symbol'].str.contains(search_sym, na=False)]

            filtered_df = filtered_df.sort_values(by=['status', 'dist_pct'], ascending=[False, True], na_position='last')
            st.dataframe(
                filtered_df[['symbol', 'option_type', 'spot', 'wall_strike', 'dist_pct', 'concentration_pct', 'dte', 'status', 'reason', 'updated_at']],
                use_container_width=True,
                hide_index=True
            )
        else:
            st.info("Scanner feed is empty. It will populate live as soon as the backend starts scanning.")

        conn.close()
    except Exception as e:
        st.error(f"Error reading database: {e}")
else:
    st.warning("Database 'paper_trades.db' not found. It will be created automatically when you start the engine tomorrow.")
