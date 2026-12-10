cp engine.py engine.py.bak && cat << 'EOF' > engine.py
import datetime
import sqlite3
import time
import pandas as pd
from scraper import LiveMarketFetcher

# ---------------------------------------------------------
# 1. CAPITAL, SIZING & CONSTRAINTS
# ---------------------------------------------------------
INITIAL_CAPITAL = 1000000.0  # ₹10 Lakhs starting margin pool
AVAILABLE_CAPITAL = INITIAL_CAPITAL
fetcher = LiveMarketFetcher()

# V11 Quantitative Backtest Settings
MIN_DTE = 8
MAX_DTE = 22
MIN_CHAIN_CONCENTRATION = 0.25
PROXIMITY_THRESHOLD = 0.0075

# V11 Risk Management Multipliers
ATR_STOP_MULTIPLIER = 1.5
ATR_TSL_ACTIVATION = 2.0
ATR_TSL_TRAIL = 1.25

# 3-Tier Loop & Market Timing Settings (IST)
IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
MARKET_OPEN_TIME = datetime.time(9, 15)
MARKET_CLOSE_TIME = datetime.time(15, 45)
TIER1_EVERY_N = 10   # Check open positions every 10 universe symbols (~10-15s)
TIER2_EVERY_N = 20   # Check WATCHING symbols every 20 universe symbols (~25-30s)

def now_ist():
    return datetime.datetime.now(IST)

def is_before_market_open():
    return now_ist().time() < MARKET_OPEN_TIME

def is_market_closed():
    return now_ist().time() >= MARKET_CLOSE_TIME

def get_master_lot_sizes():
    print("Fetching official NFO lot sizes via Kite API...")
    url = "https://api.kite.trade/instruments"
    try:
        df = pd.read_csv(url)
        nfo_df = df[df['exchange'] == 'NFO'].copy()
        lot_map = nfo_df.drop_duplicates(subset=['name'])[['name', 'lot_size']]
        lot_dict = pd.Series(lot_map['lot_size'].values, index=lot_map['name'].str.strip().str.upper()).to_dict()
        print(f"Loaded official lot sizes for {len(lot_dict)} NFO tickers.")
        return lot_dict
    except Exception as e:
        print(f"Warning: Failed to fetch Kite lot sizes ({e}).")
        return {}

NSE_MASTER_LOTS = get_master_lot_sizes()
DYNAMIC_WATCHLIST = list(NSE_MASTER_LOTS.keys())

def get_lot_size(symbol):
    sym = symbol.strip().upper()
    return int(NSE_MASTER_LOTS.get(sym, 1))

# ---------------------------------------------------------
# 2. DATABASE OPERATIONS
# ---------------------------------------------------------
def log_scan_to_db(symbol, scan_rows):
    try:
        conn = sqlite3.connect("paper_trades.db", timeout=10)
        cursor = conn.cursor()
        ts = now_ist().strftime("%H:%M:%S")
        cursor.execute("DELETE FROM live_scan WHERE symbol = ?", (symbol,))
        for r in scan_rows:
            cursor.execute("""
                INSERT INTO live_scan (
                    symbol, option_type, spot, wall_strike, dist_pct,
                    concentration_pct, dte, status, reason, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                symbol, r['option_type'], r['spot'], r['wall_strike'],
                r['dist_pct'], r['concentration_pct'], r['dte'],
                r['status'], r['reason'], ts
            ))
        conn.commit()
        conn.close()
    except Exception as e:
        print(f"\n[SCAN DB ERROR] {symbol}: {e}")

def log_trade_to_db(ticker, direction, qty, entry_price, atr_pct, initial_stop_pct, wall_oi_lots=0.0):
    try:
        conn = sqlite3.connect("paper_trades.db", timeout=10)
        cursor = conn.cursor()
        ts = now_ist().strftime("%Y-%m-%d %H:%M:%S")

        cursor.execute("""
            INSERT INTO trades (
                symbol, direction, qty, entry_price, atr_pct,
                current_stop_pct, mfe_pct, tsl_active,
                status, exit_price, net_pnl, entry_time, exit_time, wall_oi_lots
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            ticker, direction, qty, entry_price, atr_pct,
            initial_stop_pct, 0.0, 0, 'OPEN', None, 0.0, ts, None, round(wall_oi_lots, 1)
        ))
        conn.commit()
        conn.close()
        print(
            f"[DB] Logged {direction} trade for {ticker} @ ₹{entry_price:.2f} | "
            f"ATR: {atr_pct*100:.2f}% | Stop: {initial_stop_pct*100:.2f}% | Wall OI: {wall_oi_lots:.0f} lots"
        )
    except Exception as e:
        print(f"[DB ERROR] Failed to log trade: {e}")

