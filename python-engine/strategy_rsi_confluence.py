"""
strategy_rsi_confluence.py — RSI Reversal + Pattern + FVG Strategy
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

HOW A PROFESSIONAL TRADER THINKS:
──────────────────────────────────
  Step 1 → SCAN: Find coins with RSI in extreme zones (oversold < 35, overbought > 65)
           across multiple timeframes. This is our "hunting ground" — we only
           look for trades here, nowhere else.

  Step 2 → CONFIRM: Wait for a REVERSAL PATTERN to print ON OR NEAR the extreme.
           A single candle pattern or multi-candle formation tells us sellers/buyers
           are exhausted and price is starting to reverse.

  Step 3 → REFINE: Check if there's a Fair Value Gap (FVG / imbalance) nearby.
           Institutional traders ALWAYS come back to fill imbalances.
           If the reversal pattern is AT an unfilled FVG → highest probability.

  Step 4 → STRUCTURE: Is price near a key level (S/R, EMA, swing)? Entries at
           structure confluences have much higher success rates.

  Step 5 → RISK: Structure-based SL (below pattern low for longs),
           TP at next S/R level or 2.5× R:R minimum.

REVERSAL PATTERNS DETECTED:
────────────────────────────
  Single-candle:
    • Hammer / Hanging Man          (bullish/bearish depending on context)
    • Inverted Hammer / Shooting Star
    • Bullish / Bearish Marubozu
    • Bullish / Bearish Engulfing
    • Doji (indecision at extreme)
    • Pin Bar (long wick rejection)

  Multi-candle:
    • Bullish / Bearish Harami
    • Morning Star / Evening Star
    • Three White Soldiers / Three Black Crows
    • Double Bottom / Double Top  (price structure, not TA-Lib)
    • Tweezer Bottom / Tweezer Top

  Institutional:
    • Fair Value Gap (FVG) — price imbalance / inefficiency
    • Demand / Supply zones (high-volume candle origin)

SIGNAL TIERS:
─────────────
  GOLDEN  → RSI extreme (< 28 / > 72) + strong pattern + FVG nearby + S/R
  SILVER  → RSI extreme (< 32 / > 68) + pattern + 1 extra confluence
  NORMAL  → RSI oversold/overbought (< 35 / > 65) + pattern only
"""

import numpy as np
import talib
import uuid
import time
from typing import List, Dict, Optional, Tuple

# ── Parameters ─────────────────────────────────────────────────────────────────

MIN_RR           = 2.3   # raised: filter out marginal R:R setups
MAX_RR           = 4.0   # NEW: cap R:R — R:R > 4 means TP is unreachable in practice
MIN_SL_PCT       = 0.003 # NEW: SL must be ≥ 0.3% from entry — avoid noise wicks
MAX_SL_PCT       = 0.030 # NEW: SL can't be > 3% from entry — avoid oversized positions

# ── Trailing Stop Parameters ───────────────────────────────────────────────────
# These are embedded in every signal so the extension UI can display them
# and the background trader can implement trailing logic on the JS side.
#
#   TRAIL_ACTIVATE_R  — trailing kicks in after price moves this many × SL-dist in our favour
#   TRAIL_DISTANCE_R  — trail SL this many × SL-dist below the running peak
#
# Example: entry=100, SL=98 (dist=2), TRAIL_ACTIVATE_R=0.8 → activates at 101.6
#          TRAIL_DISTANCE_R=0.5 → trail gap = 1.0.  If price peaks at 104:
#          trailing SL = 104 - 1.0 = 103.0  →  +2.5R locked, not -1R
TRAIL_ACTIVATE_R  = 0.8    # activate after +0.8R — wait for real momentum before trailing
TRAIL_DISTANCE_R  = 0.5    # trail 0.5R below peak — wider gap lets winners run

# RSI thresholds
RSI_EXTREME_OS   = 25   # Deeply oversold  → GOLDEN zone (tightened from 28)
RSI_STRONG_OS    = 30   # Strongly oversold → SILVER zone (tightened from 32)
RSI_OS           = 33   # Oversold          → NORMAL zone (tightened from 35)

RSI_EXTREME_OB   = 75   # Deeply overbought → GOLDEN zone (tightened from 72)
RSI_STRONG_OB    = 70   # Strongly overbought → SILVER zone (tightened from 68)
RSI_OB           = 67   # Overbought          → NORMAL zone (tightened from 65)

# How many candles back to look for RSI extreme (signal window)
# CRITICAL FIX: was 5 — caused signals to fire at RSI 42-43 (not oversold).
# 3 means the extreme must be within the last 3 bars — much tighter, fewer false triggers.
RSI_LOOKBACK     = 3    # RSI must have touched extreme in last 3 bars (was 5)

# FVG detection
FVG_LOOKBACK     = 30   # look back N candles for unfilled FVGs
FVG_MIN_SIZE_ATR = 0.3  # FVG must be at least 0.3× ATR to be significant

# Double top/bottom
DB_LOOKBACK      = 40   # candles to look for second touch
DB_TOLERANCE     = 0.015 # 1.5% price tolerance for matching tops/bottoms

