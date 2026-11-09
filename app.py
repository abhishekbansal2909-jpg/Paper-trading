import streamlit as st
import sqlite3
import pandas as pd
import os

st.set_page_config(page_title="V11 Quant Dashboard", layout="wide")

st.title("📈 V11 Engine Command Center")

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

