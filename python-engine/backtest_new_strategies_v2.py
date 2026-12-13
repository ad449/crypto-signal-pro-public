"""
Backtest for 8 new crypto trading strategies.
Fetches candles from Binance Futures REST API and simulates each strategy.
"""
import sys
import time
import json
import requests
import numpy as np
import talib
from collections import defaultdict

# ── Config ──────────────────────────────────────────────────────────────────
PAIRS = [
    "BTCUSDT","ETHUSDT","SOLUSDT","BNBUSDT","ADAUSDT",
    "DOTUSDT","LINKUSDT","AVAXUSDT","MATICUSDT","NEARUSDT",
    "ATOMUSDT","LTCUSDT","UNIUSDT","AAVEUSDT","SUSHIUSDT",
    "COMPUSDT","CRVUSDT","SNXUSDT","YFIUSDT","MKRUSDT",
    "DOGEUSDT","SHIBUSDT","PEPEUSDT","FLOKIUSDT","BONKUSDT",
    "WIFUSDT","MEMEUSDT","LUNCUSDT","XRPUSDT","TRXUSDT",
    "XLMUSDT","VETUSDT","ICPUSDT","ALGOUSDT","FILUSDT",
    "SANDUSDT","MANAUSDT","GALAUSDT","AXSUSDT","RNDRUSDT",
]

TIMEFRAMES = {
    "15m": {"label": "15m", "timeout": 20, "tf": "15m"},
    "1h":  {"label": "1h",  "timeout": 12, "tf": "1h"},
    "4h":  {"label": "4h",  "timeout":  8, "tf": "4h"},
    "6h":  {"label": "6h",  "timeout":  8, "tf": "6h"},
}

CANDLES_PER_PAIR = 500
POSITION_SIZE    = 100.0   # $100 notional
MARGIN           = 10.0    # $10 margin

BASE_URL = "https://fapi.binance.com/fapi/v1/klines"

# Minimum signals to consider a strategy result meaningful
MIN_SIGNALS = 10

# ── Candle Fetch ─────────────────────────────────────────────────────────────
def fetch_candles(symbol: str, interval: str, limit: int = 500) -> dict | None:
    """Return dict with numpy arrays: opens, highs, lows, closes, volumes"""
    url = BASE_URL
    params = {"symbol": symbol, "interval": interval, "limit": limit}
    for attempt in range(3):
        try:
            resp = requests.get(url, params=params, timeout=10)
            if resp.status_code == 400:
                return None   # pair not on futures
            resp.raise_for_status()
            data = resp.json()
            if len(data) < 50:
                return None
            opens   = np.array([float(c[1]) for c in data])
            highs   = np.array([float(c[2]) for c in data])
            lows    = np.array([float(c[3]) for c in data])
            closes  = np.array([float(c[4]) for c in data])
            volumes = np.array([float(c[5]) for c in data])
            return {"opens": opens, "highs": highs, "lows": lows,
                    "closes": closes, "volumes": volumes}
        except Exception as e:
            if attempt == 2:
                print(f"  [WARN] fetch failed {symbol} {interval}: {e}")
                return None
            time.sleep(1)

# ── Walk-Forward Simulator ───────────────────────────────────────────────────
def simulate_trade(highs, lows, closes, entry_idx: int, direction: str,
                   entry: float, sl: float, tp: float,
                   timeout_bars: int) -> tuple:
    """
    Walk forward from entry_idx+1.
    Returns (outcome, bars_held, r_multiple)
    outcome: 'WIN', 'LOSS', 'TIMEOUT'
    """
    if direction == "LONG":
        risk = entry - sl
    else:
        risk = sl - entry
    if risk <= 0:
        return ("LOSS", 0, -1.0)

    for i in range(1, timeout_bars + 1):
        idx = entry_idx + i
        if idx >= len(closes):
            break
        h = highs[idx]
        l = lows[idx]
        if direction == "LONG":
            if l <= sl:
                r = -1.0
                return ("LOSS", i, r)
            if h >= tp:
                r = (tp - entry) / risk
                return ("WIN", i, r)
        else:  # SHORT
            if h >= sl:
                r = -1.0
                return ("LOSS", i, r)
            if l <= tp:
                r = (entry - tp) / risk
                return ("WIN", i, r)
    return ("TIMEOUT", timeout_bars, 0.0)

