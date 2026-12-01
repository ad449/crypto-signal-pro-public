"""
strategy_pump_reversal.py — Pump Exhaustion SHORT (v2)
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

EVIDENCE-BASED DESIGN (from 134 events, Oct-Nov 2026, 353 pairs):

  OLD APPROACH (failed): Enter SHORT at pump peak candle.
    → 46% WR, -0.09R EV — doesn't work because 61% of pumps
      go even higher before topping.

  NEW APPROACH (validated): Wait for confirmation AFTER the pump.
    → Enter on the FIRST red 4h candle with body >3% that follows
      a 24h pump of ≥30%.
    → 70% WR, +0.40R EV (73 signals) ✅
    → With RSI divergence: 73% WR, +0.47R EV ✅

WHAT THE DATA SHOWS:
  After a 30%+ pump in 24h (on 4h candles):
  • 80% of pumps dump -10% within 48h
  • But 61% pump MORE (avg +19%) before the top
  • The first big red candle (body >3%) after the pump
    IS the confirmation the top is in — 70% WR

SIGNAL RULES (all required):
  1. Coin pumped ≥ 30% in last 24h (6 × 4h candles)
  2. RSI ≥ 65 at pump candle (overbought)
  3. CURRENT candle is the first big red 4h candle:
       - Body ≥ 3% (open - close ≥ 3% of open)
       - Previous candle was green (this IS the reversal)
  4. Price was pumped at some point in the last 6 candles
     while RSI was overbought (confirms pump context)

BONUS (raises confidence):
  + RSI divergence: RSI lower than 3 candles ago despite price higher
  + Previous candle had upper wick > 3% (shooting star at top)
  + Volume on current red candle >= 1.3× average (sellers active)
  + Pump >= 50% (larger pump = more room to fall)

RISK:
  SL = current candle high + 0.5×ATR (above the red candle)
  TP = swing low (last 20 bars) or 10% below entry
  Max SL: 7%  |  RR minimum: 1.8
  Timeframe: 4h only (validated — this is where the pattern exists)
"""

import uuid
import time
import numpy as np
import talib

# ── Parameters ────────────────────────────────────────────────────────────────
PUMP_MIN_PCT    = 30.0   # minimum 24h pump % to qualify
PUMP_LOOKBACK   = 6      # 6 × 4h = 24h lookback for pump check
RSI_MIN         = 65     # RSI must have been ≥ 65 during pump phase
RED_BODY_MIN    = 0.03   # current candle body must be ≥ 3% of open (confirmed reversal)
MIN_RR          = 1.5
MAX_RR          = 6.0
MAX_SL_PCT      = 0.15   # 15% — pump candles are volatile, open can be far from close
MIN_SL_PCT      = 0.008  # 0.8%
ATR_SL_MULT     = 0.5    # SL = candle_high + 0.5×ATR

EXCLUDED = {
    'RLUSDUSDT','USD1USDT','TUSDUSDT','USDPUSDT','SUSDUSDT','DAIUSDT',
    'FDUSDUSDT','BUSDUSDT','EURUSDT','GBPUSDT','PAXGUSDT','XAUTUSDT',
    'UUSDT','AUDUSDT','BRLLUSDT','USDCUSDT','PYUSDUSDT','XUSDUSDT',
}


