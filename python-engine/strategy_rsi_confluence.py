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

MIN_RR           = 2.5   # minimum R:R ratio
MAX_RR           = 4.0   # cap R:R
MIN_SL_PCT       = 0.010 # SL must be ≥ 1.0% from entry (was 0.3% — too tight, wick stops)
MAX_SL_PCT       = 0.035 # SL max 3.5% — wider to accommodate ATR-based minimum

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
TRAIL_ACTIVATE_R  = 1.8    # activate after +1.8R — price must move well in favour first
TRAIL_DISTANCE_R  = 0.5    # trail 0.5R below peak — gives more room to breathe

# RSI thresholds — tightened based on data analysis:
# RSI 15-25: 57-60% WR ✅  RSI 25-35: 43-47% WR ❌
# Only enter when RSI is in the high-quality zone (≤ 28)
RSI_EXTREME_OS   = 20   # Deeply oversold  → GOLDEN zone — 61%+ WR (data: RSI 20-25 best)
RSI_STRONG_OS    = 23   # Strongly oversold → SILVER zone
RSI_OS           = 25   # Oversold          → entry threshold — RSI 25-30 only 44% WR, cut it

RSI_EXTREME_OB   = 78   # Deeply overbought → GOLDEN zone (was 75)
RSI_STRONG_OB    = 72   # Strongly overbought → SILVER zone (was 70)
RSI_OB           = 68   # Overbought          → entry threshold (was 67)

RSI_LOOKBACK     = 3    # RSI must have touched extreme in last 3 bars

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


def _supertrend(highs: np.ndarray, lows: np.ndarray, closes: np.ndarray,
                period: int = 10, multiplier: float = 3.0):
    """
    SuperTrend indicator — returns (st_line, direction).
    direction: 1 = uptrend (price above ST), -1 = downtrend (price below ST).
    Used as the primary trend gate for LONG signals:
      only fire LONG when SuperTrend direction = 1 (uptrend confirmed).
    """
    atr     = talib.ATR(highs, lows, closes, timeperiod=period)
    hl2     = (highs + lows) / 2.0
    st      = np.zeros(len(closes), dtype=np.float64)
    direct  = np.zeros(len(closes), dtype=np.int8)
    f_upper = np.full(len(closes), np.nan)
    f_lower = np.full(len(closes), np.nan)

    for i in range(1, len(closes)):
        if np.isnan(atr[i]):
            direct[i] = direct[i-1]; st[i] = st[i-1]; continue

        bu = hl2[i] + multiplier * atr[i]
        bl = hl2[i] - multiplier * atr[i]

        # Final upper band
        f_upper[i] = bu if (np.isnan(f_upper[i-1]) or bu < f_upper[i-1]
                            or closes[i-1] > f_upper[i-1]) else f_upper[i-1]
        # Final lower band
        f_lower[i] = bl if (np.isnan(f_lower[i-1]) or bl > f_lower[i-1]
                            or closes[i-1] < f_lower[i-1]) else f_lower[i-1]

        if direct[i-1] == -1 and closes[i] > f_upper[i]:
            direct[i] = 1
        elif direct[i-1] == 1 and closes[i] < f_lower[i]:
            direct[i] = -1
        else:
            direct[i] = direct[i-1] if direct[i-1] != 0 else (
                1 if closes[i] > f_upper[i] else -1)

        st[i] = f_lower[i] if direct[i] == 1 else f_upper[i]

    return st, direct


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


# ── Bullish Flag Detection ─────────────────────────────────────────────────────