# ── Indicator Helpers ────────────────────────────────────────────────────────
def swing_lows(lows, lookback=20, margin=2):
    """Indices of swing lows (bar lower than 2 bars each side) in [margin..lookback-1]"""
    result = []
    for i in range(margin, lookback):
        if all(lows[i] < lows[i-j] for j in range(1, margin+1)) and \
           all(lows[i] < lows[i+j] for j in range(1, margin+1)):
            result.append(i)
    return result

def swing_highs(highs, lookback=20, margin=2):
    result = []
    for i in range(margin, lookback):
        if all(highs[i] > highs[i-j] for j in range(1, margin+1)) and \
           all(highs[i] > highs[i+j] for j in range(1, margin+1)):
            result.append(i)
    return result

def vwap_rolling(highs, lows, closes, volumes, n=24):
    """Rolling n-bar VWAP array"""
    typical = (highs + lows + closes) / 3.0
    vwap = np.full(len(closes), np.nan)
    for i in range(n - 1, len(closes)):
        tp_window = typical[i - n + 1: i + 1]
        vol_window = volumes[i - n + 1: i + 1]
        total_vol = vol_window.sum()
        if total_vol > 0:
            vwap[i] = (tp_window * vol_window).sum() / total_vol
    return vwap

# ── Strategy Runner ──────────────────────────────────────────────────────────
def run_strategy(strategy_fn, candles_by_tf: dict, timeout_bars: int, tf_name: str):
    """Run a strategy function over all pairs for a given timeframe.
    Returns list of trade dicts."""
    trades = []
    for symbol, cdata in candles_by_tf.items():
        new_trades = strategy_fn(symbol, tf_name, cdata, timeout_bars)
        trades.extend(new_trades)
    return trades

# ── 8 Strategy Implementations ───────────────────────────────────────────────

def s1_support_bounce(symbol, tf, c, timeout):
    """SUPPORT_BOUNCE"""
    opens, highs, lows, closes, volumes = c["opens"], c["highs"], c["lows"], c["closes"], c["volumes"]
    n = len(closes)
    trades = []
    if n < 60:
        return trades

    atr = talib.ATR(highs, lows, closes, timeperiod=14)
    rsi = talib.RSI(closes, timeperiod=14)
    vol_avg = talib.SMA(volumes, timeperiod=20)

    for i in range(30, n - 1):
        if np.isnan(atr[i]) or np.isnan(rsi[i]) or np.isnan(vol_avg[i]):
            continue

        # Find swing low support in last 20 bars (bars i-21 to i-2, need 2 future bars confirmed)
        window_end = i - 2  # confirmed swing low needs 2 bars after it
        window_start = max(0, window_end - 20)
        support = None
        for j in range(window_end, window_start, -1):
            if j < 2 or j + 2 >= n:
                continue
            if (lows[j] < lows[j-1] and lows[j] < lows[j-2] and
                    lows[j] < lows[j+1] and lows[j] < lows[j+2]):
                support = lows[j]
                break

        if support is None:
            continue

        price = closes[i]
        atr_val = atr[i]

        # Price touches support (within 0.5% ATR)
        if abs(price - support) > 0.5 * atr_val:
            continue

        # RSI 35-55
        if not (35 <= rsi[i] <= 55):
            continue

        # Volume confirmation
        if volumes[i] < 1.5 * vol_avg[i]:
            continue

        # Find nearest swing high above price
        tp = None
        for j in range(i - 2, max(0, i - 60), -1):
            if j < 2 or j + 2 >= n:
                continue
            if (highs[j] > highs[j-1] and highs[j] > highs[j-2] and
                    highs[j] > highs[j+1] and highs[j] > highs[j+2]):
                if highs[j] > price:
                    tp = highs[j]
                    break

        if tp is None:
            continue

        entry = price
        sl = support - 1.5 * atr_val
        risk = entry - sl
        if risk <= 0:
            continue
        rr = (tp - entry) / risk
        if rr < 1.5:
            continue

        outcome, bars, r_mult = simulate_trade(highs, lows, closes, i, "LONG", entry, sl, tp, timeout)
        trades.append({
            "symbol": symbol, "tf": tf, "direction": "LONG",
            "outcome": outcome, "bars": bars, "r": r_mult,
        })

    return trades