# S/R detection
SR_LOOKBACK      = 80

# Risk management
# CRITICAL FIX: was 8 — SL placed inside candle noise causing washed-out stops.
# 14 bars = more representative swing, SL placed beyond real structure.
SWING_LOOKBACK   = 14   # bars for SL swing (was 8 — too tight)
ATR_MIN_PCT      = 0.002

# Pairs with historically poor performance — require stricter RSI for these
STRICT_RSI_PAIRS = {
    'DOGEUSDT', 'LINKUSDT', 'FLOKIUSDT', 'SHIBUSDT',
}

EXCLUDED = {
    'RLUSDUSDT','USD1USDT','TUSDUSDT','USDPUSDT','SUSDUSDT','DAIUSDT',
    'FDUSDUSDT','BUSDUSDT','EURUSDT','GBPUSDT','PAXGUSDT','XAUTUSDT',
    'UUSDT','AUDUSDT','BRLLUSDT','USDCUSDT','PYUSDUSDT','XUSDUSDT',
}

# ── Helpers ────────────────────────────────────────────────────────────────────

def _sampled_rsi(closes: np.ndarray, step: int, period: int = 14) -> np.ndarray:
    s = closes[::step].copy()
    if len(s) < period + 2:
        return np.full(len(closes), np.nan)
    rsi_s = talib.RSI(s, timeperiod=period)
    result = np.full(len(closes), np.nan)
    last = np.nan
    for si, orig_i in enumerate(range(0, len(closes), step)):
        if si < len(rsi_s):
            result[orig_i] = rsi_s[si]
    for i in range(len(result)):
        if not np.isnan(result[i]): last = result[i]
        elif not np.isnan(last):    result[i] = last
    return result


def _sampled_ema(closes: np.ndarray, step: int, period: int) -> np.ndarray:
    s = closes[::step].copy()
    if len(s) < period:
        return np.full(len(closes), np.nan)
    ema_s = talib.EMA(s, timeperiod=period)
    result = np.full(len(closes), np.nan)
    last = np.nan
    for si, orig_i in enumerate(range(0, len(closes), step)):
        if si < len(ema_s):
            result[orig_i] = ema_s[si]
    for i in range(len(result)):
        if not np.isnan(result[i]): last = result[i]
        elif not np.isnan(last):    result[i] = last
    return result


def _detect_sr(highs: np.ndarray, lows: np.ndarray,
               closes: np.ndarray = None,
               n: int = SR_LOOKBACK, tol: float = 0.003) -> List[Dict]:
    levels: List[Dict] = []
    w = min(n, len(highs))
    h, l = highs[-w:], lows[-w:]
    for i in range(2, len(h) - 2):
        for price, kind in [(h[i], 'resistance'), (l[i], 'support')]:
            is_piv = (
                h[i] > h[i-1] and h[i] > h[i-2] and h[i] > h[i+1] and h[i] > h[i+2]
            ) if kind == 'resistance' else (
                l[i] < l[i-1] and l[i] < l[i-2] and l[i] < l[i+1] and l[i] < l[i+2]
            )
            if not is_piv: continue
            merged = False
            for lv in levels:
                if abs(lv['price'] - price) / max(price, 1e-10) < tol:
                    lv['strength'] += 1
                    lv['price'] = (lv['price'] + price) / 2
                    merged = True; break
            if not merged:
                levels.append({'price': price, 'type': kind, 'strength': 1})
    return levels


def _next_sr(close: float, levels: List[Dict],
             direction: str, min_pct: float = 0.004) -> Optional[float]:
    if direction == 'above':
        c = [l['price'] for l in levels
             if l['type'] == 'resistance' and l['price'] > close * (1 + min_pct)]
        return min(c) if c else None
    c = [l['price'] for l in levels
         if l['type'] == 'support' and l['price'] < close * (1 - min_pct)]
    return max(c) if c else None


# ── FVG Detection ──────────────────────────────────────────────────────────────