def get_open_positions():
    try:
        conn = sqlite3.connect("paper_trades.db", timeout=10)
        cursor = conn.cursor()
        cursor.execute("""
            SELECT id, symbol, direction, qty, entry_price, atr_pct,
                   current_stop_pct, mfe_pct, tsl_active
            FROM trades WHERE status = 'OPEN'
        """)
        rows = cursor.fetchall()
        conn.close()
        return rows
    except Exception as e:
        print(f"[DB ERROR] Failed to fetch open positions: {e}")
        return []

def close_trade_in_db(trade_id, exit_price, pnl):
    try:
        conn = sqlite3.connect("paper_trades.db", timeout=10)
        cursor = conn.cursor()
        ts = now_ist().strftime("%Y-%m-%d %H:%M:%S")
        cursor.execute("""
            UPDATE trades
            SET status = 'STOPPED_OUT', exit_price = ?, net_pnl = ?, exit_time = ?
            WHERE id = ?
        """, (exit_price, pnl, ts, trade_id))
        conn.commit()
        conn.close()
        print(f"[DB] Closed trade ID {trade_id} @ ₹{exit_price:.2f} | Net PnL: ₹{pnl:,.2f}")
    except Exception as e:
        print(f"[DB ERROR] Failed to close trade: {e}")

def update_mfe_and_stop(trade_id, mfe_pct, current_stop_pct, tsl_active):
    try:
        conn = sqlite3.connect("paper_trades.db", timeout=10)
        cursor = conn.cursor()
        cursor.execute("""
            UPDATE trades
            SET mfe_pct = ?, current_stop_pct = ?, tsl_active = ?
            WHERE id = ?
        """, (mfe_pct, current_stop_pct, tsl_active, trade_id))
        conn.commit()
        conn.close()
    except Exception:
        pass

def sync_available_capital():
    """Recalculates available capital from SQLite: Initial + Realized PnL - Open Locked Margin."""
    global AVAILABLE_CAPITAL
    try:
        conn = sqlite3.connect("paper_trades.db", timeout=10)
        cursor = conn.cursor()
        cursor.execute("SELECT COALESCE(SUM(net_pnl), 0.0) FROM trades WHERE status != 'OPEN'")
        realized_pnl = cursor.fetchone()[0] or 0.0
        cursor.execute("SELECT COALESCE(SUM(entry_price * qty * 0.20), 0.0) FROM trades WHERE status = 'OPEN'")
        locked_margin = cursor.fetchone()[0] or 0.0
        conn.close()
        AVAILABLE_CAPITAL = INITIAL_CAPITAL + realized_pnl - locked_margin
    except Exception as e:
        print(f"[DB ERROR] Failed to sync capital: {e}")
    return AVAILABLE_CAPITAL

# ---------------------------------------------------------
# 3. TIER 1: RISK MANAGEMENT & FAST POSITION MONITORING
# ---------------------------------------------------------
def calculate_indian_futures_fees(entry_price, exit_price, qty, direction):
    entry_val = entry_price * qty
    exit_val = exit_price * qty
    total_val = entry_val + exit_val

    entry_brokerage = min(entry_val * 0.0003, 20.0) + min(exit_val * 0.0003, 20.0)
    stt = (exit_val if direction == "BUY" else entry_val) * 0.0005
    txn = total_val * 0.000019
    sebi = total_val * 0.000001
    stamp = (entry_val if direction == "BUY" else exit_val) * 0.00002
    gst = (entry_brokerage + txn + sebi) * 0.18

    return entry_brokerage + stt + txn + sebi + stamp + gst