def s2_resistance_reject(symbol, tf, c, timeout):
    """RESISTANCE_REJECT"""
    opens, highs, lows, closes, volumes = c["opens"], c["highs"], c["lows"], c["closes"], c["volumes"]
    n = len(closes)
    trades = []
    if n < 60:
        return trades

    atr = talib.ATR(highs, lows, closes, timeperiod=14)
    rsi = talib.RSI(closes, timeperiod=14)

    for i in range(30, n - 1):
        if np.isnan(atr[i]) or np.isnan(rsi[i]):
            continue

        # Find swing high resistance in last 20 bars
        window_end = i - 2
        window_start = max(0, window_end - 20)
        resistance = None
        for j in range(window_end, window_start, -1):
            if j < 2 or j + 2 >= n:
                continue
            if (highs[j] > highs[j-1] and highs[j] > highs[j-2] and
                    highs[j] > highs[j+1] and highs[j] > highs[j+2]):
                resistance = highs[j]
                break

        if resistance is None:
            continue

        price = closes[i]
        atr_val = atr[i]

        # Price touches resistance (within 0.5% ATR)
        if abs(price - resistance) > 0.5 * atr_val:
            continue

        # RSI 55-75
        if not (55 <= rsi[i] <= 75):
            continue

        # Bearish candle
        if closes[i] >= opens[i]:
            continue

        # Find nearest swing low below price as TP
        tp = None
        for j in range(i - 2, max(0, i - 60), -1):
            if j < 2 or j + 2 >= n:
                continue
            if (lows[j] < lows[j-1] and lows[j] < lows[j-2] and
                    lows[j] < lows[j+1] and lows[j] < lows[j+2]):
                if lows[j] < price:
                    tp = lows[j]
                    break

        if tp is None:
            continue

        entry = price
        sl = resistance + 1.5 * atr_val
        risk = sl - entry
        if risk <= 0:
            continue
        rr = (entry - tp) / risk
        if rr < 1.5:
            continue

        outcome, bars, r_mult = simulate_trade(highs, lows, closes, i, "SHORT", entry, sl, tp, timeout)
        trades.append({
            "symbol": symbol, "tf": tf, "direction": "SHORT",
            "outcome": outcome, "bars": bars, "r": r_mult,
        })

    return trades


def s3_rsi_divergence(symbol, tf, c, timeout):
    """RSI_DIVERGENCE"""
    opens, highs, lows, closes, volumes = c["opens"], c["highs"], c["lows"], c["closes"], c["volumes"]
    n = len(closes)
    trades = []
    if n < 60:
        return trades

    atr  = talib.ATR(highs, lows, closes, timeperiod=14)
    rsi  = talib.RSI(closes, timeperiod=14)

    for i in range(30, n - 1):
        if np.isnan(atr[i]) or np.isnan(rsi[i]):
            continue

        atr_val = atr[i]
        lookback = 10

        # ── Bullish divergence ──────────────────────
        # Find most recent swing low within last 10 bars (confirmed: need 2 after)
        window = range(i - 2, max(i - lookback, 2), -1)
        cur_sl_idx = None
        for j in window:
            if j + 2 >= n:
                continue
            if (lows[j] < lows[j-1] and lows[j] < lows[j-2] and
                    lows[j] < lows[j+1] and lows[j] < lows[j+2]):
                cur_sl_idx = j
                break

        if cur_sl_idx is not None:
            # Find prior swing low before cur_sl_idx
            prior_sl_idx = None
            for j in range(cur_sl_idx - 2, max(cur_sl_idx - lookback, 2), -1):
                if j + 2 >= n:
                    continue
                if (lows[j] < lows[j-1] and lows[j] < lows[j-2] and
                        lows[j] < lows[j+1] and lows[j] < lows[j+2]):
                    prior_sl_idx = j
                    break

            if prior_sl_idx is not None and not np.isnan(rsi[cur_sl_idx]) and not np.isnan(rsi[prior_sl_idx]):
                # Bullish: price lower low, RSI higher low
                if (lows[cur_sl_idx] < lows[prior_sl_idx] and
                        rsi[cur_sl_idx] > rsi[prior_sl_idx]):
                    entry = closes[i]
                    sl = entry - 1.5 * atr_val
                    tp = entry + 2.5 * (entry - sl)
                    if entry - sl > 0:
                        outcome, bars, r_mult = simulate_trade(highs, lows, closes, i, "LONG", entry, sl, tp, timeout)
                        trades.append({
                            "symbol": symbol, "tf": tf, "direction": "LONG",
                            "outcome": outcome, "bars": bars, "r": r_mult,
                        })
                        continue  # don't double-fire bearish on same bar

        # ── Bearish divergence ──────────────────────
        window_h = range(i - 2, max(i - lookback, 2), -1)
        cur_sh_idx = None
        for j in window_h:
            if j + 2 >= n:
                continue
            if (highs[j] > highs[j-1] and highs[j] > highs[j-2] and
                    highs[j] > highs[j+1] and highs[j] > highs[j+2]):
                cur_sh_idx = j
                break

        if cur_sh_idx is not None:
            prior_sh_idx = None
            for j in range(cur_sh_idx - 2, max(cur_sh_idx - lookback, 2), -1):
                if j + 2 >= n:
                    continue
                if (highs[j] > highs[j-1] and highs[j] > highs[j-2] and
                        highs[j] > highs[j+1] and highs[j] > highs[j+2]):
                    prior_sh_idx = j
                    break

            if prior_sh_idx is not None and not np.isnan(rsi[cur_sh_idx]) and not np.isnan(rsi[prior_sh_idx]):
                # Bearish: price higher high, RSI lower high
                if (highs[cur_sh_idx] > highs[prior_sh_idx] and
                        rsi[cur_sh_idx] < rsi[prior_sh_idx]):
                    entry = closes[i]
                    sl = entry + 1.5 * atr_val
                    tp = entry - 2.5 * (sl - entry)
                    if sl - entry > 0:
                        outcome, bars, r_mult = simulate_trade(highs, lows, closes, i, "SHORT", entry, sl, tp, timeout)
                        trades.append({
                            "symbol": symbol, "tf": tf, "direction": "SHORT",
                            "outcome": outcome, "bars": bars, "r": r_mult,
                        })

    return trades


