import pandas as pd
import yfinance as yf
import time
from datetime import datetime
from kiteconnect import KiteConnect

class LiveMarketFetcher:
    def __init__(self):
        with open("access_token.txt", "r") as f:
            access_token = f.read().strip()

        self.kite = KiteConnect(api_key="gr22tustem7ihfgg")
        self.kite.set_access_token(access_token)

        # Cache all NFO option instruments once at startup
        self.options_by_symbol = {}
        try:
            instruments = self.kite.instruments("NFO")
            for inst in instruments:
                if inst.get('instrument_type') in ('CE', 'PE'):
                    name = inst['name']
                    self.options_by_symbol.setdefault(name, []).append(inst)
        except Exception as e:
            print(f"Failed to load NFO instruments: {e}")

    def get_daily_atr(self, symbol, lookback=7):
        """Fetches last 15 days from Yahoo Finance to calculate 7-day ATR safely."""
        yf_index_map = {"NIFTY": "^NSEI", "BANKNIFTY": "^NSEBANK"}
        yf_symbol = yf_index_map.get(symbol, f"{symbol}.NS")
        try:
            df = yf.download(yf_symbol, period="15d", progress=False)
            if df.empty: return None
            df['Return'] = df['Close'].pct_change().abs() * 100.0
            return df['Return'].rolling(window=lookback).mean().iloc[-1]
        except Exception:
            return None

    def fetch_live_walls(self, symbol, min_oi_threshold=5000):
        try:
            today = datetime.now().date()
            chain = [i for i in self.options_by_symbol.get(symbol, []) if i['expiry'] >= today]
            if not chain:
                return []

            index_spot_map = {
                "NIFTY": "NSE:NIFTY 50",
                "BANKNIFTY": "NSE:NIFTY BANK",
                "FINNIFTY": "NSE:NIFTY FIN SERVICE",
                "MIDCPNIFTY": "NSE:NIFTY MID SELECT",
            }
            spot_key = index_spot_map.get(symbol, f"NSE:{symbol}")
            req_keys = [spot_key] + [f"NFO:{i['tradingsymbol']}" for i in chain]

            # Fetch quotes in safe batches (Kite limit is 500 per call)
            quotes = {}
            for idx in range(0, len(req_keys), 450):
                batch = req_keys[idx:idx + 450]
                quotes.update(self.kite.quote(batch))

            spot = quotes.get(spot_key, {}).get('last_price', 0)
            if not spot:
                return []

            walls = []
            for opt_type in ['CE', 'PE']:
                rows = []
                for inst in chain:
                    if inst['instrument_type'] != opt_type:
                        continue
                    q = quotes.get(f"NFO:{inst['tradingsymbol']}", {})
                    lot_size = inst.get('lot_size') or 1
                    oi_contracts = q.get('oi', 0) / lot_size
                    rows.append((inst['strike'], oi_contracts, inst['expiry']))

                if not rows:
                    continue

                total_oi = sum(oi for _, oi, _ in rows)
                valid = [r for r in rows if r[1] >= min_oi_threshold]
                if not valid:
                    continue

                wall_strike, wall_oi, exp_date = max(valid, key=lambda x: x[1])
                dte = (exp_date - today).days

                walls.append({
                    'SYMBOL': symbol,
                    'SPOT': spot,
                    'OPTION_TYP': opt_type,
                    'WALL_STRIKE': wall_strike,
                    'WALL_OI': wall_oi,
                    'TOTAL_TYPE_OI': total_oi,
                    'CONCENTRATION': wall_oi / total_oi if total_oi > 0 else 0,
                    'DIST_PCT': abs(((wall_strike - spot) / spot) * 100.0),
                    'DAYS_TO_EXPIRY': dte  # Feed for engine's DTE filter
                })

            return walls
        except Exception as e:
            print(f"Kite fetch error for {symbol}: {e}")
            time.sleep(1)
            return []