def manage_open_positions():
    """Tier 1: Fast batched LTP check on active futures for all open positions."""
    open_trades = get_open_positions()
    if not open_trades:
        return

    today = now_ist().date()
    fut_key_map = {}
    for trade in open_trades:
        symbol = trade[1]
        active_fut = fetcher._get_active_future(symbol, today)
        if active_fut:
            fut_key_map[symbol] = f"NFO:{active_fut['tradingsymbol']}"

    if not fut_key_map:
        return

    try:
        ltp_data = fetcher.kite.ltp(list(set(fut_key_map.values())))
    except Exception as e:
        print(f"\n[TIER 1 LTP ERROR] {e}")
        return

    for trade in open_trades:
        trade_id, symbol, direction, qty, entry_price, atr_pct, current_stop_pct, mfe_pct, tsl_active = trade
        fut_key = fut_key_map.get(symbol)
        spot = ltp_data.get(fut_key, {}).get('last_price', 0) if fut_key else 0
        if not spot:
            continue

        try:
            # 1. Calculate Live Return
            pnl_pct = (spot - entry_price) / entry_price if direction == "BUY" else (entry_price - spot) / entry_price
            db_update_needed = False

            # 2. Track Maximum Favourable Excursion (MFE)
            if pnl_pct > mfe_pct:
                mfe_pct = pnl_pct
                db_update_needed = True

            # 3. Dynamic TSL Logic (Mirrored from v11)
            dynamic_tsl_activation = atr_pct * ATR_TSL_ACTIVATION
            dynamic_tsl_trail = atr_pct * ATR_TSL_TRAIL

            if not tsl_active and mfe_pct >= dynamic_tsl_activation:
                tsl_active = 1
                print(f"\n[TSL ACTIVATED] {symbol} crossed ATR threshold.")
                db_update_needed = True

            if tsl_active:
                calculated_tsl_stop = mfe_pct - dynamic_tsl_trail
                if calculated_tsl_stop > current_stop_pct:
                    current_stop_pct = calculated_tsl_stop
                    db_update_needed = True

            if db_update_needed:
                update_mfe_and_stop(trade_id, mfe_pct, current_stop_pct, tsl_active)

            # 4. Evaluate Stop/TSL Exit
            if pnl_pct <= current_stop_pct:
                gross_pnl = (spot - entry_price) * qty if direction == "BUY" else (entry_price - spot) * qty
                fees = calculate_indian_futures_fees(entry_price, spot, qty, direction)
                net_pnl = gross_pnl - fees

                reason = "TSL HIT" if tsl_active else "STOPPED OUT"
                print(f"\n[{reason}] {symbol} exited at ₹{spot:.2f} | Net PnL: ₹{net_pnl:,.2f}")

                close_trade_in_db(trade_id, spot, net_pnl)
                sync_available_capital()

        except Exception as e:
            print(f"\nError managing position {symbol}: {e}")

# ---------------------------------------------------------
# 4. ENTRY EXECUTION & SINGLE-SYMBOL SCANNER
# ---------------------------------------------------------
def process_signal(ticker, entry_price, direction, wall_oi_lots=0.0):
    open_symbols = [row[1] for row in get_open_positions()]
    if ticker in open_symbols:
        return

    qty = get_lot_size(ticker)
    margin_required = qty * entry_price * 0.20

    if margin_required > AVAILABLE_CAPITAL:
        print(f"\nInsufficient capital for {ticker}.")
        return

    # Fetch ATR for dynamic stop (fallback to 2% if YF fails)
    atr_val = fetcher.get_daily_atr(ticker)
    atr_pct = (atr_val / 100.0) if atr_val and atr_val > 0 else 0.02
    initial_stop_pct = -(atr_pct * ATR_STOP_MULTIPLIER)

    log_trade_to_db(ticker, direction, qty, entry_price, atr_pct, initial_stop_pct, wall_oi_lots)
    sync_available_capital()

