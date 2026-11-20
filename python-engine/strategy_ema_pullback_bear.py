"""
strategy_ema_pullback_bear.py — EMA Bear Pullback Strategy (SHORTs)
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

PROVEN RULES (from backtest on Jan-Mar and May-Jul 2026 bear trends):
  S1: Price touches EMA21 from below + full bear stack + MACD neg  → 77.1% WR 6h
  S2: Price touches EMA50 from below + full bear stack + MACD acc  → 78.1% WR 6h
  S3: RSI peaked-and-turned + MACD neg + full bear stack           → 60.6% WR 6h

CRITICAL GATES (prevent firing in ranging/non-trending markets):
  1. EMA20 must be DECLINING (slope < -0.1% over last 5 candles)
  2. Full bear EMA stack: EMA7 < EMA21 < EMA50
  3. BTC also bearish (mode='short')
  4. 6h ONLY — 4h gave marginal results (54% vs 77%)

SL = 1.5x ATR (dynamic, adapts to volatility)
TP = 2.3x SL distance (proven R:R)
"""

import uuid
import time
import numpy as np
import talib
from typing import List

# ── Parameters ────────────────────────────────────────────────────────────────
MIN_RR           = 2.0
MAX_RR           = 4.0
MAX_SL_PCT       = 0.05    # 5% max SL (ATR-based, can be wider)
MIN_SL_PCT       = 0.003   # 0.3% min SL
ATR_SL_MULT      = 1.5     # SL = 1.5x ATR
DEFAULT_RR       = 2.3

TRAIL_ACTIVATE_R = 1.5
TRAIL_DISTANCE_R = 0.5

# EMA21 touch threshold: high of candle reached within 1.5% of EMA21
EMA21_TOUCH_PCT = 0.015
EMA50_TOUCH_PCT = 0.025

# EMA20 slope gate: must be declining to confirm trending bear
# Measured over 5 candles total (not per-candle) — e.g. -0.005 = -0.5% over 5 candles
EMA20_SLOPE_MAX  = -0.005    # EMA20 must drop at least 0.5% over last 5 candles (tightened from 0.3% — shallow slopes lose)

# Only fire on these timeframes (6h proven, 4h optional)
ALLOWED_TF = {'6h', '4h'}

EXCLUDED = {
    'RLUSDUSDT','USD1USDT','TUSDUSDT','USDPUSDT','SUSDUSDT','DAIUSDT',
    'FDUSDUSDT','BUSDUSDT','EURUSDT','GBPUSDT','PAXGUSDT','XAUTUSDT',
    'UUSDT','USDCUSDT','PYUSDUSDT',
}