def s4_macd_crossover(symbol, tf, c, timeout):
    """MACD_CROSSOVER"""
    opens, highs, lows, closes, volumes = c["opens"], c["highs"], c["lows"], c["closes"], c["volumes"]
    n = len(closes)
    trades = []
    if n < 80:
        return trades

    atr  = talib.ATR(highs, lows, closes, timeperiod=14)
    ema50 = talib.EMA(closes, timeperiod=50)
    macd, signal, hist = talib.MACD(closes, fastperiod=12, slowperiod=26, signalperiod=9)

    for i in range(35, n - 1):
        if any(np.isnan(x) for x in [atr[i], ema50[i], macd[i], signal[i], hist[i],
                                      macd[i-1], signal[i-1], hist[i-1]]):
            continue

        atr_val = atr[i]
        price   = closes[i]

        # LONG: histogram goes negative→positive + price above EMA50
        if hist[i-1] < 0 and hist[i] > 0 and price > ema50[i]:
            entry = price
            sl    = entry - 1.5 * atr_val
            tp    = entry + 2.0 * (entry - sl)
            if entry - sl > 0:
                outcome, bars, r_mult = simulate_trade(highs, lows, closes, i, "LONG", entry, sl, tp, timeout)
                trades.append({
                    "symbol": symbol, "tf": tf, "direction": "LONG",
                    "outcome": outcome, "bars": bars, "r": r_mult,
                })

        # SHORT: histogram goes positive→negative + price below EMA50
        elif hist[i-1] > 0 and hist[i] < 0 and price < ema50[i]:
            entry = price
            sl    = entry + 1.5 * atr_val
            tp    = entry - 2.0 * (sl - entry)
            if sl - entry > 0:
                outcome, bars, r_mult = simulate_trade(highs, lows, closes, i, "SHORT", entry, sl, tp, timeout)
                trades.append({
                    "symbol": symbol, "tf": tf, "direction": "SHORT",
                    "outcome": outcome, "bars": bars, "r": r_mult,
                })

    return trades


