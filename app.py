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
st.button("🔄 Refresh Data") # Simple button to force Streamlit to rerun and pull fresh DB data

try:
    if os.path.exists("paper_trades.db"):
        conn = sqlite3.connect("paper_trades.db")
        df = pd.read_sql_query("SELECT * FROM trades", conn)
        conn.close()
        
        if not df.empty:
            open_trades = df[df['status'] == 'OPEN'].copy()
            closed_trades = df[df['status'] != 'OPEN'].copy()
            
            # Top Level Metrics
            col1, col2, col3 = st.columns(3)
            col1.metric("Active Positions", len(open_trades))
            col2.metric("Closed Trades", len(closed_trades))
            
            realized_pnl = closed_trades['net_pnl'].sum() if not closed_trades.empty else 0.0
            col3.metric("Realized PnL (INR)", f"₹ {realized_pnl:,.2f}")
            
            # Active Positions Table
            st.write("### 🟢 Active Open Positions")
            if not open_trades.empty:
                display_cols = ['symbol', 'direction', 'qty', 'entry_price', 'current_stop_pct', 'mfe_pct', 'tsl_active', 'entry_time']
                st.dataframe(open_trades[display_cols], use_container_width=True, hide_index=True)
            else:
                st.info("No open positions. Engine is hunting.")
                
            # Historical Trades Table
            st.write("### 🔴 Trade History")
            if not closed_trades.empty:
                hist_cols = ['symbol', 'direction', 'net_pnl', 'entry_price', 'exit_price', 'status', 'exit_time']
                # Sort to show newest closed trades first
                closed_trades = closed_trades.sort_values(by='id', ascending=False)
                st.dataframe(closed_trades[hist_cols], use_container_width=True, hide_index=True)
            else:
                st.write("No closed trades yet.")
        else:
            st.info("Database is connected, but no trades have been logged yet.")
    else:
        st.warning("Database 'paper_trades.db' not found. It will be created when the engine finds its first trade.")
except Exception as e:
    st.error(f"Error reading database: {e}")