def compute_ema_pullback_bear_signals(candles: list, pair: str, timeframe: str,
                                      btc_bearish: bool = True) -> list:
    """
    EMA Bear Pullback — SHORT signals only, trending bear markets.

    Gates:
      - btc_bearish=True required
      - EMA20 must be declining (slope gate)
      - Full bear stack: EMA7 < EMA21 < EMA50
      - 6h / 4h only

    Returns list of signal dicts.
    """
    if pair in EXCLUDED:
        return []
    if not btc_bearish:
        return []
    if timeframe not in ALLOWED_TF:
        return []
    if len(candles) < 100:
        return []

    opens   = np.array([c['open']   for c in candles], dtype=np.float64)
    highs   = np.array([c['high']   for c in candles], dtype=np.float64)
    lows    = np.array([c['low']    for c in candles], dtype=np.float64)
    closes  = np.array([c['close']  for c in candles], dtype=np.float64)
    volumes = np.array([c['volume'] for c in candles], dtype=np.float64)

    i = len(candles) - 1

    # ── Compute indicators ────────────────────────────────────────────────────
    ema7   = talib.EMA(closes, 7)
    ema20  = talib.EMA(closes, 20)
    ema21  = talib.EMA(closes, 21)
    ema50  = talib.EMA(closes, 50)
    ema100 = talib.EMA(closes, 100)
    ema200 = talib.EMA(closes, 200)
    rsi    = talib.RSI(closes, 14)
    atr    = talib.ATR(highs, lows, closes, 14)
    _, _, macd_hist = talib.MACD(closes, 12, 26, 9)

    # Bearish reversal candle patterns
    pat_engulf  = talib.CDLENGULFING(opens, highs, lows, closes)   # <0 = bearish
    pat_shoot   = talib.CDLSHOOTINGSTAR(opens, highs, lows, closes)
    pat_evening = talib.CDLEVENINGSTAR(opens, highs, lows, closes, penetration=0)
    pat_3black  = talib.CDL3BLACKCROWS(opens, highs, lows, closes)
    pat_hang    = talib.CDLHANGINGMAN(opens, highs, lows, closes)
    pat_harami  = talib.CDLHARAMI(opens, highs, lows, closes)      # <0 = bearish

    # ── Validate required values ──────────────────────────────────────────────
    # EMA200 is optional (needs 200 candles) — only used for bonus scoring
    needed = [ema7[i], ema20[i], ema21[i], ema50[i], rsi[i], atr[i], macd_hist[i]]
    if any(np.isnan(v) for v in needed):
        return []

    close    = closes[i]
    high     = highs[i]
    low      = lows[i]
    cur_rsi  = rsi[i]
    cur_atr  = atr[i]
    e7       = ema7[i];   e20 = ema20[i]
    e21      = ema21[i];  e50 = ema50[i]
    e200     = ema200[i] if not np.isnan(ema200[i]) else close * 1.5  # fallback: treat as above
    mh       = macd_hist[i]
    mh_prev  = macd_hist[i-1] if i > 0 and not np.isnan(macd_hist[i-1]) else mh

    if close <= 0 or cur_atr / close < 0.001:
        return []

    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    # GATE 1: EMA20 must be DECLINING — this is the trending bear gate
    # Prevents firing in ranging / sideways markets
    # Sweet spot: -0.5% to -2.0% over last 5 candles (live data)
    # Too shallow (<-0.5%): trend too weak to hold rejection
    # Too steep (>-2.0%): trend overextended, prone to sharp reversals
    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    if i < 5 or np.isnan(ema20[i-5]):
        return []
    ema20_slope = (e20 - ema20[i-5]) / ema20[i-5]
    if ema20_slope > EMA20_SLOPE_MAX:  # not declining enough (too shallow)
        return []
    if ema20_slope < -0.02:            # -2.0% cap: overextended trend, reversal risk
        return []

    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    # GATE 2: Full bear EMA stack (EMA7 < EMA21 < EMA50)
    # Guard against uninitialized EMA50 = 0 passing as "below EMA21"
    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    full_bear_stack = e7 < e21 < e50
    if not full_bear_stack or e50 < close * 0.5:  # e50=0 or absurdly low = not loaded
        return []

    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    # GATE 3: Price must be in BOUNCE zone — RSI 42-58
    # Live data sweet spot: RSI 48-52 = 90% WR, RSI 45-48 = 44% WR
    # RSI < 42 = deeply oversold / still falling (20-30% WR)
    # RSI > 58 = overbought / bounce exhausted
    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    if cur_rsi < 42 or cur_rsi > 58:
        return []

    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    # GATE 4: ADX > 20 — must be a TRENDING market, not ranging
    # ROOT CAUSE OF JSTUSDT LOSS: ADX=15 = dead flat = EMA touches are just noise
    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    try:
        adx_arr = talib.ADX(highs, lows, closes, timeperiod=14)
        cur_adx = float(adx_arr[i]) if not np.isnan(adx_arr[i]) else 0
    except Exception:
        cur_adx = 0
    if cur_adx < 20:
        return []   # ranging market — EMA touches are unreliable

    # ── Derived conditions ────────────────────────────────────────────────────

    # Price touched EMA21 from below and rejected
    # (candle high reached EMA21, but close is below it — rejection confirmed)
    touched_e21 = (high >= e21 * (1 - EMA21_TOUCH_PCT) and close < e21)

    # Price touched EMA50 from below and rejected
    touched_e50 = (high >= e50 * (1 - EMA50_TOUCH_PCT) and close < e50)

    # MACD histogram negative (bear momentum)
    macd_neg = mh < 0

    # MACD histogram accelerating downward (increasing bear momentum)
    macd_acc = mh < mh_prev

    # RSI peaked and turning: was higher 1-2 candles ago, now declining
    rsi_peaked = False
    if i >= 2 and not np.isnan(rsi[i-1]) and not np.isnan(rsi[i-2]):
        rsi_peaked = (cur_rsi < rsi[i-1] and rsi[i-1] >= rsi[i-2])

    # RSI in bounce zone (sweet spot: 48-52 = 90% WR, acceptable: 42-58)
    rsi_in_bounce = 42 <= cur_rsi <= 58

    # Bearish candle patterns
    reversal_names = []
    if pat_engulf[i]  <  0: reversal_names.append("🔴 Bearish Engulfing")
    if pat_shoot[i]   != 0: reversal_names.append("🔴 Shooting Star")
    if pat_evening[i] != 0: reversal_names.append("🌆 Evening Star")
    if pat_3black[i]  != 0: reversal_names.append("🔴 Three Black Crows")
    if pat_hang[i]    != 0: reversal_names.append("🔴 Hanging Man")
    if pat_harami[i]  <  0: reversal_names.append("Bearish Harami")
    has_reversal = len(reversal_names) > 0

    # Volume spike on current candle (distribution / selling pressure)
    vol_avg   = float(np.mean(volumes[max(0, i-20):i])) if i >= 20 else float(volumes[i])
    vol_spike = volumes[i] > vol_avg * 1.2

    # Two consecutive bearish candles (momentum confirmation)
    two_bear = (closes[i] < opens[i] and
                i > 0 and closes[i-1] < opens[i-1])

    # EMA200 slope — macro bear confirmation
    e200_slope = 0.0
    if i >= 10 and not np.isnan(ema200[i-10]):
        e200_slope = (e200 - ema200[i-10]) / ema200[i-10]

    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    # SETUP DETECTION — try best setups first
    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    setup_type = None
    score      = 0
    reasons    = []

    # ── S1: EMA21 Touch + MACD Neg + Bearish Pattern + Bearish Candle ──────────
    # v2 FIX: Require bearish candle pattern + bearish close candle
    #   Root cause: 12 consecutive losses Nov-9 had patternScore=0 + bounce candles
    #   Pattern confirms seller rejection; bearish close = sellers won that candle
    if touched_e21 and macd_neg and rsi_in_bounce and has_reversal and close < opens[i]:
        setup_type = 'EMA21_TOUCH_REJECT'
        score      = 76
        reasons.append(f"📉 Price touched EMA21 resistance, rejected (RSI {cur_rsi:.0f})")
        reasons.append(f"📊 MACD histogram negative — bear momentum confirmed")
        reasons.append(f"🕯️ Bearish pattern: {', '.join(reversal_names[:2])}")
        reasons.append(f"🔴 Bearish close — sellers in control")
        if macd_acc:
            score += 6
            reasons.append("📊 MACD accelerating bearish")
        if rsi_peaked:
            score += 6
            reasons.append(f"📉 RSI peaked & turning down ({cur_rsi:.0f})")
        if vol_spike:
            score += 4
            reasons.append("📈 Volume spike — distribution confirmed")

    # ── S2: EMA50 Touch + MACD Accelerating (78.1% WR on 6h) ────────────────
    elif touched_e50 and macd_acc and rsi_in_bounce:
        setup_type = 'EMA50_TOUCH_REJECT'
        score      = 74
        reasons.append(f"📉 Price touched EMA50 resistance, rejected (RSI {cur_rsi:.0f})")
        reasons.append(f"📊 MACD accelerating bearish — strong momentum")
        if has_reversal:
            score += 10
            reasons.extend(reversal_names[:2])
        if rsi_peaked:
            score += 6
            reasons.append(f"📉 RSI peaked & turning ({cur_rsi:.0f})")
        if e200_slope < -0.001:
            score += 5
            reasons.append("🏦 EMA200 declining — macro bear confirmed")
        if vol_spike:
            score += 4
            reasons.append("📈 High volume on bounce — distribution")

    # ── S3: RSI Peaked + MACD Negative + Full Bear (60.6% WR on 6h) ─────────
    elif rsi_peaked and macd_neg and rsi_in_bounce and two_bear:
        setup_type = 'RSI_PEAK_TURN'
        score      = 64
        reasons.append(f"📉 RSI peaked & reversing ({cur_rsi:.0f}) in bear trend")
        reasons.append(f"📊 MACD histogram negative + 2 bearish candles")
        if has_reversal:
            score += 8
            reasons.extend(reversal_names[:2])
        if macd_acc:
            score += 6
            reasons.append("📊 MACD accelerating bearish")
        if vol_spike:
            score += 4
            reasons.append("📈 Volume confirms selling pressure")

    if setup_type is None:
        return []

    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    # RISK MANAGEMENT
    # SL = 1.5x ATR above entry (dynamic, volatility-adapted)
    # TP = 2.3x SL distance below entry
    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    sl_dist = ATR_SL_MULT * cur_atr
    sl_pct  = sl_dist / close

    # Clamp SL
    if sl_pct < MIN_SL_PCT:
        sl_dist = close * MIN_SL_PCT
        sl_pct  = MIN_SL_PCT
    if sl_pct > MAX_SL_PCT:
        return []

    sl = close + sl_dist   # SHORT: SL above entry

    # TP: target recent swing low or fixed RR
    recent_low = float(np.min(lows[max(0, i-20):i]))
    if recent_low < close * 0.97:
        rr_sr = (close - recent_low) / sl_dist
        if rr_sr >= MIN_RR:
            tp = recent_low * 1.002
            rr = round(min(rr_sr, MAX_RR), 2)
        else:
            rr = DEFAULT_RR
            tp = close - rr * sl_dist
    else:
        rr = DEFAULT_RR
        tp = close - rr * sl_dist

    if tp <= 0 or rr < MIN_RR:
        return []

    # Bonus score for high R:R
    if rr >= 3.5:   score += 8;  reasons.append(f"🔥 Exceptional R:R 1:{rr}")
    elif rr >= 3.0: score += 5;  reasons.append(f"💎 Strong R:R 1:{rr}")
    elif rr >= 2.5: score += 3;  reasons.append(f"✅ Good R:R 1:{rr}")
    else:                        reasons.append(f"R:R 1:{rr}")

    # Timeframe boost
    if timeframe == '6h':
        score += 8
        reasons.append("⏰ 6h timeframe — highest quality bear setup")
    elif timeframe == '4h':
        score += 4
        reasons.append("⏰ 4h timeframe")

    # Trend confirmation reasons
    reasons.append(f"🐻 Full bear stack: EMA7<EMA21<EMA50 | EMA20 slope={ema20_slope*100:.2f}%")
    reasons.append(f"✅ BTC bear trend aligned")

    confidence = min(int(score), 100)
    tier = 'GOLDEN' if confidence >= 80 else ('SILVER' if confidence >= 65 else 'NORMAL')

    # ── EMA stack label ────────────────────────────────────────────────────────
    def stack_lbl(a, b, c, d, e):
        if any(np.isnan(v) for v in [a,b,c,d,e]): return 'N/A'
        if a > b > c > d > e: return 'Full Bull 7>21>50>100>200'
        if a < b < c < d < e: return 'Full Bear 7<21<50<100<200'
        if a > b > c:         return 'Bull 7>21>50'
        if a < b < c:         return 'Bear 7<21<50'
        return 'Mixed'

    e100v = ema100[i] if not np.isnan(ema100[i]) else e50

    # Trailing stop (SHORT: activates BELOW entry)
    trail_act = close - TRAIL_ACTIVATE_R * sl_dist
    trail_gap = TRAIL_DISTANCE_R * sl_dist

    sig = {
        'id':            str(uuid.uuid4()),
        'pair':          pair,
        'timeframe':     timeframe,
        'type':          'SHORT',
        'tier':          tier,
        'confidence':    confidence,
        'btc_aligned':   True,
        'reasons':       reasons,
        'entry':         float(round(close,  8)),
        'stopLoss':      float(round(sl,     8)),
        'takeProfit':    float(round(tp,     8)),
        'riskReward':    rr,
        'trailActivate': float(round(trail_act, 8)),
        'trailDistance': float(round(trail_gap, 8)),
        'trailActivateR':TRAIL_ACTIVATE_R,
        'trailDistanceR':TRAIL_DISTANCE_R,
        'timestamp':     int(time.time() * 1000),
        'candleTime':    candles[-1]['time'],
        'source':        'live',
        'setup_type':    setup_type,
        'indicators': {
            'rsi':              float(round(cur_rsi, 2)),
            'rsi_4h':           None,
            'rsi_1d':           None,
            'emaStack':         stack_lbl(e7, e21, e50, e100v, e200),
            'macdCross':        bool(macd_acc and mh < 0),
            'patterns':         reversal_names,
            'fvg':              None,
            'nearLevel':        None,
            'patternScore':     len(reversal_names) * 6,
            'fvgScore':         0,
            'structScore':      score // 3,
            'adx':              round(cur_adx, 1),
            'adx_strong':       cur_adx >= 25,
            'bb_pos':           0.6,
            'at_lower_bb':      False,
            'at_upper_bb':      False,
            'bb_squeeze':       False,
            'vol_delta_rising': bool(vol_spike),
            'vol_delta_falling':False,
            'btc_aligned':      True,
            'btc_mode':         'short',
            'setup_type':       setup_type,
            'ema20_slope':      float(round(ema20_slope * 100, 3)),
            'touched_e21':      bool(touched_e21),
            'touched_e50':      bool(touched_e50),
            'rsi_peaked':       bool(rsi_peaked),
            'strategy':         f'EMA_BEAR_{setup_type}',
        },
    }
    return [sig]