def _is_bull_flag(highs: np.ndarray, lows: np.ndarray, closes: np.ndarray,
                  idx: int, atr: float,
                  pole_bars: int = 10, flag_bars: int = 15,
                  min_pole_pct: float = 0.03) -> dict | None:
    """
    Detect a Bullish Flag pattern at idx.

    Structure:
      1. Flagpole  — strong rally of min_pole_pct% in last pole_bars candles
      2. Flag      — tight consolidation (max 50% retracement of pole, low ATR)
      3. Breakout  — current close breaks above flag's upper boundary

    Returns dict with details or None if not found.
    """
    if idx < pole_bars + flag_bars:
        return None

    # ── 1. Find flagpole ───────────────────────────────────────────────────────
    # Look back pole_bars candles for a strong impulsive move upward
    pole_start = idx - pole_bars - flag_bars
    pole_end   = idx - flag_bars
    if pole_start < 0:
        return None

    pole_low  = float(np.min(lows [pole_start:pole_end + 1]))
    pole_high = float(np.max(highs[pole_start:pole_end + 1]))
    pole_pct  = (pole_high - pole_low) / pole_low if pole_low > 0 else 0

    if pole_pct < min_pole_pct:   # pole must be at least 3% move
        return None

    # Pole must be mostly upward (close at pole_end > open at pole_start)
    if closes[pole_end] < closes[pole_start] * 1.01:
        return None

    # ── 2. Analyse flag (consolidation) ───────────────────────────────────────
    flag_start = pole_end
    flag_end   = idx
    flag_highs = highs[flag_start:flag_end + 1]
    flag_lows  = lows [flag_start:flag_end + 1]
    flag_closes= closes[flag_start:flag_end + 1]

    flag_high  = float(np.max(flag_highs))
    flag_low   = float(np.min(flag_lows))
    flag_range = flag_high - flag_low

    # Flag must be tight — range < 50% of pole height
    if flag_range > (pole_high - pole_low) * 0.5:
        return None

    # Flag should drift slightly down or sideways (not a new rally)
    flag_slope = (float(flag_closes[-1]) - float(flag_closes[0])) / max(float(flag_closes[0]), 1)
    if flag_slope > 0.02:   # flag drifting up too much — not a flag, it's a breakout already
        return None

    # ── 3. Breakout confirmation ───────────────────────────────────────────────
    # Current close breaks above flag's upper boundary
    breakout = closes[idx] > flag_high * 0.998   # within 0.2% of flag high = near breakout

    if not breakout:
        return None

    # Measure retracement of flag vs pole
    retracement = (pole_high - flag_low) / (pole_high - pole_low) * 100 if (pole_high - pole_low) > 0 else 0

    return {
        'pole_pct':     round(pole_pct * 100, 1),
        'flag_bars':    flag_end - flag_start,
        'retracement':  round(retracement, 0),
        'flag_high':    flag_high,
        'flag_low':     flag_low,
        'pole_high':    pole_high,
    }


# ── Main Signal Generator ──────────────────────────────────────────────────────