def s5_vwap_deviation(symbol, tf, c, timeout):
    """VWAP_DEVIATION"""
    opens, highs, lows, closes, volumes = c["opens"], c["highs"], c["lows"], c["closes"], c["volumes"]
    n = len(closes)
    trades = []
    if n < 50:
        return trades

    atr  = talib.ATR(highs, lows, closes, timeperiod=14)
    rsi  = talib.RSI(closes, timeperiod=14)
    vwap = vwap_rolling(highs, lows, closes, volumes, n=24)

    for i in range(30, n - 1):
        if np.isnan(atr[i]) or np.isnan(rsi[i]) or np.isnan(vwap[i]):
            continue

        price     = closes[i]
        atr_val   = atr[i]
        vwap_val  = vwap[i]
        dev_pct   = (price - vwap_val) / vwap_val * 100.0

        # LONG: price > 2.5% below VWAP + RSI < 40
        if dev_pct < -2.5 and rsi[i] < 40:
            entry = price
            sl    = entry - 1.0 * atr_val
            tp    = vwap_val
            risk  = entry - sl
            if risk <= 0 or tp <= entry:
                continue
            outcome, bars, r_mult = simulate_trade(highs, lows, closes, i, "LONG", entry, sl, tp, timeout)
            trades.append({
                "symbol": symbol, "tf": tf, "direction": "LONG",
                "outcome": outcome, "bars": bars, "r": r_mult,
            })

        # SHORT: price > 2.5% above VWAP + RSI > 60
        elif dev_pct > 2.5 and rsi[i] > 60:
            entry = price
            sl    = entry + 1.0 * atr_val
            tp    = vwap_val
            risk  = sl - entry
            if risk <= 0 or tp >= entry:
                continue
            outcome, bars, r_mult = simulate_trade(highs, lows, closes, i, "SHORT", entry, sl, tp, timeout)
            trades.append({
                "symbol": symbol, "tf": tf, "direction": "SHORT",
                "outcome": outcome, "bars": bars, "r": r_mult,
            })

    return trades


def s6_higher_high_breakout(symbol, tf, c, timeout):
    """HIGHER_HIGH_BREAKOUT"""
    opens, highs, lows, closes, volumes = c["opens"], c["highs"], c["lows"], c["closes"], c["volumes"]
    n = len(closes)
    trades = []
    if n < 50:
        return trades

    vol_avg = talib.SMA(volumes, timeperiod=20)

    for i in range(22, n - 1):
        if np.isnan(vol_avg[i]):
            continue

        # Highest close of last 20 bars (excluding current)
        prev_high = np.max(closes[i-20:i])

        # Price closes above highest close of last 20 bars
        if closes[i] <= prev_high:
            continue

        # Volume > 2x average
        if volumes[i] < 2.0 * vol_avg[i]:
            continue

        entry  = closes[i]
        sl     = lows[i]
        risk   = entry - sl
        if risk <= 0:
            continue
        tp = entry + 2.0 * risk

        outcome, bars, r_mult = simulate_trade(highs, lows, closes, i, "LONG", entry, sl, tp, timeout)
        trades.append({
            "symbol": symbol, "tf": tf, "direction": "LONG",
            "outcome": outcome, "bars": bars, "r": r_mult,
        })

    return trades


def s7_lower_low_breakdown(symbol, tf, c, timeout):
    """LOWER_LOW_BREAKDOWN"""
    opens, highs, lows, closes, volumes = c["opens"], c["highs"], c["lows"], c["closes"], c["volumes"]
    n = len(closes)
    trades = []
    if n < 50:
        return trades

    vol_avg = talib.SMA(volumes, timeperiod=20)

    for i in range(22, n - 1):
        if np.isnan(vol_avg[i]):
            continue

        # Lowest close of last 20 bars (excluding current)
        prev_low = np.min(closes[i-20:i])

        # Price closes below lowest close of last 20 bars
        if closes[i] >= prev_low:
            continue

        # Volume > 2x average
        if volumes[i] < 2.0 * vol_avg[i]:
            continue

        entry  = closes[i]
        sl     = highs[i]
        risk   = sl - entry
        if risk <= 0:
            continue
        tp = entry - 2.0 * risk

        outcome, bars, r_mult = simulate_trade(highs, lows, closes, i, "SHORT", entry, sl, tp, timeout)
        trades.append({
            "symbol": symbol, "tf": tf, "direction": "SHORT",
            "outcome": outcome, "bars": bars, "r": r_mult,
        })

    return trades


