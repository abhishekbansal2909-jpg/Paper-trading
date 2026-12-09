import streamlit as st
import sqlite3
import pandas as pd
import os
import calendar
from datetime import datetime, date, timedelta
from kiteconnect import KiteConnect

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

# Dynamic Futures Suffix (e.g., "26DECFUT")
FUT_SUFFIX = expiry_date.strftime("%y%b").upper() + "FUT"
KITE_API_KEY = os.getenv("KITE_API_KEY", "gr22tustem7ihfgg")

@st.cache_data(ttl=5, show_spinner=False)
def fetch_live_futures_ltp(contracts: tuple[str, ...]):
    """Fetch live NFO futures LTPs in one batched Kite API call."""
    if not contracts:
        return {}, None

    # Check common token filenames used by the engine
    token_path = next(
        (p for p in ["access_token.txt", "kite_access_token.txt", "kite_token.txt"] if os.path.exists(p)),
        None,
    )
    if not token_path:
        return {}, "No Kite token file found"

    try:
        with open(token_path, "r") as f:
            access_token = f.read().strip()
        if not access_token:
            return {}, "Kite token file is empty"

        kite = KiteConnect(api_key=KITE_API_KEY)
        kite.set_access_token(access_token)

        keys = [f"NFO:{c}" for c in contracts]
        quotes = kite.ltp(keys)
        ltp_map = {c: quotes[f"NFO:{c}"]["last_price"] for c in contracts if f"NFO:{c}" in quotes}
        return ltp_map, None
    except Exception as e:
        return {}, str(e)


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
if st.button("🔄 Refresh Data"):
    fetch_live_futures_ltp.clear()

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

            realized_pnl = float(closed_trades['net_pnl'].sum()) if not closed_trades.empty else 0.0
            unrealized_pnl_total = 0.0
            ltp_error = None

            if not open_trades.empty:
                # Build active futures contract name
                if 'tradingsymbol' in open_trades.columns and open_trades['tradingsymbol'].notna().all():
                    open_trades['contract'] = open_trades['tradingsymbol']
                else:
                    open_trades['contract'] = open_trades['symbol'].astype(str) + FUT_SUFFIX

                # Fetch live LTPs in one batched call
                ltp_map, ltp_error = fetch_live_futures_ltp(tuple(open_trades['contract'].unique()))
                open_trades['ltp'] = open_trades['contract'].map(ltp_map)

                # Calculate Stop-Loss Price (₹) & Live Unrealized PnL (₹ and %)
                is_buy = open_trades['direction'].str.upper() == 'BUY'
                open_trades['stop_price'] = open_trades['entry_price'] * (
                    1 + open_trades['current_stop_pct'].where(is_buy, -open_trades['current_stop_pct'])
                )

                price_diff = (open_trades['ltp'] - open_trades['entry_price']).where(
                    is_buy, open_trades['entry_price'] - open_trades['ltp']
                )
                open_trades['unrealized_pnl'] = price_diff * open_trades['qty']
                open_trades['unrealized_pnl_pct'] = (price_diff / open_trades['entry_price']) * 100.0
                open_trades['stop_display_pct'] = open_trades['current_stop_pct'] * 100.0
                open_trades['mfe_display_pct'] = open_trades['mfe_pct'] * 100.0

                unrealized_pnl_total = float(open_trades['unrealized_pnl'].sum(skipna=True))

            combined_pnl = realized_pnl + unrealized_pnl_total

            col1, col2, col3, col4, col5 = st.columns(5)
            col1.metric("Active Positions", len(open_trades))
            col2.metric("Closed Trades", len(closed_trades))
            col3.metric("Realized PnL (INR)", f"₹ {realized_pnl:,.2f}")
            col4.metric("Unrealized MTM (INR)", f"₹ {unrealized_pnl_total:,.2f}")
            col5.metric("Combined PnL (INR)", f"₹ {combined_pnl:,.2f}")

            if ltp_error:
                st.warning(f"Live LTP feed unavailable ({ltp_error}). Showing saved DB state.")

            st.write("### 🟢 Active Open Positions")
            if not open_trades.empty:
                display_cols = [
                    'contract', 'direction', 'qty', 'entry_price', 'ltp',
                    'unrealized_pnl', 'unrealized_pnl_pct', 'stop_price',
                    'stop_display_pct', 'mfe_display_pct', 'tsl_active', 'entry_time'
                ]

                def color_pnl(val):
                    if pd.isna(val):
                        return ""
                    if val > 0:
                        return "color: #00c853; font-weight: 600;"
                    if val < 0:
                        return "color: #ff5252; font-weight: 600;"
                    return ""

                styled_open = open_trades[display_cols].style.map(
                    color_pnl, subset=['unrealized_pnl', 'unrealized_pnl_pct']
                )

                st.dataframe(
                    styled_open,
                    use_container_width=True,
                    hide_index=True,
                    column_config={
                        "contract": st.column_config.TextColumn("Contract", pinned=True),
                        "direction": st.column_config.TextColumn("Side"),
                        "qty": st.column_config.NumberColumn("Qty", format="%d"),
                        "entry_price": st.column_config.NumberColumn("Entry (₹)", format="₹%.2f"),
                        "ltp": st.column_config.NumberColumn("Live LTP (₹)", format="₹%.2f"),
                        "unrealized_pnl": st.column_config.NumberColumn("Unrealized PnL (₹)", format="₹%,.2f"),
                        "unrealized_pnl_pct": st.column_config.NumberColumn("Unrealized (%)", format="%.2f%%"),
                        "stop_price": st.column_config.NumberColumn("Stop Loss (₹)", format="₹%.2f"),
                        "stop_display_pct": st.column_config.NumberColumn("SL (%)", format="%.2f%%"),
                        "mfe_display_pct": st.column_config.NumberColumn("Peak MFE (%)", format="%.2f%%"),
                        "tsl_active": st.column_config.NumberColumn("TSL", format="%d"),
                        "entry_time": st.column_config.TextColumn("Entry Time"),
                    },
                )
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