def compute_signals(candles: list, pair: str, timeframe: str,
                    candles_5m: list = None,
                    mode: str = 'both') -> list:
    """
    RSI Extreme + Reversal Pattern + FVG confluence strategy.
    Direction is determined purely by RSI zone (oversold→LONG, overbought→SHORT).
    SuperTrend gate removed — backtest showed it blocks profitable LONGs.
    mode param kept for backward compat but ignored (always fires both directions).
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

    # ── NEW: ADX — trend strength (0-100, >25 = strong trend) ────────────────
    # High ADX in oversold RSI = strong downtrend, risky for LONG
    # Low ADX = sideways, RSI reversal more reliable
    adx      = talib.ADX(highs, lows, closes, timeperiod=14)
    plus_di  = talib.PLUS_DI(highs, lows, closes, timeperiod=14)
    minus_di = talib.MINUS_DI(highs, lows, closes, timeperiod=14)

    # ── NEW: Bollinger Bands ──────────────────────────────────────────────────
    # RSI oversold + price at/below lower BB = extremely high WR entry
    bb_upper, bb_mid, bb_lower = talib.BBANDS(closes, timeperiod=20,
                                              nbdevup=2, nbdevdn=2)
    # BB position: 0 = at lower band, 1 = at upper band
    bb_width = bb_upper - bb_lower
    bb_pos   = np.where(bb_width > 0, (closes - bb_lower) / bb_width, 0.5)

    # ── NEW: Volume Delta (buying vs selling pressure) ────────────────────────
    # Positive delta = more buying, negative = more selling
    # Approximation: if close > open → buying candle, else selling
    up_vol   = np.where(closes >= opens, volumes, 0.0)
    dn_vol   = np.where(closes <  opens, volumes, 0.0)
    vol_delta_raw = up_vol - dn_vol
    # Smoothed 3-bar cumulative delta
    vol_delta = np.cumsum(vol_delta_raw)
    vol_delta_ema = talib.EMA(vol_delta, timeperiod=3)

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

    # ── NEW: ADX values ───────────────────────────────────────────────────────
    cur_adx      = float(adx[i])      if not np.isnan(adx[i])      else 20.0
    cur_plus_di  = float(plus_di[i])  if not np.isnan(plus_di[i])  else 20.0
    cur_minus_di = float(minus_di[i]) if not np.isnan(minus_di[i]) else 20.0
    strong_trend = cur_adx > 30                    # strong trend — risky for reversal
    trend_up     = cur_plus_di > cur_minus_di      # bullish DI alignment

    # ── NEW: Bollinger Band values ────────────────────────────────────────────
    cur_bb_upper = float(bb_upper[i]) if not np.isnan(bb_upper[i]) else close * 1.02
    cur_bb_lower = float(bb_lower[i]) if not np.isnan(bb_lower[i]) else close * 0.98
    cur_bb_pos   = float(bb_pos[i])   if not np.isnan(bb_pos[i])   else 0.5
    at_lower_bb  = cur_bb_pos < 0.15  # price near/below lower Bollinger Band
    at_upper_bb  = cur_bb_pos > 0.85  # price near/above upper Bollinger Band
    bb_squeeze   = (cur_bb_upper - cur_bb_lower) / max(close, 1e-10) < 0.04  # tight BB

    # ── NEW: Volume Delta ─────────────────────────────────────────────────────
    cur_delta     = float(vol_delta_ema[i]) if not np.isnan(vol_delta_ema[i]) else 0.0
    prev_delta    = float(vol_delta_ema[i-1]) if i > 0 and not np.isnan(vol_delta_ema[i-1]) else 0.0
    delta_rising  = cur_delta > prev_delta    # buying pressure increasing
    delta_falling = cur_delta < prev_delta    # selling pressure increasing

    signals = []

    for is_sell in [False, True]:
        # ── BTC Trend Alignment (confidence modifier, NOT a hard block) ───────
        # BTC trend is used as extra confluence, not a gate.
        # Fires ALL valid LONG and SHORT signals regardless of BTC direction.
        # - Aligned with BTC trend  → +8 confidence (extra confirmation)
        # - Against BTC trend       → -8 confidence (counter-trend warning)
        # - mode='both' (backtest)  → no adjustment
        if mode == 'long':
            btc_aligned = not is_sell   # LONG aligns with bullish BTC
        elif mode == 'short':
            btc_aligned = is_sell       # SHORT aligns with bearish BTC
        else:
            btc_aligned = True          # backtest: treat all as neutral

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

            # ━━ FIX 1: Raise 5m minimum RSI threshold ━━━━━━━━━━━━━━━━━━━━━━
            if timeframe == '5m' and min_rsi > RSI_STRONG_OS:  # RSI_STRONG_OS = 30
                continue   # 5m LONG only fires when RSI touched ≤ 30

            # ━━ FIX 2: Block LONGs when Full Bear EMA stack ━━━━━━━━━━━━━━━━
            e7_val  = talib.EMA(closes, timeperiod=7)[i]
            e21_val = ema21[i]
            if not np.isnan(e7_val) and not np.isnan(e21_val):
                if e7_val < e21_val:
                    if rsi_tier != 'GOLDEN':
                        continue   # Full bear stack + mild oversold = skip LONG

            # ━━ EMA STRUCTURE GATE — price must be above EMA100 and EMA200 ━━
            # Only enter LONG when not in a deep structural downtrend.
            # EMA200 is often support — allow LONGs near/at EMA200 (that's the bounce point).
            # Only block if price is significantly below key EMAs.
            e100_arr = talib.EMA(closes, timeperiod=100)
            e100_val = e100_arr[i] if not np.isnan(e100_arr[i]) else np.nan
            e200_val = ema200[i]   if not np.isnan(ema200[i])   else np.nan

            # Block if price is more than 3% below EMA100 (deep downtrend, not just a dip)
            if not np.isnan(e100_val) and close < e100_val * 0.97: continue
            # Allow LONGs at/near EMA200 (it's support) — only block if far below (>5%)
            if not np.isnan(e200_val) and close < e200_val * 0.95: continue

            # EMA9/25 confirmation — only require for 4h/6h (higher TF)
            # For 15m/30m a pullback below EMA9/25 with oversold RSI is fine
            if timeframe in ('4h', '6h'):
                e9_val  = talib.EMA(closes, timeperiod=9)[i]
                e25_val = talib.EMA(closes, timeperiod=25)[i]
                if not np.isnan(e9_val)  and close < e9_val:  continue
                if not np.isnan(e25_val) and close < e25_val: continue

            # ━━ 5M CONFIRMATION (15m only, RSI 33-45 zone) ━━━━━━━━━━━━━━━━
            # Apply 5m EMA9/25 cross filter only for SHALLOW oversold (33-45).
            # For DEEP oversold (RSI < 33): skip filter — pair is very oversold,
            # price reversal is high probability even without 5m confirmation.
            # For 33-45 zone: require 5m EMA9 above EMA25 + any bullish 5m candle.
            if timeframe == '15m' and candles_5m and len(candles_5m) >= 30:
                if 33 < cur_rsi <= 45:   # shallow oversold — apply 5m filter
                    c5_closes = np.array([c['close'] for c in candles_5m], dtype=np.float64)
                    c5_highs  = np.array([c['high']  for c in candles_5m], dtype=np.float64)
                    c5_lows   = np.array([c['low']   for c in candles_5m], dtype=np.float64)
                    c5_opens  = np.array([c['open']  for c in candles_5m], dtype=np.float64)
                    ema9_5m   = talib.EMA(c5_closes, timeperiod=9)
                    ema25_5m  = talib.EMA(c5_closes, timeperiod=25)
                    j = len(candles_5m) - 1
                    if not (np.isnan(ema9_5m[j]) or np.isnan(ema25_5m[j])):
                        ema9_above = ema9_5m[j] > ema25_5m[j]
                        pat_eng5 = talib.CDLENGULFING(c5_opens, c5_highs, c5_lows, c5_closes)
                        pat_ham5 = talib.CDLHAMMER(c5_opens, c5_highs, c5_lows, c5_closes)
                        # Either EMA cross OR strong bullish candle is enough
                        bullish_5m = (pat_eng5[j] > 0 or pat_ham5[j] != 0 or
                                      c5_closes[j] > c5_opens[j] * 1.003)
                        if not (ema9_above or bullish_5m):
                            continue  # neither EMA cross nor bullish — skip
                # RSI < 33 (deep oversold): allow without 5m confirmation

        else:
            # ━━ SHORT STRATEGY ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
            # RSI overbought + bearish pattern. Direction purely from RSI zone.

            # RSI must be overbought in recent bars
            rsi_extreme_recent = any(
                not np.isnan(rsi[i - j]) and rsi[i - j] >= RSI_STRONG_OB   # >= 70
                for j in range(0, min(RSI_LOOKBACK + 1, i + 1))
            )
            # Sustained overbought: 3+ bars above 65 (catches GMEBUSDT-style moves)
            if not rsi_extreme_recent and i >= 3:
                sustained = sum(1 for j in range(1, min(6, i+1))
                                if not np.isnan(rsi[i-j]) and rsi[i-j] >= 65)
                if sustained >= 3:
                    rsi_extreme_recent = True

            if not rsi_extreme_recent:
                continue

            rsi_window = [rsi[i - j] for j in range(0, min(RSI_LOOKBACK + 1, i + 1))
                         if not np.isnan(rsi[i - j])]
            max_rsi = max(rsi_window) if rsi_window else cur_rsi

            if max_rsi >= RSI_EXTREME_OB:   rsi_tier = 'GOLDEN'
            elif max_rsi >= RSI_STRONG_OB:  rsi_tier = 'SILVER'
            elif max_rsi >= 65:             rsi_tier = 'SILVER'  # sustained OB
            else:                           rsi_tier = 'NORMAL'

            if rsi_tier == 'NORMAL':
                continue   # no NORMAL-tier shorts — historically poor WR

            # RSI must be declining (reversal confirmed, not still rising)
            if i >= 2 and not np.isnan(rsi[i-1]) and not np.isnan(rsi[i-2]):
                rsi_rising     = rsi[i] > rsi[i-1]
                peaked_recently= (rsi[i-1] > rsi[i-2]) and (rsi[i] < rsi[i-1])
                if rsi_rising and not peaked_recently:
                    continue

            # No shorting extreme parabolic (>15% above EMA200) — relaxed from 8%
            # 8% was too tight — blocked valid SHORT setups
            if not np.isnan(e200) and e200 > 0 and close > e200 * 1.15:
                continue

            # ━━ FIX A: Block SHORTs on Full Bull EMA stack ━━━━━━━━━━━━━━━━
            # Data: all 4 losses today were SHORT into Full Bull 7>21>50>100>200
            # Strong uptrend — RSI can stay overbought for many candles.
            # Only allow SHORTs when at least EMA7 has crossed below EMA21
            # (momentum starting to crack) or price is parabolic (>10% above EMA50).
            e7_s   = talib.EMA(closes, timeperiod=7)[i]
            e21_s  = ema21[i]
            e50_s  = ema50[i]
            e100_s = talib.EMA(closes, timeperiod=100)[i]
            full_bull = (not any(np.isnan([e7_s, e21_s, e50_s, e100_s, e200]))
                         and e7_s > e21_s > e50_s > e100_s > e200)
            if full_bull:
                # Allow only if price is parabolic (extended far above EMA50)
                # OR if it's a 4h/6h signal (higher TF reversals more reliable)
                parabolic = close > e50_s * 1.10
                if not parabolic and timeframe not in ('4h', '6h'):
                    continue   # SHORT into Full Bull EMA on small TF — skip

            # ━━ FIX B: Require 4H RSI >= 68 for SHORTs ━━━━━━━━━━━━━━━━━━━━
            # All 4 losses today had 4H RSI 65-67 — not truly overbought on HTF.
            # Without HTF confirmation the move just keeps going up.
            # Raised from 65 → 68 to require genuine HTF overbought.
            if not np.isnan(r_4h) and r_4h < 68:
                continue   # 4H RSI not overbought enough — SHORT is premature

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

            # ── Bullish Flag ───────────────────────────────────────────────────
            flag = _is_bull_flag(highs, lows, closes, i, cur_atr)
            if flag:
                patterns_found.append(
                    f"🚩 Bull Flag ({flag['pole_pct']}% pole, {flag['retracement']:.0f}% retrace)"
                )
                pattern_score += 11   # high score — continuation pattern in uptrend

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

        # ── NEW: Bollinger Band confirmation ──────────────────────────────────
        if not is_sell and at_lower_bb:
            structure_score += 8; structure_labels.append("📉 Price at Lower Bollinger Band ✓")
        elif is_sell and at_upper_bb:
            structure_score += 8; structure_labels.append("📈 Price at Upper Bollinger Band ✓")
        if bb_squeeze:
            structure_score += 3; structure_labels.append("BB Squeeze — volatility breakout imminent")

        # ── NEW: ADX trend strength ───────────────────────────────────────────
        if not is_sell:
            if not strong_trend:
                # Low ADX = sideways = RSI reversals more reliable
                structure_score += 5; structure_labels.append(f"ADX {cur_adx:.0f} (sideways → reversal favored)")
            elif trend_up:
                # Strong trend but in our direction
                structure_score += 3; structure_labels.append(f"ADX {cur_adx:.0f} (strong uptrend ✓)")
        else:
            if not strong_trend:
                structure_score += 5; structure_labels.append(f"ADX {cur_adx:.0f} (sideways → reversal favored)")
            elif not trend_up:
                structure_score += 3; structure_labels.append(f"ADX {cur_adx:.0f} (strong downtrend ✓)")

        # ── NEW: Volume Delta ─────────────────────────────────────────────────
        if not is_sell and delta_rising:
            structure_score += 5; structure_labels.append("📊 Volume Delta rising (buying pressure ✓)")
        elif is_sell and delta_falling:
            structure_score += 5; structure_labels.append("📊 Volume Delta falling (selling pressure ✓)")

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

        # ── Enforce minimum SL = 1.5×ATR to avoid wick stop-outs ────────────
        # Data analysis: 88% of losses had SL < 1.5% — too tight for noise
        min_sl_dist = 1.5 * cur_atr
        if sl_dist < min_sl_dist:
            # Widen SL to 1.5×ATR
            sl = (close - min_sl_dist) if not is_sell else (close + min_sl_dist)
            sl_dist = min_sl_dist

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

        # Block NORMAL tier for both LONG and SHORT — historically poor WR
        # Only SILVER and GOLDEN have enough confluence to be reliable
        if tier == 'NORMAL':
            continue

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

        # ── BTC Trend Alignment — confidence modifier ─────────────────────────
        # Aligned = extra confirmation → boost. Counter-trend = warning → penalty.
        if mode != 'both':
            if btc_aligned:
                score += 8
                reasons.append("✅ BTC trend aligned")
            else:
                score -= 8
                reasons.append("⚠️ Counter-trend (BTC disagrees)")

        confidence = min(int(score), 100)

        # ── Dynamic trailing stop ─────────────────────────────────────────────
        from trail_engine import compute_dynamic_trail
        is_long_sig = not is_sell
        _trail = compute_dynamic_trail(
            candles[:i+1], close, sl,
            is_long=is_long_sig,
            strategy='RSI_REVERSAL'
        )
        _ta = _trail['trailActivate']
        _tg = _trail['trailDistance']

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
            'btc_aligned':   btc_aligned,
            'reasons':       reasons,
            'entry':         float(round(close, 8)),
            'stopLoss':      float(round(sl,    8)),
            'takeProfit':    float(round(tp,    8)),
            'riskReward':    rr,
            # ── Dynamic trailing stop (ATR-based) ─────────────────────────────
            'trailActivate': float(round(_ta, 8)),
            'trailDistance': float(round(_tg, 8)),
            'trailActivateR':_trail['trailActivateR'],
            'trailDistanceR':_trail['trailDistanceR'],
            # ─────────────────────────────────────────────────────────────────
            'timestamp':     int(time.time() * 1000),
            'candleTime':    candles[-1]['time'],
            'indicators': {
                'rsi':         float(round(cur_rsi, 2)),
                'rsi_4h':      float(round(r_4h, 2)) if not np.isnan(r_4h) else None,
                'rsi_1d':      float(round(r_1d, 2)) if not np.isnan(r_1d) else None,
                'emaStack':    stack_lbl(e7, e21, e50, e100, e200),
                'macdCross':   bool(macd_flip),
                'patterns':    patterns_found,
                'fvg':         fvg_label,
                'nearLevel':   near_sr,
                'patternScore':pattern_score,
                'fvgScore':    fvg_score,
                'structScore': structure_score,
                # ── NEW indicators ────────────────────────────────────────────
                'adx':         float(round(cur_adx, 1)),
                'adx_strong':  bool(strong_trend),
                'bb_pos':      float(round(cur_bb_pos, 3)),
                'at_lower_bb': bool(at_lower_bb),
                'at_upper_bb': bool(at_upper_bb),
                'bb_squeeze':  bool(bb_squeeze),
                'vol_delta_rising':  bool(delta_rising),
                'vol_delta_falling': bool(delta_falling),
                'btc_aligned':       btc_aligned,
                'btc_mode':          mode,
            },
        })

    return signals