def s8_engulfing_reversal(symbol, tf, c, timeout):
    """ENGULFING_REVERSAL"""
    opens, highs, lows, closes, volumes = c["opens"], c["highs"], c["lows"], c["closes"], c["volumes"]
    n = len(closes)
    trades = []
    if n < 50:
        return trades

    atr     = talib.ATR(highs, lows, closes, timeperiod=14)
    rsi     = talib.RSI(closes, timeperiod=14)
    vol_avg = talib.SMA(volumes, timeperiod=20)

    for i in range(20, n - 1):
        if np.isnan(atr[i]) or np.isnan(rsi[i]) or np.isnan(vol_avg[i]):
            continue

        # Bullish engulfing
        # prev candle is red (close < open), current is green (close > open)
        # current open <= prev close AND current close >= prev open
        # RSI 30-50, volume > 1.5x avg
        prev_red     = closes[i-1] < opens[i-1]
        curr_green   = closes[i] > opens[i]
        engulf_bull  = opens[i] <= closes[i-1] and closes[i] >= opens[i-1]

        if prev_red and curr_green and engulf_bull and 30 <= rsi[i] <= 50 and volumes[i] > 1.5 * vol_avg[i]:
            entry = closes[i]
            sl    = lows[i]
            risk  = entry - sl
            if risk > 0:
                tp = entry + 2.0 * risk
                outcome, bars, r_mult = simulate_trade(highs, lows, closes, i, "LONG", entry, sl, tp, timeout)
                trades.append({
                    "symbol": symbol, "tf": tf, "direction": "LONG",
                    "outcome": outcome, "bars": bars, "r": r_mult,
                })
            continue

        # Bearish engulfing
        # prev candle is green, current is red
        # current open >= prev close AND current close <= prev open
        # RSI 50-70
        prev_green   = closes[i-1] > opens[i-1]
        curr_red     = closes[i] < opens[i]
        engulf_bear  = opens[i] >= closes[i-1] and closes[i] <= opens[i-1]

        if prev_green and curr_red and engulf_bear and 50 <= rsi[i] <= 70:
            entry = closes[i]
            sl    = highs[i]
            risk  = sl - entry
            if risk > 0:
                tp = entry - 2.0 * risk
                outcome, bars, r_mult = simulate_trade(highs, lows, closes, i, "SHORT", entry, sl, tp, timeout)
                trades.append({
                    "symbol": symbol, "tf": tf, "direction": "SHORT",
                    "outcome": outcome, "bars": bars, "r": r_mult,
                })

    return trades


# ── Strategy Registry ────────────────────────────────────────────────────────
STRATEGIES = [
    {"id": "S1", "name": "SUPPORT_BOUNCE",         "fn": s1_support_bounce,       "tfs": ["1h", "4h"]},
    {"id": "S2", "name": "RESISTANCE_REJECT",      "fn": s2_resistance_reject,    "tfs": ["1h", "4h"]},
    {"id": "S3", "name": "RSI_DIVERGENCE",          "fn": s3_rsi_divergence,       "tfs": ["4h", "6h"]},
    {"id": "S4", "name": "MACD_CROSSOVER",          "fn": s4_macd_crossover,       "tfs": ["1h", "4h"]},
    {"id": "S5", "name": "VWAP_DEVIATION",          "fn": s5_vwap_deviation,       "tfs": ["15m", "1h"]},
    {"id": "S6", "name": "HIGHER_HIGH_BREAKOUT",    "fn": s6_higher_high_breakout, "tfs": ["1h", "4h"]},
    {"id": "S7", "name": "LOWER_LOW_BREAKDOWN",     "fn": s7_lower_low_breakdown,  "tfs": ["1h", "4h"]},
    {"id": "S8", "name": "ENGULFING_REVERSAL",      "fn": s8_engulfing_reversal,   "tfs": ["1h", "4h"]},
]

# ── Stats Calculator ─────────────────────────────────────────────────────────
def calc_stats(trades: list) -> dict:
    if not trades:
        return {"signals": 0, "wr": 0.0, "avg_win_r": 0.0, "avg_loss_r": 0.0,
                "ev": 0.0, "timeout_pct": 0.0}

    wins     = [t for t in trades if t["outcome"] == "WIN"]
    losses   = [t for t in trades if t["outcome"] == "LOSS"]
    timeouts = [t for t in trades if t["outcome"] == "TIMEOUT"]
    n        = len(trades)

    wr         = len(wins) / n * 100
    avg_win_r  = float(np.mean([t["r"] for t in wins]))   if wins   else 0.0
    avg_loss_r = float(np.mean([t["r"] for t in losses])) if losses else 0.0
    timeout_pct = len(timeouts) / n * 100

    # EV = WR% × avg_win_R + (1 - WR%) × avg_loss_R  (avg_loss_R is negative)
    ev = (wr / 100) * avg_win_r + (1 - wr / 100) * avg_loss_r

    return {
        "signals": n,
        "wr": round(wr, 2),
        "avg_win_r": round(avg_win_r, 3),
        "avg_loss_r": round(avg_loss_r, 3),
        "ev": round(ev, 4),
        "timeout_pct": round(timeout_pct, 2),
    }