def scan_symbol(symbol):
    """Scans a single symbol, updates live_scan DB, and returns True if it is WATCHING."""
    walls = fetcher.fetch_live_walls(symbol)
    if not walls:
        log_scan_to_db(symbol, [{
            'option_type': '-', 'spot': 0.0, 'wall_strike': 0.0,
            'dist_pct': None, 'concentration_pct': 0.0, 'dte': 0,
            'status': 'IGNORED', 'reason': 'No valid wall (OI < 300 lots or no data)'
        }])
        return False

    spot = walls[0]['SPOT']
    pe_wall = next((w for w in walls if w['OPTION_TYP'] == 'PE'), None)
    ce_wall = next((w for w in walls if w['OPTION_TYP'] == 'CE'), None)

    if pe_wall and ce_wall and (pe_wall['WALL_STRIKE'] == ce_wall['WALL_STRIKE']):
        dist_pct = round(abs(spot - pe_wall['WALL_STRIKE']) / spot * 100, 2) if spot > 0 else None
        log_scan_to_db(symbol, [{
            'option_type': 'PE/CE', 'spot': spot, 'wall_strike': pe_wall['WALL_STRIKE'],
            'dist_pct': dist_pct, 'concentration_pct': 0.0,
            'dte': pe_wall.get('DAYS_TO_EXPIRY', 0),
            'status': 'IGNORED', 'reason': 'PE & CE Wall on Same Strike'
        }])
        return False

    scan_rows = []
    is_watching = False

    for wall, opt_type, direction in [(pe_wall, 'PE', 'BUY'), (ce_wall, 'CE', 'SELL')]:
        if not wall:
            continue
        dte = wall.get('DAYS_TO_EXPIRY', 0)
        wall_oi = wall.get('WALL_OI', 0)
        total_oi = wall.get('TOTAL_TYPE_OI', 1)
        conc = (wall_oi / total_oi) if total_oi > 0 else 0.0
        dist = abs(spot - wall['WALL_STRIKE']) / spot if spot > 0 else 999.0

        if not (MIN_DTE <= dte <= MAX_DTE):
            status = 'IGNORED'
            reason = f'DTE out of range ({dte}d)'
        elif conc < MIN_CHAIN_CONCENTRATION:
            status = 'IGNORED'
            reason = f'Low Concentration ({conc*100:.1f}% < 25%)'
        elif dist > PROXIMITY_THRESHOLD:
            gap = (dist - PROXIMITY_THRESHOLD) * 100
            status = 'WATCHING'
            reason = f'Wall Valid — {gap:.2f}% away from trigger'
            is_watching = True
        else:
            status = 'SIGNAL'
            reason = f'TRIGGERED ({direction})'
            print(f"\n⚡ SIGNAL FOUND: {symbol} {opt_type} Wall at {wall['WALL_STRIKE']} ({wall_oi:.0f} lots)")
            process_signal(symbol, spot, direction, wall_oi_lots=wall_oi)

        scan_rows.append({
            'option_type': opt_type,
            'spot': round(spot, 2),
            'wall_strike': wall['WALL_STRIKE'],
            'dist_pct': round(dist * 100, 2),
            'concentration_pct': round(conc * 100, 1),
            'dte': dte,
            'status': status,
            'reason': reason
        })

    if scan_rows:
        log_scan_to_db(symbol, scan_rows)

    return is_watching

def run_tier2_watchlist(watching_symbols):
    """Tier 2: High-frequency sweep of currently WATCHING symbols."""
    if not watching_symbols:
        return
    for w_sym in list(watching_symbols):
        if is_market_closed():
            break
        still_watching = scan_symbol(w_sym)
        if not still_watching:
            watching_symbols.discard(w_sym)
        time.sleep(0.5)