def _find_fvg(
    highs: np.ndarray,
    lows:  np.ndarray,
    atr:   float,
    end_idx: int,
    direction: str   # 'bull' or 'bear'
) -> Optional[Dict]:
    """
    Find the most recent UNFILLED Fair Value Gap near the current price.

    Bullish FVG (demand imbalance):
      Candle[i-2].high < Candle[i].low  → gap between these two candles
      (middle candle [i-1] was a big bull candle, left an imbalance below)

    Bearish FVG (supply imbalance):
      Candle[i-2].low > Candle[i].high  → gap above
      (middle candle was a big bear candle, left an imbalance above)

    "Unfilled" = current price has NOT yet traded back into the gap.
    """
    current_high = highs[end_idx]
    current_low  = lows[end_idx]
    min_size = atr * FVG_MIN_SIZE_ATR

    for i in range(end_idx - 2, max(0, end_idx - FVG_LOOKBACK), -1):
        if i < 2: break
        h_prev = highs[i - 2]  # candle before the impulse
        l_prev = lows[i - 2]
        h_curr = highs[i]      # candle after the impulse
        l_curr = lows[i]

        if direction == 'bull':
            # Gap: previous candle high < current candle low
            if h_prev < l_curr:
                gap_lo = h_prev
                gap_hi = l_curr
                size   = gap_hi - gap_lo
                if size < min_size: continue
                # Check unfilled: price hasn't retraced into gap
                # (minimum low since FVG must be above gap_lo)
                min_low_since = float(np.min(lows[i:end_idx + 1]))
                if min_low_since <= gap_lo: continue  # gap was filled
                # Gap is valid and unfilled
                return {
                    'type': 'bull_fvg',
                    'top':  gap_hi,
                    'bot':  gap_lo,
                    'mid':  (gap_hi + gap_lo) / 2,
                    'size': size,
                    'candle_idx': i,
                }

        else:  # bear FVG
            if l_prev > h_curr:
                gap_hi = l_prev
                gap_lo = h_curr
                size   = gap_hi - gap_lo
                if size < min_size: continue
                max_high_since = float(np.max(highs[i:end_idx + 1]))
                if max_high_since >= gap_hi: continue  # gap was filled
                return {
                    'type': 'bear_fvg',
                    'top':  gap_hi,
                    'bot':  gap_lo,
                    'mid':  (gap_hi + gap_lo) / 2,
                    'size': size,
                    'candle_idx': i,
                }
    return None


# ── Double Top / Bottom Detection ──────────────────────────────────────────────

def _find_double_pattern(
    highs:  np.ndarray,
    lows:   np.ndarray,
    closes: np.ndarray,
    end_idx: int,
    pattern: str   # 'double_top' or 'double_bottom'
) -> Optional[Dict]:
    """
    Detects a double top or double bottom forming near end_idx.

    Double Top:
      Two swing highs within DB_TOLERANCE of each other, with a valley between.
      Second top must be at or slightly below first top (confirmation of rejection).

    Double Bottom:
      Two swing lows within DB_TOLERANCE, with a peak between.
      Second bottom at or slightly above first bottom.
    """
    w = min(DB_LOOKBACK, end_idx)
    if w < 10: return None

    h = highs[end_idx - w: end_idx + 1]
    l = lows[end_idx - w:  end_idx + 1]
    c = closes[end_idx - w: end_idx + 1]
    n = len(h)

    if pattern == 'double_top':
        # Find two local highs
        peaks = []
        for i in range(2, n - 2):
            if h[i] > h[i-1] and h[i] > h[i-2] and h[i] > h[i+1] and h[i] > h[i+2]:
                peaks.append((i, h[i]))
        if len(peaks) < 2: return None
        # Check last two peaks
        p1_idx, p1_price = peaks[-2]
        p2_idx, p2_price = peaks[-1]
        if abs(p1_price - p2_price) / p1_price > DB_TOLERANCE: return None
        # Valley between peaks must be meaningful
        valley = float(np.min(l[p1_idx:p2_idx + 1]))
        depth  = (min(p1_price, p2_price) - valley) / min(p1_price, p2_price)
        if depth < 0.015: return None  # too shallow
        # Second peak should be equal or lower (bearish)
        if p2_price > p1_price * 1.005: return None
        # Must be recent: last peak within last 5 bars
        if (n - 1 - p2_idx) > 4: return None
        return {
            'pattern': 'double_top',
            'peak1': p1_price, 'peak2': p2_price,
            'valley': valley, 'neckline': valley,
            'depth_pct': round(depth * 100, 2),
        }

    else:  # double_bottom
        troughs = []
        for i in range(2, n - 2):
            if l[i] < l[i-1] and l[i] < l[i-2] and l[i] < l[i+1] and l[i] < l[i+2]:
                troughs.append((i, l[i]))
        if len(troughs) < 2: return None
        t1_idx, t1_price = troughs[-2]
        t2_idx, t2_price = troughs[-1]
        if abs(t1_price - t2_price) / t1_price > DB_TOLERANCE: return None
        peak  = float(np.max(h[t1_idx:t2_idx + 1]))
        depth = (peak - max(t1_price, t2_price)) / peak
        if depth < 0.015: return None
        # Second trough at or above first (bullish)
        if t2_price < t1_price * 0.995: return None
        if (n - 1 - t2_idx) > 4: return None
        return {
            'pattern': 'double_bottom',
            'trough1': t1_price, 'trough2': t2_price,
            'peak': peak, 'neckline': peak,
            'depth_pct': round(depth * 100, 2),
        }


# ── Pin Bar Detection ──────────────────────────────────────────────────────────

def _is_pin_bar(open_: float, high: float, low: float, close: float,
                atr: float, is_bull: bool) -> bool:
    """
    Pin bar = long wick (≥ 2× body) in the direction being rejected,
    small body in the opposite direction.
    """
    body  = abs(close - open_)
    total = high - low
    if total < atr * 0.3: return False  # too small

    if is_bull:
        # Bullish pin: long lower wick, close in upper half
        lower_wick = min(open_, close) - low
        upper_wick = high - max(open_, close)
        return (lower_wick >= 2.0 * body and
                lower_wick >= total * 0.6 and
                close > (high + low) / 2)
    else:
        # Bearish pin: long upper wick, close in lower half
        upper_wick = high - max(open_, close)
        lower_wick = min(open_, close) - low
        return (upper_wick >= 2.0 * body and
                upper_wick >= total * 0.6 and
                close < (high + low) / 2)


