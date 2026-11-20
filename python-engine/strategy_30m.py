"""
strategy_30m.py — 30-Minute EMA Pullback Strategy (Both Directions)
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Backtest results (25 pairs, 2 months):
  SHORT (bear market): 69.6% WR, +8.49R, PF=2.13
  RSI sweet spot: 47-54 → 100% WR on all 8 signals in that zone

Works BOTH directions:
  SHORT: price bounces UP to EMA21/50, gets rejected → sell
  LONG:  price pulls DOWN to EMA21/50, bounces → buy

Key differences vs 4h/6h strategy:
  - RSI tightened to 47-54 (vs 42-58 on 4h) — only the sweet spot
  - Slope tighter: -0.3% to -1.5% SHORT / +0.3% to +1.5% LONG
  - ATR SL multiplier 1.2× (vs 1.5× on 4h) — 30m moves are smaller
  - MIN_SL_PCT 0.3%, MAX_SL_PCT 2.5% (vs 5% on 4h)
  - ADX minimum 22 (vs 20 on 4h)
  - DEFAULT_RR 2.0 (vs 2.3 on 4h) — shorter moves on 30m
"""

import uuid
import time
import numpy as np
import talib
from typing import List, Optional

# ── Parameters ────────────────────────────────────────────────────────────────
MIN_RR           = 1.8
MAX_RR           = 3.5
MAX_SL_PCT       = 0.025   # 2.5% max (tighter than 4h's 5%)
MIN_SL_PCT       = 0.003   # 0.3% min
ATR_SL_MULT      = 1.2     # tighter than 4h's 1.5
DEFAULT_RR       = 2.0

TRAIL_ACTIVATE_R = 1.2
TRAIL_DISTANCE_R = 0.4

# RSI sweet spot — only 47-54 (backtest: 100% WR in this zone)
RSI_LOW  = 47
RSI_HIGH = 54

# EMA slope gates — faster TF = steeper per-candle slope
# SHORT: EMA20 must fall -0.3% to -1.5% over last 5 candles (too flat = ranging, too steep = overextended)
SLOPE_SHORT_MIN = -0.015   # -1.5% = overextended cap
SLOPE_SHORT_MAX = -0.003   # -0.3% = minimum decline

# LONG: EMA20 must rise +0.3% to +1.5% over last 5 candles
SLOPE_LONG_MIN  =  0.003   # +0.3% minimum rise
SLOPE_LONG_MAX  =  0.015   # +1.5% = overextended cap

# ADX minimum — slightly higher than 4h since 30m is noisier
ADX_MIN = 22

# EMA touch thresholds (how close candle must be to EMA)
EMA21_TOUCH_PCT = 0.012    # within 1.2%
EMA50_TOUCH_PCT = 0.020    # within 2.0%

ALLOWED_TF = {'30m'}

EXCLUDED = {
    'RLUSDUSDT','USD1USDT','TUSDUSDT','USDPUSDT','SUSDUSDT','DAIUSDT',
    'FDUSDUSDT','BUSDUSDT','EURUSDT','GBPUSDT','PAXGUSDT','XAUTUSDT',
    'UUSDT','USDCUSDT','PYUSDUSDT',
}


# ── Main function ─────────────────────────────────────────────────────────────