# ---------------------------------------------------------
# 5. MAIN 3-TIER QUANTITATIVE LOOP
# ---------------------------------------------------------
def run_engine():
    sync_available_capital()
    print(f"\n🚀 Engine Active | Universe: {len(DYNAMIC_WATCHLIST)} Symbols | Capital: ₹{AVAILABLE_CAPITAL:,.2f}")
    print(f"⏰ Market window: {MARKET_OPEN_TIME.strftime('%H:%M')} – {MARKET_CLOSE_TIME.strftime('%H:%M')} IST")
    watching_symbols = set()

    while True:
        try:
            if is_before_market_open():
                print(
                    f"⏳ [{now_ist().strftime('%H:%M:%S')} IST] Waiting for "
                    f"{MARKET_OPEN_TIME.strftime('%H:%M')} IST market open...      ",
                    end="\r", flush=True
                )
                time.sleep(15)
                continue

            if is_market_closed():
                print(f"\n🔔 [{now_ist().strftime('%H:%M:%S')} IST] F&O Market Closed (15:45). Stopping engine cleanly.")
                break

            manage_open_positions()

            cycle_start = time.time()
            symbols_scanned = 0

            for symbol in DYNAMIC_WATCHLIST:
                if is_market_closed():
                    break

                time.sleep(1)
                symbols_scanned += 1

                # --- LIVE INLINE TELEMETRY ---
                print(
                    f"🔍 [{symbols_scanned}/{len(DYNAMIC_WATCHLIST)}] {symbol} "
                    f"| Watchlist: {len(watching_symbols)}      ",
                    end="\r", flush=True
                )

                is_watching = scan_symbol(symbol)
                if is_watching:
                    watching_symbols.add(symbol)
                else:
                    watching_symbols.discard(symbol)

                # --- TIER 1: ACTIVE POSITIONS (~every 10-15s) ---
                if symbols_scanned % TIER1_EVERY_N == 0:
                    manage_open_positions()

                # --- TIER 2: WATCHLIST HYPER-LOOP (~every 25-30s) ---
                if symbols_scanned % TIER2_EVERY_N == 0 and watching_symbols:
                    run_tier2_watchlist(watching_symbols)

            if is_market_closed():
                print(f"\n🔔 [{now_ist().strftime('%H:%M:%S')} IST] F&O Market Closed (15:45). Stopping engine cleanly.")
                break

            print("")  # Drop down a line so heartbeat doesn't overwrite inline tracker

            cycle_time = round(time.time() - cycle_start, 1)
            ts = now_ist().strftime("%H:%M:%S")
            open_count = len(get_open_positions())
            print(
                f"[{ts} IST] Scan complete in {cycle_time}s | Scanned: {symbols_scanned} "
                f"| Watchlist: {len(watching_symbols)} | Open Pos: {open_count} | Cap: ₹{AVAILABLE_CAPITAL:,.2f}"
            )

            time.sleep(30)

        except KeyboardInterrupt:
            print("\n🛑 Engine stopped manually.")
            break
        except Exception as e:
            print(f"\n[ERROR] Cycle failed: {e}")
            time.sleep(10)

if __name__ == "__main__":
    conn = sqlite3.connect("paper_trades.db")
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute('''CREATE TABLE IF NOT EXISTS trades (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        symbol TEXT, direction TEXT, qty INTEGER,
                        entry_price REAL, atr_pct REAL, current_stop_pct REAL,
                        mfe_pct REAL, tsl_active INTEGER,
                        status TEXT, exit_price REAL, net_pnl REAL,
                        entry_time TEXT, exit_time TEXT, wall_oi_lots REAL)''')
    # Safe migration if paper_trades.db already exists without wall_oi_lots
    try:
        conn.execute("ALTER TABLE trades ADD COLUMN wall_oi_lots REAL DEFAULT 0.0")
    except sqlite3.OperationalError:
        pass
    conn.execute('''CREATE TABLE IF NOT EXISTS live_scan (
                        symbol TEXT,
                        option_type TEXT,
                        spot REAL,
                        wall_strike REAL,
                        dist_pct REAL,
                        concentration_pct REAL,
                        dte INTEGER,
                        status TEXT,
                        reason TEXT,
                        updated_at TEXT,
                        PRIMARY KEY (symbol, option_type))''')
    conn.close()
    run_engine()
EOF