# ── Tweezer Detection ─────────────────────────────────────────────────────────

def _is_tweezer(highs: np.ndarray, lows: np.ndarray,
                idx: int, is_bull: bool,
                atr: float, tol_mult: float = 0.1) -> bool:
    """
    Tweezer bottom: two candles with matching lows (± tolerance)
    Tweezer top:    two candles with matching highs
    """
    if idx < 1: return False
    tol = atr * tol_mult
    if is_bull:
        return abs(lows[idx] - lows[idx - 1]) <= tol
    else:
        return abs(highs[idx] - highs[idx - 1]) <= tol


# ── Main Signal Generator ──────────────────────────────────────────────────────

def compute_signals(candles: list, pair: str, timeframe: str) -> list:
    """
    RSI Extreme + Reversal Pattern + FVG confluence strategy.
    Drop-in replacement for strategy.py.
    """
    if pair in EXCLUDED: return []
    if len(candles) < 220: return []

    opens   = np.array([c['open']   for c in candles], dtype=np.float64)
    highs   = np.array([c['high']   for c in candles], dtype=np.float64)
    lows    = np.array([c['low']    for c in candles], dtype=np.float64)
    closes  = np.array([c['close']  for c in candles], dtype=np.float64)
    volumes = np.array([c['volume'] for c in candles], dtype=np.float64)

    # ── Indicators ────────────────────────────────────────────────────────────
    rsi     = talib.RSI(closes, timeperiod=14)
    ema21   = talib.EMA(closes, timeperiod=21)
    ema50   = talib.EMA(closes, timeperiod=50)
    ema200  = talib.EMA(closes, timeperiod=200)
    atr     = talib.ATR(highs, lows, closes, timeperiod=14)
    _, _, macd_hist = talib.MACD(closes, fastperiod=12, slowperiod=26, signalperiod=9)
    obv     = talib.OBV(closes, volumes)
    obv_ema = talib.EMA(obv, timeperiod=10)

    # HTF RSI
    tf_steps = {
        '5m':  {'4h': 48, '1d': 288}, '15m': {'4h': 16, '1d': 96},
        '30m': {'4h': 8,  '1d': 48},  '1h':  {'4h': 4,  '1d': 24},
        '4h':  {'4h': 1,  '1d': 6},   '6h':  {'4h': 1,  '1d': 4},
        '1d':  {'4h': 1,  '1d': 1},
    }.get(timeframe, {'4h': 4, '1d': 24})

    rsi_4h  = _sampled_rsi(closes, tf_steps['4h'])
    rsi_1d  = _sampled_rsi(closes, tf_steps['1d'])
    ema200_4h = _sampled_ema(closes, tf_steps['4h'], 200)

    # ── TA-Lib candle patterns ─────────────────────────────────────────────────
    pat_hammer    = talib.CDLHAMMER(opens, highs, lows, closes)
    pat_inv_ham   = talib.CDLINVERTEDHAMMER(opens, highs, lows, closes)
    pat_hang_man  = talib.CDLHANGINGMAN(opens, highs, lows, closes)
    pat_shoot     = talib.CDLSHOOTINGSTAR(opens, highs, lows, closes)
    pat_engulf    = talib.CDLENGULFING(opens, highs, lows, closes)
    pat_harami    = talib.CDLHARAMI(opens, highs, lows, closes)
    pat_harami_c  = talib.CDLHARAMICROSS(opens, highs, lows, closes)
    pat_morning   = talib.CDLMORNINGSTAR(opens, highs, lows, closes, penetration=0)
    pat_morning_d = talib.CDLMORNINGDOJISTAR(opens, highs, lows, closes, penetration=0)
    pat_evening   = talib.CDLEVENINGSTAR(opens, highs, lows, closes, penetration=0)
    pat_evening_d = talib.CDLEVENINGDOJISTAR(opens, highs, lows, closes, penetration=0)
    pat_3white    = talib.CDL3WHITESOLDIERS(opens, highs, lows, closes)
    pat_3crows    = talib.CDL3BLACKCROWS(opens, highs, lows, closes)
    pat_piercing  = talib.CDLPIERCING(opens, highs, lows, closes)
    pat_darkcloud = talib.CDLDARKCLOUDCOVER(opens, highs, lows, closes, penetration=0.5)
    pat_doji      = talib.CDLDOJI(opens, highs, lows, closes)
    pat_dragonfly = talib.CDLDRAGONFLYDOJI(opens, highs, lows, closes)
    pat_gravestone= talib.CDLGRAVESTONEDOJI(opens, highs, lows, closes)
    pat_marubozu  = talib.CDLMARUBOZU(opens, highs, lows, closes)

    # S/R levels
    sr_levels = _detect_sr(highs, lows)

    # ── Last candle ───────────────────────────────────────────────────────────
    i = len(candles) - 1
    if i < 10: return []

    req = [rsi[i], atr[i], ema200[i]]
    if any(np.isnan(v) for v in req): return []

    close   = closes[i]
    open_   = opens[i]
    high    = highs[i]
    low     = lows[i]
    cur_rsi = rsi[i]
    cur_atr = atr[i]

    # Dead market guard
    if close <= 0 or cur_atr / close < ATR_MIN_PCT: return []

    e21  = ema21[i]  if not np.isnan(ema21[i])  else close
    e50  = ema50[i]  if not np.isnan(ema50[i])  else close
    e200 = ema200[i] if not np.isnan(ema200[i]) else close

    r_4h = rsi_4h[i]
    r_1d = rsi_1d[i]

    vol20    = float(np.mean(volumes[max(0, i-20):i])) if i >= 20 else float(np.mean(volumes[:i+1]))
    cur_vol  = volumes[i]
    vol_ratio= cur_vol / vol20 if vol20 > 0 else 1.0

    cur_hist  = macd_hist[i]  if not np.isnan(macd_hist[i])  else 0.0
    prev_hist = macd_hist[i-1] if i > 0 and not np.isnan(macd_hist[i-1]) else 0.0

    # OBV trend
    obv_bullish = not np.isnan(obv_ema[i]) and obv[i] > obv_ema[i]
    obv_bearish = not np.isnan(obv_ema[i]) and obv[i] < obv_ema[i]

    signals = []

    for is_sell in [False]:   # LONG-ONLY — shorts disabled (market is bullish)

        # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
        # STEP 1: RSI EXTREME ZONE CHECK
        # RSI must be oversold (for buys) or overbought (for sells)
        # on the current timeframe AND at least one HTF (4h or 1d)
        # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

        # Check if RSI was in extreme zone in the last RSI_LOOKBACK bars
        if not is_sell:
            # LONG: find oversold in recent bars
            rsi_extreme_recent = any(
                not np.isnan(rsi[i - j]) and rsi[i - j] <= RSI_OS
                for j in range(0, min(RSI_LOOKBACK + 1, i + 1))
            )
            if not rsi_extreme_recent:
                continue

            # Get the minimum RSI in the lookback window
            rsi_window = [rsi[i - j] for j in range(0, min(RSI_LOOKBACK + 1, i + 1))
                         if not np.isnan(rsi[i - j])]
            min_rsi = min(rsi_window) if rsi_window else cur_rsi

            # Tier based on RSI depth
            if min_rsi <= RSI_EXTREME_OS:   rsi_tier = 'GOLDEN'
            elif min_rsi <= RSI_STRONG_OS:  rsi_tier = 'SILVER'
            else:                           rsi_tier = 'NORMAL'

            # HTF confirmation (bonus, not hard requirement)
            htf_os = (not np.isnan(r_4h) and r_4h <= RSI_OS + 5) or \
                     (not np.isnan(r_1d) and r_1d <= RSI_OS + 8)

            # Stricter RSI requirement for historically poor pairs
            if pair in STRICT_RSI_PAIRS and min_rsi > RSI_STRONG_OS:
                continue  # DOGE/LINK etc. must reach SILVER zone RSI, not just NORMAL

            # ━━ EMA200 TREND FILTER — HARD GATE ━━━━━━━━━━━━━━━━━━━━━━━━━━━━
            # Only take LONG signals when price is ABOVE EMA200.
            # This is the single most important filter to avoid catching
            # falling knives in downtrending coins.
            #
            # Two-level check:
            #   Level 1 (entry TF EMA200): price must be above it
            #   Level 2 (4H EMA200):       simulated higher-TF must also agree
            #
            # Slack allowed: price can be up to 2% below EMA200 if the 4H
            # EMA200 is still sloping upward (deep dip in uptrend is valid).
            if not np.isnan(e200) and e200 > 0:
                ema200_4h_val = ema200_4h[i] if not np.isnan(ema200_4h[i]) else e200

                # Hard reject: price more than 2% below EMA200
                if close < e200 * 0.98:
                    continue

                # If price is 0-2% below EMA200, require 4H EMA200 slope upward
                if close < e200:
                    # Check EMA200 slope: compare current vs 10 bars ago
                    lookback = min(10, i)
                    e200_prev = ema200[i - lookback]
                    if not np.isnan(e200_prev) and e200 <= e200_prev:
                        continue  # EMA200 flat or declining — skip

                # 4H EMA200 must also be below price (no longs under 4H EMA200)
                if not np.isnan(ema200_4h_val) and close < ema200_4h_val * 0.97:
                    continue

        else:
            # SHORT: find overbought in recent bars
            rsi_extreme_recent = any(
                not np.isnan(rsi[i - j]) and rsi[i - j] >= RSI_OB
                for j in range(0, min(RSI_LOOKBACK + 1, i + 1))
            )
            if not rsi_extreme_recent:
                continue

            rsi_window = [rsi[i - j] for j in range(0, min(RSI_LOOKBACK + 1, i + 1))
                         if not np.isnan(rsi[i - j])]
            max_rsi = max(rsi_window) if rsi_window else cur_rsi

            if max_rsi >= RSI_EXTREME_OB:   rsi_tier = 'GOLDEN'
            elif max_rsi >= RSI_STRONG_OB:  rsi_tier = 'SILVER'
            else:                           rsi_tier = 'NORMAL'

            htf_os = (not np.isnan(r_4h) and r_4h >= RSI_OB - 5) or \
                     (not np.isnan(r_1d) and r_1d >= RSI_OB - 8)

        # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
        # STEP 2: REVERSAL PATTERN DETECTION
        # Collect ALL patterns present, score them, require at least one
        # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

        patterns_found = []
        pattern_score  = 0

        if not is_sell:   # ── BULLISH REVERSAL PATTERNS ──────────────────────

            # Single candle patterns (high reliability)
            if pat_hammer[i] != 0:
                patterns_found.append("🔨 Hammer"); pattern_score += 7
            if pat_engulf[i] > 0:
                patterns_found.append("🟢 Bullish Engulfing"); pattern_score += 9
            if pat_harami[i] > 0:
                patterns_found.append("Bullish Harami"); pattern_score += 6
            if pat_harami_c[i] > 0:
                patterns_found.append("Bullish Harami Cross"); pattern_score += 7
            if pat_inv_ham[i] != 0:
                patterns_found.append("Inverted Hammer"); pattern_score += 5
            if pat_piercing[i] != 0:
                patterns_found.append("Piercing Line"); pattern_score += 7
            if pat_dragonfly[i] != 0:
                patterns_found.append("Dragonfly Doji"); pattern_score += 7
            if pat_doji[i] != 0 and close > e50 * 0.99:
                patterns_found.append("Doji (indecision)"); pattern_score += 4
            if pat_marubozu[i] > 0:
                patterns_found.append("🟢 Bullish Marubozu"); pattern_score += 8

            # Multi-candle patterns (very high reliability)
            if pat_morning[i] != 0:
                patterns_found.append("🌅 Morning Star"); pattern_score += 10
            if pat_morning_d[i] != 0:
                patterns_found.append("🌅 Morning Doji Star"); pattern_score += 11
            if pat_3white[i] != 0:
                patterns_found.append("⬆️  Three White Soldiers"); pattern_score += 10

            # Custom pin bar
            if _is_pin_bar(open_, high, low, close, cur_atr, is_bull=True):
                patterns_found.append("📍 Bullish Pin Bar"); pattern_score += 8

            # Tweezer bottom
            if _is_tweezer(highs, lows, i, is_bull=True, atr=cur_atr):
                patterns_found.append("Tweezer Bottom"); pattern_score += 6

            # Double bottom
            db = _find_double_pattern(highs, lows, closes, i, 'double_bottom')
            if db:
                patterns_found.append(f"⛰️  Double Bottom ({db['depth_pct']}% depth)")
                pattern_score += 12

        else:   # ── BEARISH REVERSAL PATTERNS ────────────────────────────────

            if pat_hang_man[i] != 0:
                patterns_found.append("Hanging Man"); pattern_score += 7
            if pat_engulf[i] < 0:
                patterns_found.append("🔴 Bearish Engulfing"); pattern_score += 9
            if pat_harami[i] < 0:
                patterns_found.append("Bearish Harami"); pattern_score += 6
            if pat_harami_c[i] < 0:
                patterns_found.append("Bearish Harami Cross"); pattern_score += 7
            if pat_shoot[i] != 0:
                patterns_found.append("⭐ Shooting Star"); pattern_score += 8
            if pat_darkcloud[i] != 0:
                patterns_found.append("Dark Cloud Cover"); pattern_score += 7
            if pat_gravestone[i] != 0:
                patterns_found.append("Gravestone Doji"); pattern_score += 7
            if pat_doji[i] != 0 and close < e50 * 1.01:
                patterns_found.append("Doji (indecision)"); pattern_score += 4
            if pat_marubozu[i] < 0:
                patterns_found.append("🔴 Bearish Marubozu"); pattern_score += 8

            if pat_evening[i] != 0:
                patterns_found.append("🌆 Evening Star"); pattern_score += 10
            if pat_evening_d[i] != 0:
                patterns_found.append("🌆 Evening Doji Star"); pattern_score += 11
            if pat_3crows[i] != 0:
                patterns_found.append("⬇️  Three Black Crows"); pattern_score += 10

            if _is_pin_bar(open_, high, low, close, cur_atr, is_bull=False):
                patterns_found.append("📍 Bearish Pin Bar"); pattern_score += 8

            if _is_tweezer(highs, lows, i, is_bull=False, atr=cur_atr):
                patterns_found.append("Tweezer Top"); pattern_score += 6

            dt = _find_double_pattern(highs, lows, closes, i, 'double_top')
            if dt:
                patterns_found.append(f"⛰️  Double Top ({dt['depth_pct']}% depth)")
                pattern_score += 12

        # REQUIRE at least one reversal pattern
        if not patterns_found:
            continue

        # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
        # STEP 3: FAIR VALUE GAP (FVG) CHECK
        # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

        fvg = _find_fvg(highs, lows, cur_atr, i,
                        direction='bull' if not is_sell else 'bear')

        fvg_score = 0
        fvg_label = None
        if fvg:
            # Is price currently AT the FVG? (inside or touching)
            at_fvg = (fvg['bot'] <= close <= fvg['top']) if not is_sell else \
                     (fvg['bot'] <= close <= fvg['top'])
            if at_fvg:
                fvg_score = 12  # At FVG = highest bonus
                fvg_label = f"🔲 Price AT FVG ({fvg['type']}, size={fvg['size']/cur_atr:.1f}×ATR)"
            else:
                dist = abs(close - fvg['mid']) / close
                if dist < 0.01:   # within 1% of FVG midpoint
                    fvg_score = 8
                    fvg_label = f"🔲 Near FVG ({fvg['type']}, {dist*100:.1f}% away)"
                elif dist < 0.025:
                    fvg_score = 4
                    fvg_label = f"FVG nearby ({dist*100:.1f}% away)"

        # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
        # STEP 4: STRUCTURE / ADDITIONAL CONFLUENCE
        # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

        structure_score = 0
        structure_labels = []

        # Near key EMA
        tol = cur_atr * 0.8
        if not is_sell:
            if abs(low - e21) <= tol:
                structure_score += 5; structure_labels.append("At EMA21 support")
            elif abs(low - e50) <= tol:
                structure_score += 5; structure_labels.append("At EMA50 support")
            elif abs(low - e200) <= tol:
                structure_score += 8; structure_labels.append("🏦 At EMA200 support")
        else:
            if abs(high - e21) <= tol:
                structure_score += 5; structure_labels.append("At EMA21 resistance")
            elif abs(high - e50) <= tol:
                structure_score += 5; structure_labels.append("At EMA50 resistance")
            elif abs(high - e200) <= tol:
                structure_score += 8; structure_labels.append("🏦 At EMA200 resistance")

        # Near S/R level
        near_sr = next((l for l in sr_levels
                        if abs(close - l['price']) / close < 0.012), None)
        if near_sr:
            sr_bonus = min(near_sr['strength'] * 3, 9)
            structure_score += sr_bonus
            structure_labels.append(
                f"At S/R level ${near_sr['price']:.4f} (strength {near_sr['strength']})"
            )

        # MACD alignment
        macd_flip = (not is_sell and prev_hist < 0 < cur_hist) or \
                    (is_sell and prev_hist > 0 > cur_hist)
        if macd_flip:
            structure_score += 7; structure_labels.append("MACD histogram flip ✓")
        elif (not is_sell and cur_hist > prev_hist) or \
             (is_sell and cur_hist < prev_hist):
            structure_score += 3; structure_labels.append("MACD momentum turning")

        # OBV alignment
        if not is_sell and obv_bullish:
            structure_score += 4; structure_labels.append("OBV bullish ✓")
        elif is_sell and obv_bearish:
            structure_score += 4; structure_labels.append("OBV bearish ✓")

        # Volume confirmation
        if vol_ratio >= 1.5:
            structure_score += 5; structure_labels.append(f"Volume {vol_ratio:.1f}× avg 🔥")
        elif vol_ratio >= 1.0:
            structure_score += 2; structure_labels.append(f"Volume {vol_ratio:.1f}× avg")

        # HTF RSI confirmation
        if htf_os:
            structure_score += 5
            structure_labels.append("HTF RSI confirms zone ✓")

        # Daily RSI context
        if not np.isnan(r_1d):
            if not is_sell and r_1d < 45:
                structure_score += 3; structure_labels.append(f"Daily RSI {r_1d:.0f} (low)")
            elif is_sell and r_1d > 55:
                structure_score += 3; structure_labels.append(f"Daily RSI {r_1d:.0f} (high)")

        # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
        # STEP 5: RISK MANAGEMENT
        # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

        swing_lo = float(np.min(lows[max(0, i - SWING_LOOKBACK):i + 1]))
        swing_hi = float(np.max(highs[max(0, i - SWING_LOOKBACK):i + 1]))

        if is_sell:
            sl = swing_hi + cur_atr * 0.15
        else:
            sl = swing_lo - cur_atr * 0.15

        sl_dist = abs(close - sl)
        if sl_dist <= 0 or sl_dist > cur_atr * 4.0:
            continue

        # NEW: SL distance % filters — avoid noise stops and oversized positions
        sl_pct = sl_dist / close
        if sl_pct < MIN_SL_PCT:   continue  # SL too tight — will be wicked out by noise
        if sl_pct > MAX_SL_PCT:   continue  # SL too wide — position size too small to matter

        # TP: S/R level if achieves MIN_RR, else 2.3× SL distance
        sr_tp = _next_sr(close, sr_levels, 'below' if is_sell else 'above', 0.004)
        tp_from_sr = False
        if sr_tp is not None and abs(sr_tp - close) / sl_dist >= MIN_RR:
            tp = sr_tp; tp_from_sr = True
        else:
            tp = (close - sl_dist * 2.3) if is_sell else (close + sl_dist * 2.3)

        rr = round(abs(tp - close) / sl_dist, 2)
        if rr < MIN_RR: continue
        if rr > MAX_RR:
            # Cap TP at MAX_RR — don't set unreachable targets
            tp = (close + sl_dist * MAX_RR) if not is_sell else (close - sl_dist * MAX_RR)
            rr = MAX_RR

        # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
        # TIER UPGRADE: Combine RSI tier with pattern/confluence strength
        # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

        total_confluence = pattern_score + fvg_score + structure_score
        # Upgrade tier based on total confluence score
        if rsi_tier == 'NORMAL' and total_confluence >= 25:
            tier = 'SILVER'
        elif rsi_tier == 'SILVER' and total_confluence >= 30:
            tier = 'GOLDEN'
        else:
            tier = rsi_tier

        # Additional upgrade: double top/bottom in GOLDEN RSI zone
        has_double = any('Double' in p for p in patterns_found)
        if has_double and rsi_tier != 'NORMAL':
            tier = 'GOLDEN'

        # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
        # CONFIDENCE SCORE
        # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

        base  = {'GOLDEN': 70, 'SILVER': 60, 'NORMAL': 50}[tier]
        score = base + (pattern_score // 2) + (fvg_score // 2) + (structure_score // 3)

        # Build reasons list (most important first)
        reasons = []
        tier_icon = {'GOLDEN':'🏆','SILVER':'🥈','NORMAL':'⚡'}[tier]
        direction = 'BUY' if not is_sell else 'SELL'

        # RSI zone
        if not is_sell:
            rsi_label = f"RSI oversold ({min_rsi:.0f})"
        else:
            rsi_label = f"RSI overbought ({max_rsi:.0f})"
        reasons.append(f"{tier_icon} {direction} — {rsi_label}")

        # Patterns (top 2)
        for p in patterns_found[:2]:
            reasons.append(p)

        # FVG
        if fvg_label:
            reasons.append(fvg_label)

        # Structure (top 2)
        for s in structure_labels[:2]:
            reasons.append(s)

        # R:R
        if rr >= 4.0:   score += 8; reasons.append(f"🔥 Exceptional R:R 1:{rr}")
        elif rr >= 3.0: score += 5; reasons.append(f"💎 Strong R:R 1:{rr}")
        elif rr >= 2.5: score += 3; reasons.append(f"✅ Good R:R 1:{rr}")
        else:           reasons.append(f"R:R 1:{rr}")

        if tp_from_sr:
            score += 4; reasons.append("TP at S/R level ✓")

        confidence = min(int(score), 100)

        # EMA stack label
        e7   = talib.EMA(closes, timeperiod=7)[i]
        e100 = talib.EMA(closes, timeperiod=100)[i]
        def stack_lbl(a,b,c,d,e):
            if any(np.isnan(v) for v in [a,b,c,d,e]): return "N/A"
            if a>b>c>d>e: return "Full Bull 7>21>50>100>200"
            if a<b<c<d<e: return "Full Bear 7<21<50<100<200"
            if a>b>c: return "Bull 7>21>50"
            if a<b<c: return "Bear 7<21<50"
            return "Mixed"

        signals.append({
            'id':            str(uuid.uuid4()),
            'pair':          pair,
            'timeframe':     timeframe,
            'type':          'SHORT' if is_sell else 'LONG',
            'tier':          tier,
            'confidence':    confidence,
            'reasons':       reasons,
            'entry':         float(round(close, 8)),
            'stopLoss':      float(round(sl,    8)),
            'takeProfit':    float(round(tp,    8)),
            'riskReward':    rr,
            # ── Trailing stop params (embedded so UI + extension can use them) ─
            'trailActivate': float(round(close + TRAIL_ACTIVATE_R * sl_dist, 8)),  # price level
            'trailDistance': float(round(TRAIL_DISTANCE_R * sl_dist, 8)),          # gap in price
            'trailActivateR':TRAIL_ACTIVATE_R,
            'trailDistanceR':TRAIL_DISTANCE_R,
            # ─────────────────────────────────────────────────────────────────
            'timestamp':     int(time.time() * 1000),
            'candleTime':    candles[-1]['time'],
            'indicators': {
                'rsi':         float(round(cur_rsi, 2)),
                'rsi_4h':      float(round(r_4h, 2)) if not np.isnan(r_4h) else None,
                'rsi_1d':      float(round(r_1d, 2)) if not np.isnan(r_1d) else None,
                'emaStack':    stack_lbl(e7, e21, e50, e100, e200),
                'macdCross':   bool(macd_flip),
                'patterns':    patterns_found,          # list of pattern name strings
                'fvg':         fvg_label,               # FVG description string or None
                'nearLevel':   near_sr,
                'patternScore':pattern_score,
                'fvgScore':    fvg_score,
                'structScore': structure_score,
            },
        })

    return signals