def passes(stats: dict) -> bool:
    return stats["signals"] >= MIN_SIGNALS and stats["wr"] >= 60.0 and stats["ev"] > 0.10

# ── Main ─────────────────────────────────────────────────────────────────────
def main():
    print("=" * 70)
    print("  CRYPTO SIGNAL PRO — 8 STRATEGY BACKTEST v2")
    print("=" * 70)

    # ── Step 1: Fetch all candles ────────────────────────────────────────────
    unique_tfs = list(set(tf for s in STRATEGIES for tf in s["tfs"]))
    print(f"\nFetching candles for {len(PAIRS)} pairs × {len(unique_tfs)} timeframes …\n")

    candles = {}   # candles[tf][symbol] = cdata
    for tf in sorted(unique_tfs):
        candles[tf] = {}
        ok = 0
        for sym in PAIRS:
            cdata = fetch_candles(sym, tf, CANDLES_PER_PAIR)
            if cdata is not None:
                candles[tf][sym] = cdata
                ok += 1
            time.sleep(0.05)   # be polite
        print(f"  {tf}: {ok}/{len(PAIRS)} pairs fetched")

    # ── Step 2: Run strategies ───────────────────────────────────────────────
    print("\nRunning strategies …\n")

    # all_results[strat_name][tf] = list of trades
    all_results = {}

    for strat in STRATEGIES:
        name = strat["name"]
        all_results[name] = {}
        for tf in strat["tfs"]:
            timeout = TIMEFRAMES[tf]["timeout"]
            cdata_by_sym = candles.get(tf, {})
            trades = []
            for sym, cd in cdata_by_sym.items():
                new_trades = strat["fn"](sym, tf, cd, timeout)
                trades.extend(new_trades)
            all_results[name][tf] = trades
            stats = calc_stats(trades)
            verdict = "PASS" if passes(stats) else "FAIL"
            print(f"  {name:30s} {tf:4s}  signals={stats['signals']:4d}  "
                  f"WR={stats['wr']:5.1f}%  EV={stats['ev']:+.4f}  {verdict}")

    # ── Step 3: Build report ─────────────────────────────────────────────────
    lines = []
    lines.append("# New Strategies Backtest v2 — Full Report\n")
    lines.append(f"**Pairs tested:** {len(PAIRS)}  ")
    lines.append(f"**Candles per pair per TF:** {CANDLES_PER_PAIR}  ")
    lines.append(f"**Simulation:** $10 margin × 10x leverage = $100 position  \n")
    lines.append(f"**Pass threshold:** WR ≥ 60% AND EV > +0.10R AND signals ≥ {MIN_SIGNALS}\n")

    # ── Summary table ────────────────────────────────────────────────────────
    lines.append("## Summary Table\n")
    lines.append("| Strategy | TF | Signals | WR% | Avg Win R | Avg Loss R | EV | Timeout% | Result |")
    lines.append("|---|---|---|---|---|---|---|---|---|")

    passing_entries = []

    for strat in STRATEGIES:
        name = strat["name"]
        for tf in strat["tfs"]:
            trades = all_results[name][tf]
            stats = calc_stats(trades)
            p = passes(stats)
            verdict = "✅ PASS" if p else "❌ FAIL"
            lines.append(
                f"| {name} | {tf} | {stats['signals']} | {stats['wr']:.1f}% | "
                f"{stats['avg_win_r']:.3f} | {stats['avg_loss_r']:.3f} | "
                f"{stats['ev']:+.4f} | {stats['timeout_pct']:.1f}% | {verdict} |"
            )
            if p:
                direction = "LONG/SHORT"
                if name in ("SUPPORT_BOUNCE", "HIGHER_HIGH_BREAKOUT"):
                    direction = "LONG"
                elif name in ("RESISTANCE_REJECT", "LOWER_LOW_BREAKDOWN"):
                    direction = "SHORT"
                passing_entries.append({
                    "name": name, "tf": tf, "direction": direction,
                    "stats": stats
                })

    lines.append("")

    # ── Per-strategy breakdown ───────────────────────────────────────────────
    lines.append("## Per-Strategy Breakdown\n")
    for strat in STRATEGIES:
        name = strat["name"]
        lines.append(f"### {strat['id']}: {name}\n")
        all_trades_for_strat = []

        for tf in strat["tfs"]:
            trades = all_results[name][tf]
            all_trades_for_strat.extend(trades)
            stats = calc_stats(trades)
            p = passes(stats)
            verdict = "✅ PASS" if p else "❌ FAIL"
            lines.append(f"**{tf}** — {verdict}")
            lines.append(f"- Signals: {stats['signals']}")
            lines.append(f"- Win Rate: {stats['wr']:.1f}%")
            lines.append(f"- Avg Win R: {stats['avg_win_r']:.3f}")
            lines.append(f"- Avg Loss R: {stats['avg_loss_r']:.3f}")
            lines.append(f"- EV/trade: {stats['ev']:+.4f} R")
            lines.append(f"- Timeout%: {stats['timeout_pct']:.1f}%")
            lines.append("")

        # Failure analysis
        agg = calc_stats(all_trades_for_strat)
        any_pass = any(passes(calc_stats(all_results[name][tf])) for tf in strat["tfs"])
        if not any_pass:
            reasons = []
            if agg["signals"] < MIN_SIGNALS:
                reasons.append(f"very low signal count ({agg['signals']}) — conditions may be too restrictive")
            if agg["wr"] < 60.0:
                reasons.append(f"win rate {agg['wr']:.1f}% below 60% threshold")
            if agg["ev"] <= 0.10:
                reasons.append(f"EV {agg['ev']:+.4f} R below +0.10 R threshold")

            if reasons:
                lines.append(f"**Failure reasons:** {'; '.join(reasons)}.")
                # Suggest improvement
                suggestions = []
                if agg["signals"] < MIN_SIGNALS:
                    suggestions.append("loosen entry filters (e.g. widen RSI range or ATR touch tolerance)")
                if agg["wr"] < 60.0:
                    suggestions.append("add trend filter (e.g. require EMA alignment) to reduce counter-trend entries")
                if agg["ev"] <= 0.10:
                    suggestions.append("increase TP multiplier or tighten SL to improve RR")
                lines.append(f"**Suggested improvements:** {'; '.join(suggestions)}.")
                lines.append("")

    # ── Deployment list ──────────────────────────────────────────────────────
    lines.append("## Deployment Decision\n")
    if passing_entries:
        lines.append("The following strategy+timeframe combinations passed all thresholds and **will be deployed**:\n")
        for e in passing_entries:
            s = e["stats"]
            lines.append(f"- **{e['name']}** ({e['tf']}) — WR {s['wr']:.1f}%, EV {s['ev']:+.4f} R, {s['signals']} signals")
    else:
        lines.append("**No strategy+timeframe combination passed all thresholds in this run.**\n")
        lines.append("All 8 strategies require parameter tuning before production deployment.")

    report_text = "\n".join(lines)

    # ── Write report ─────────────────────────────────────────────────────────
    report_path = "/media/adveeha/ad2/extention/.agents/tasks/new-strategies-backtest-v2.md"
    with open(report_path, "w") as f:
        f.write(report_text)
    print(f"\nReport written to {report_path}")

    # ── Print summary table to stdout ────────────────────────────────────────
    print("\n" + "=" * 70)
    print("SUMMARY TABLE")
    print("=" * 70)
    hdr = f"{'Strategy':<30} {'TF':>4}  {'Sig':>5}  {'WR%':>6}  {'AvgWin':>7}  {'AvgLoss':>8}  {'EV':>8}  {'TO%':>5}  Result"
    print(hdr)
    print("-" * len(hdr))
    for strat in STRATEGIES:
        name = strat["name"]
        for tf in strat["tfs"]:
            stats = calc_stats(all_results[name][tf])
            verdict = "PASS" if passes(stats) else "FAIL"
            print(f"{name:<30} {tf:>4}  {stats['signals']:>5}  {stats['wr']:>5.1f}%  "
                  f"{stats['avg_win_r']:>7.3f}  {stats['avg_loss_r']:>8.3f}  "
                  f"{stats['ev']:>+8.4f}  {stats['timeout_pct']:>4.1f}%  {verdict}")

    # ── JSON passing list ─────────────────────────────────────────────────────
    print("\n" + "=" * 70)
    print("PASSING STRATEGIES (JSON)")
    print("=" * 70)
    json_list = []
    for e in passing_entries:
        s = e["stats"]
        json_list.append({
            "name": e["name"],
            "timeframes": [e["tf"]],
            "direction": e["direction"],
            "wr": s["wr"],
            "ev": s["ev"],
        })
    print(json.dumps(json_list, indent=2))

    if not json_list:
        print("[]  — no strategies passed this run")

    print("\nBacktest complete.")
    return json_list, report_path


if __name__ == "__main__":
    main()