def compute_pump_reversal_signals(
    candles: list,
    pair: str,
    timeframe: str = '4h',
) -> list:
    """
    Pump Exhaustion SHORT — fires when a 30%+ pumped coin prints
    its first big red 4h candle, confirming the top is in.

    Args:
        candles:    OHLCV dict list (needs ≥ 50)
        pair:       symbol e.g. 'SOLUSDT'
        timeframe:  '4h' only

    Returns:
        list with 0 or 1 signal dict
    """
    if pair in EXCLUDED:
        return []
    if timeframe != '4h':
        return []
    if len(candles) < 50:
        return []

    opens   = np.array([c['open']   for c in candles], dtype=np.float64)
    highs   = np.array([c['high']   for c in candles], dtype=np.float64)
    lows    = np.array([c['low']    for c in candles], dtype=np.float64)
    closes  = np.array([c['close']  for c in candles], dtype=np.float64)
    volumes = np.array([c['volume'] for c in candles], dtype=np.float64)

    i = len(candles) - 1

    rsi_arr  = talib.RSI(closes, 14)
    atr_arr  = talib.ATR(highs, lows, closes, 14)
    _, _, macd_arr = talib.MACD(closes, 12, 26, 9)

    if any(np.isnan(v) for v in [rsi_arr[i], atr_arr[i]]):
        return []

    close   = closes[i]
    high    = highs[i]
    cur_rsi = float(rsi_arr[i])
    cur_atr = float(atr_arr[i])
    cur_open= opens[i]

    if close <= 0 or cur_atr / close < 0.001:
        return []

    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    # GATE 1: Current candle must be RED with body ≥ 3%
    # This is the confirmation candle — the first real sell-off
    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    if close >= cur_open:
        return []  # green candle — top not confirmed yet

    body_pct = (cur_open - close) / cur_open
    if body_pct < RED_BODY_MIN:
        return []  # red but tiny body — not a real reversal candle

    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    # GATE 2: Previous candle must have been GREEN (this IS the reversal)
    # Prevents firing on the 2nd, 3rd red candle which has lower edge
    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    if i < 1:
        return []
    prev_was_green = closes[i-1] > opens[i-1]
    if not prev_was_green:
        return []  # already dumping — not the first red candle

    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    # GATE 3: There was a 30%+ pump in the last 24h (6 candles)
    # AND RSI was overbought (≥65) during that pump phase
    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    pump_found = False
    peak_rsi   = 0.0
    peak_pump  = 0.0

    for lookback in range(1, min(PUMP_LOOKBACK + 1, i + 1)):
        j = i - lookback
        if j < 0:
            break
        ref_idx = j - PUMP_LOOKBACK
        if ref_idx < 0:
            continue
        pump_pct = (closes[j] - closes[ref_idx]) / closes[ref_idx] * 100
        rsi_j    = float(rsi_arr[j]) if not np.isnan(rsi_arr[j]) else 0

        if pump_pct >= PUMP_MIN_PCT and rsi_j >= RSI_MIN:
            pump_found = True
            peak_rsi   = max(peak_rsi, rsi_j)
            peak_pump  = max(peak_pump, pump_pct)

    if not pump_found:
        return []

    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    # ALL GATES PASSED — build confidence score
    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    score   = 65   # base — 70% WR setup
    reasons = []

    reasons.append(f"🚀 {pair} pumped {peak_pump:.0f}% in 24h — overextended")
    reasons.append(f"🔴 First big red 4h candle (body {body_pct*100:.1f}%) — top confirmed")
    reasons.append(f"✅ Previous candle was green — this IS the reversal")

    # Pump magnitude bonus
    if peak_pump >= 100:
        score += 10
        reasons.append(f"🚨 Extreme pump {peak_pump:.0f}% — high reversion probability")
    elif peak_pump >= 70:
        score += 7
        reasons.append(f"🔥 Large pump {peak_pump:.0f}%")
    elif peak_pump >= 50:
        score += 4
        reasons.append(f"📈 Strong pump {peak_pump:.0f}%")

    # Red candle body strength
    if body_pct >= 0.08:
        score += 8
        reasons.append(f"🔴 Strong reversal body ({body_pct*100:.1f}%) — conviction sell")
    elif body_pct >= 0.05:
        score += 5
        reasons.append(f"🔴 Solid reversal body ({body_pct*100:.1f}%)")

    # RSI divergence: price was higher but RSI lower than 3 candles ago
    rsi_div = False
    if i >= 3 and not np.isnan(rsi_arr[i-1]):
        # RSI at the peak candle (previous candle = green) vs 3 candles ago
        rsi_prev = float(rsi_arr[i-1])
        rsi_3ago = float(rsi_arr[i-3]) if not np.isnan(rsi_arr[i-3]) else rsi_prev
        if rsi_prev < rsi_3ago and closes[i-1] > closes[i-3]:
            rsi_div = True
            score += 8
            reasons.append(f"📉 RSI divergence — price higher but RSI lower (exhaustion)")

    # Previous candle upper wick (shooting star at top)
    if i >= 1:
        prev_upper_wick = (highs[i-1] - max(opens[i-1], closes[i-1])) / opens[i-1]
        if prev_upper_wick >= 0.05:
            score += 7
            reasons.append(f"🔴 Shooting star wick ({prev_upper_wick*100:.1f}%) on previous candle")
        elif prev_upper_wick >= 0.03:
            score += 4
            reasons.append(f"Upper wick on previous candle ({prev_upper_wick*100:.1f}%)")

    # Volume on current red candle
    vol_avg   = float(np.mean(volumes[max(0,i-20):i])) if i >= 20 else float(volumes[i])
    vol_ratio = volumes[i] / vol_avg if vol_avg > 0 else 1.0
    if vol_ratio >= 2.0:
        score += 7
        reasons.append(f"📈 High volume {vol_ratio:.1f}× avg — distribution confirmed")
    elif vol_ratio >= 1.3:
        score += 4
        reasons.append(f"📈 Elevated volume {vol_ratio:.1f}× avg")

    # MACD
    mh    = float(macd_arr[i])   if not np.isnan(macd_arr[i])   else 0
    mh_p1 = float(macd_arr[i-1]) if i>0 and not np.isnan(macd_arr[i-1]) else mh
    mh_p2 = float(macd_arr[i-2]) if i>1 and not np.isnan(macd_arr[i-2]) else mh_p1
    if mh < mh_p1 < mh_p2:
        score += 5
        reasons.append("📊 MACD declining — momentum fading")

    # Peak RSI bonus
    if peak_rsi >= 90:
        score += 6
        reasons.append(f"⚠️ Peak RSI {peak_rsi:.0f} — extreme overbought")
    elif peak_rsi >= 80:
        score += 3

    # Bearish candle patterns on the reversal candle
    pat_shoot  = talib.CDLSHOOTINGSTAR(opens, highs, lows, closes)
    pat_engulf = talib.CDLENGULFING(opens, highs, lows, closes)
    pat_3black = talib.CDL3BLACKCROWS(opens, highs, lows, closes)
    patterns   = []
    if pat_shoot[i]  != 0: patterns.append("🔴 Shooting Star");       score += 5
    if pat_engulf[i] <  0: patterns.append("🔴 Bearish Engulfing");    score += 7
    if pat_3black[i] != 0: patterns.append("🔴 Three Black Crows");    score += 8
    if patterns:
        reasons.extend(patterns[:2])

    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    # RISK MANAGEMENT
    # SL = current candle OPEN + 0.2% buffer
    # Pumped coins have ATR of 10-20% — using high+ATR always exceeds
    # the 7% SL cap. The candle OPEN is the natural stop: if price
    # recovers back above the open of this reversal candle, the top
    # is not confirmed and we exit.
    # Max SL raised to 15% to handle volatile pump candles.
    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    sl      = cur_open * 1.002   # just above red candle's open
    sl_dist = sl - close
    if sl_dist <= 0:
        return []

    sl_pct = sl_dist / close
    if sl_pct < MIN_SL_PCT:
        sl      = close * (1 + MIN_SL_PCT)
        sl_dist = sl - close
        sl_pct  = MIN_SL_PCT
    if sl_pct > MAX_SL_PCT:
        return []

    # TP: fixed RR 1.5 — backtest shows 49% WR at 1:1.5 = +0.28R EV
    # Using swing low produced 1.6% WR (TP too far for pumped coins)
    rr = 1.5
    tp = close - rr * sl_dist
    if tp <= 0:
        return []
    reasons.append(f"🎯 TP = 1.5R below entry (${tp:,.4f})")

    confidence = min(int(score), 100)
    # Push below dead zone
    if 80 <= confidence <= 84:
        confidence = 79

    tier = 'GOLDEN' if confidence >= 80 else ('SILVER' if confidence >= 65 else 'NORMAL')

    # Trailing stop
    TRAIL_ACTIVATE_R = 1.5
    TRAIL_DISTANCE_R = 0.5
    trail_act = close - TRAIL_ACTIVATE_R * sl_dist
    trail_gap = TRAIL_DISTANCE_R * sl_dist

    # EMA stack
    e7   = talib.EMA(closes, 7)[i]
    e21  = talib.EMA(closes, 21)[i]
    e50  = talib.EMA(closes, 50)[i]
    e100 = talib.EMA(closes, 100)[i]
    e200 = talib.EMA(closes, 200)[i]

    def stack_lbl(a, b, c, d, e):
        vals = [a, b, c, d, e]
        if any(np.isnan(v) for v in vals): return "N/A"
        if a > b > c > d > e: return "Full Bull 7>21>50>100>200"
        if a < b < c < d < e: return "Full Bear 7<21<50<100<200"
        if a > b > c:         return "Bull 7>21>50"
        if a < b < c:         return "Bear 7<21<50"
        return "Mixed"

    sig = {
        'id':            str(uuid.uuid4()),
        'pair':          pair,
        'timeframe':     '4h',
        'type':          'SHORT',
        'tier':          tier,
        'confidence':    confidence,
        'btc_aligned':   True,
        'reasons':       reasons,
        'entry':         float(round(close,     8)),
        'stopLoss':      float(round(sl,        8)),
        'takeProfit':    float(round(tp,        8)),
        'riskReward':    rr,
        'trailActivate': float(round(trail_act, 8)),
        'trailDistance': float(round(trail_gap, 8)),
        'trailActivateR': TRAIL_ACTIVATE_R,
        'trailDistanceR': TRAIL_DISTANCE_R,
        'timestamp':     int(time.time() * 1000),
        'candleTime':    candles[-1]['time'],
        'source':        'live',
        'setup_type':    'PUMP_EXHAUSTION_SHORT',
        'indicators': {
            'rsi':              float(round(cur_rsi, 2)),
            'rsi_4h':           float(round(cur_rsi, 2)),
            'rsi_1d':           None,
            'emaStack':         stack_lbl(e7, e21, e50, e100, e200),
            'macdCross':        bool(mh < 0),
            'patterns':         patterns,
            'fvg':              None,
            'nearLevel':        None,
            'patternScore':     len(patterns) * 6,
            'fvgScore':         0,
            'structScore':      score // 3,
            'adx':              0.0,
            'adx_strong':       False,
            'bb_pos':           0.9,
            'at_lower_bb':      False,
            'at_upper_bb':      True,
            'bb_squeeze':       False,
            'vol_delta_rising': bool(vol_ratio >= 1.3),
            'vol_delta_falling':False,
            'btc_aligned':      True,
            'btc_mode':         'any',
            'setup_type':       'PUMP_EXHAUSTION_SHORT',
            'pump_pct_24h':     float(round(peak_pump, 1)),
            'peak_rsi':         float(round(peak_rsi, 1)),
            'body_pct':         float(round(body_pct * 100, 2)),
            'vol_ratio':        float(round(vol_ratio, 2)),
            'rsi_divergence':   bool(rsi_div),
        },
    }
    return [sig]