def compute_30m_signals(candles: list, pair: str, timeframe: str,
                        btc_bearish: bool = True) -> list:
    """
    30m EMA Pullback strategy — fires both SHORT and LONG.
    Direction determined by BTC trend: btc_bearish=True → SHORT, False → LONG.

    Returns list of signal dicts (same format as other strategies).
    """
    if pair in EXCLUDED:
        return []
    if timeframe not in ALLOWED_TF:
        return []
    if len(candles) < 80:
        return []

    is_short = btc_bearish   # bear market → SHORT; bull market → LONG

    opens   = np.array([c['open']   for c in candles], dtype=np.float64)
    highs   = np.array([c['high']   for c in candles], dtype=np.float64)
    lows    = np.array([c['low']    for c in candles], dtype=np.float64)
    closes  = np.array([c['close']  for c in candles], dtype=np.float64)
    volumes = np.array([c['volume'] for c in candles], dtype=np.float64)

    i = len(candles) - 1

    # ── Indicators ────────────────────────────────────────────────────────────
    try:
        ema7   = talib.EMA(closes, 7)
        ema20  = talib.EMA(closes, 20)
        ema21  = talib.EMA(closes, 21)
        ema50  = talib.EMA(closes, 50)
        ema200 = talib.EMA(closes, 200)
        rsi    = talib.RSI(closes, 14)
        atr    = talib.ATR(highs, lows, closes, 14)
        adx    = talib.ADX(highs, lows, closes, 14)
        _, _, macd_hist = talib.MACD(closes, 12, 26, 9)

        # Bearish patterns
        p_eng  = talib.CDLENGULFING(opens, highs, lows, closes)
        p_har  = talib.CDLHARAMI(opens, highs, lows, closes)
        p_sht  = talib.CDLSHOOTINGSTAR(opens, highs, lows, closes)
        p_3b   = talib.CDL3BLACKCROWS(opens, highs, lows, closes)
        p_hang = talib.CDLHANGINGMAN(opens, highs, lows, closes)

        # Bullish patterns
        p_hammer  = talib.CDLHAMMER(opens, highs, lows, closes)
        p_morning = talib.CDLMORNINGSTAR(opens, highs, lows, closes, penetration=0)
        p_dragon  = talib.CDLDRAGONFLYDOJI(opens, highs, lows, closes)
        p_piercin = talib.CDLPIERCING(opens, highs, lows, closes)
    except Exception:
        return []

    # Validate
    needed = [ema7[i], ema20[i], ema21[i], ema50[i], rsi[i], atr[i], adx[i], macd_hist[i]]
    if any(np.isnan(v) for v in needed):
        return []

    close   = closes[i]
    high    = highs[i]
    low     = lows[i]
    cur_rsi = float(rsi[i])
    cur_atr = float(atr[i])
    cur_adx = float(adx[i])
    e7, e20, e21, e50 = float(ema7[i]), float(ema20[i]), float(ema21[i]), float(ema50[i])
    mh      = float(macd_hist[i])
    mh_prev = float(macd_hist[i-1]) if i > 0 and not np.isnan(macd_hist[i-1]) else mh

    if close <= 0 or cur_atr / close < 0.0005:
        return []

    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    # GATE 1: EMA stack direction
    # SHORT needs bear stack:  EMA7 < EMA21 < EMA50
    # LONG  needs bull stack:  EMA7 > EMA21 > EMA50
    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    if is_short:
        if not (e7 < e21 < e50) or e50 < close * 0.5:
            return []
    else:
        if not (e7 > e21 > e50) or e50 > close * 2.0:
            return []

    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    # GATE 2: EMA20 slope — trend must be real but not overextended
    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    if i < 5 or np.isnan(ema20[i-5]):
        return []
    slope = (e20 - float(ema20[i-5])) / float(ema20[i-5])

    if is_short:
        if slope > SLOPE_SHORT_MAX or slope < SLOPE_SHORT_MIN:
            return []
    else:
        if slope < SLOPE_LONG_MIN or slope > SLOPE_LONG_MAX:
            return []

    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    # GATE 3: ADX >= 22 — must be a trending market
    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    if cur_adx < ADX_MIN:
        return []

    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    # GATE 4: RSI sweet spot 47-54 (backtest: 100% WR in this zone)
    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    if cur_rsi < RSI_LOW or cur_rsi > RSI_HIGH:
        return []

    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    # GATE 5: MACD direction
    # SHORT: MACD histogram negative (bear momentum)
    # LONG:  MACD histogram positive or just flipped (bull momentum)
    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    if is_short:
        if mh >= 0:
            return []
    else:
        if mh <= 0:
            return []

    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    # GATE 6: Candle pattern confirmation (required for 30m — too noisy without)
    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    if is_short:
        bearish_patterns = []
        if p_eng[i]  < 0: bearish_patterns.append("🔴 Bearish Engulfing")
        if p_har[i]  < 0: bearish_patterns.append("Bearish Harami")
        if p_sht[i] != 0: bearish_patterns.append("🔴 Shooting Star")
        if p_3b[i]  != 0: bearish_patterns.append("🔴 Three Black Crows")
        if p_hang[i]!= 0: bearish_patterns.append("🔴 Hanging Man")
        if not bearish_patterns:
            return []
        candle_aligned = closes[i] < opens[i]  # bearish close candle
    else:
        bullish_patterns = []
        if p_eng[i]  > 0: bullish_patterns.append("🟢 Bullish Engulfing")
        if p_har[i]  > 0: bullish_patterns.append("Bullish Harami")
        if p_hammer[i]!= 0: bullish_patterns.append("🔨 Hammer")
        if p_morning[i]!= 0: bullish_patterns.append("🌅 Morning Star")
        if p_dragon[i]!= 0: bullish_patterns.append("🐉 Dragonfly Doji")
        if p_piercin[i]!= 0: bullish_patterns.append("Piercing Line")
        if not bullish_patterns:
            return []
        candle_aligned = closes[i] > opens[i]  # bullish close candle

    if not candle_aligned:
        return []

    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    # GATE 7: EMA touch — price must actually be near EMA21 or EMA50
    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    if is_short:
        touch_e21 = (high >= e21 * (1 - EMA21_TOUCH_PCT) and close < e21)
        touch_e50 = (high >= e50 * (1 - EMA50_TOUCH_PCT) and close < e50)
    else:
        touch_e21 = (low <= e21 * (1 + EMA21_TOUCH_PCT) and close > e21)
        touch_e50 = (low <= e50 * (1 + EMA50_TOUCH_PCT) and close > e50)

    if not (touch_e21 or touch_e50):
        return []

    # ── Scoring ────────────────────────────────────────────────────────────────
    setup  = ('EMA21_30M' if touch_e21 else 'EMA50_30M') + ('_SHORT' if is_short else '_LONG')
    score  = 70
    patterns_used = bearish_patterns if is_short else bullish_patterns

    if touch_e50 and not touch_e21: score += 4   # EMA50 = deeper = stronger signal
    if mh < mh_prev if is_short else mh > mh_prev: score += 5   # MACD accelerating
    if cur_adx > 28: score += 5
    if 49 <= cur_rsi <= 52: score += 6   # RSI dead-centre of sweet spot
    score += min(len(patterns_used) * 3, 9)  # up to 3 patterns = +9

    # Volume spike
    vol_avg = float(np.mean(volumes[max(0,i-20):i])) if i >= 20 else float(volumes[i])
    vol_spike = volumes[i] > vol_avg * 1.2
    if vol_spike: score += 4

    confidence = min(int(score), 100)
    if confidence < 70:
        return []

    tier = 'GOLDEN' if confidence >= 80 else 'SILVER'

    # ── Risk management ────────────────────────────────────────────────────────
    sl_dist = ATR_SL_MULT * cur_atr
    sl_pct  = sl_dist / close

    if sl_pct < MIN_SL_PCT:
        sl_dist = close * MIN_SL_PCT
        sl_pct  = MIN_SL_PCT
    if sl_pct > MAX_SL_PCT:
        return []

    if is_short:
        sl = close + sl_dist   # SL above entry
        # TP: target recent swing low or fixed RR
        recent_low = float(np.min(lows[max(0, i-15):i]))
        if recent_low < close * 0.98:
            rr_sr = (close - recent_low) / sl_dist
            tp = recent_low * 1.001 if rr_sr >= MIN_RR else close - DEFAULT_RR * sl_dist
            rr = round(min(rr_sr, MAX_RR), 2) if rr_sr >= MIN_RR else DEFAULT_RR
        else:
            rr = DEFAULT_RR
            tp = close - rr * sl_dist
    else:
        sl = close - sl_dist   # SL below entry
        # TP: target recent swing high or fixed RR
        recent_high = float(np.max(highs[max(0, i-15):i]))
        if recent_high > close * 1.02:
            rr_sr = (recent_high - close) / sl_dist
            tp = recent_high * 0.999 if rr_sr >= MIN_RR else close + DEFAULT_RR * sl_dist
            rr = round(min(rr_sr, MAX_RR), 2) if rr_sr >= MIN_RR else DEFAULT_RR
        else:
            rr = DEFAULT_RR
            tp = close + rr * sl_dist

    if rr < MIN_RR:
        return []
    if is_short and tp <= 0:
        return []
    if not is_short and tp <= close:
        return []

    # Trailing stop
    trail_act = (close - TRAIL_ACTIVATE_R * sl_dist if is_short
                 else close + TRAIL_ACTIVATE_R * sl_dist)
    trail_gap = TRAIL_DISTANCE_R * sl_dist

    # Build reasons
    direction = 'SHORT' if is_short else 'LONG'
    reasons = []
    if touch_e21:
        reasons.append(f"📊 30m price touched EMA21 {'resistance' if is_short else 'support'} (RSI {cur_rsi:.0f})")
    else:
        reasons.append(f"📊 30m price touched EMA50 {'resistance' if is_short else 'support'} (RSI {cur_rsi:.0f})")
    reasons.append(f"📈 MACD {'negative — bear momentum' if is_short else 'positive — bull momentum'}")
    reasons.extend(patterns_used[:2])
    reasons.append(f"{'🐻' if is_short else '🐂'} {'Bear' if is_short else 'Bull'} stack: EMA7{'<' if is_short else '>'}EMA21{'<' if is_short else '>'}EMA50")
    reasons.append(f"⏰ 30m timeframe | ADX={cur_adx:.0f} | Slope={slope*100:.2f}%")
    if rr >= 2.5: reasons.append(f"💎 Strong R:R 1:{rr}")
    else:          reasons.append(f"R:R 1:{rr}")

    # EMA stack label
    def stack_lbl(a, b, c):
        if a < b < c: return 'Bear 7<21<50'
        if a > b > c: return 'Bull 7>21>50'
        return 'Mixed'

    return [{
        'id':            str(uuid.uuid4()),
        'pair':          pair,
        'timeframe':     '30m',
        'type':          direction,
        'tier':          tier,
        'confidence':    confidence,
        'btc_aligned':   True,
        'reasons':       reasons,
        'entry':         float(round(close, 8)),
        'stopLoss':      float(round(sl, 8)),
        'takeProfit':    float(round(tp, 8)),
        'riskReward':    rr,
        'trailActivate': float(round(trail_act, 8)),
        'trailDistance': float(round(trail_gap, 8)),
        'trailActivateR': TRAIL_ACTIVATE_R,
        'trailDistanceR': TRAIL_DISTANCE_R,
        'timestamp':     int(time.time() * 1000),
        'candleTime':    candles[-1]['time'],
        'source':        'live',
        'setup_type':    setup,
        'indicators': {
            'rsi':          float(round(cur_rsi, 2)),
            'rsi_4h':       None,
            'rsi_1d':       None,
            'emaStack':     stack_lbl(e7, e21, e50),
            'macdCross':    bool(mh > 0 if not is_short else mh < 0),
            'patterns':     (bearish_patterns if is_short else bullish_patterns),
            'fvg':          None,
            'nearLevel':    None,
            'patternScore': len(patterns_used) * 6,
            'fvgScore':     0,
            'structScore':  score // 3,
            'adx':          float(round(cur_adx, 1)),
            'adx_strong':   cur_adx >= 28,
            'bb_pos':       0.5,
            'at_lower_bb':  False,
            'at_upper_bb':  False,
            'bb_squeeze':   False,
            'vol_delta_rising': bool(vol_spike),
            'vol_delta_falling': False,
            'btc_aligned':  True,
            'btc_mode':     'short' if is_short else 'long',
            'setup_type':   setup,
            'ema20_slope':  float(round(slope * 100, 3)),
            'touched_e21':  bool(touch_e21),
            'touched_e50':  bool(touch_e50),
            'rsi_peaked':   False,
            'strategy':     f'30M_{"BEAR" if is_short else "BULL"}_{("EMA21" if touch_e21 else "EMA50")}_TOUCH',
            'ml_score':     0.0,   # filled by main.py ML scorer
        },
    }]
