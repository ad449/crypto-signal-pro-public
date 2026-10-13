"""
strategy_candle_reversal.py — Bullish Candle Reversal in Oversold Zone
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

PROBLEM IT SOLVES:
  RSI reversal strategy misses setups where RSI is 28-45 (oversold but
  not extreme enough). Hammer/Engulfing/Morning Star patterns at these
  levels are powerful reversal signals that get ignored.

RULES:
  1. RSI in oversold/recovering zone: 18-48
  2. RSI was lower recently (confirming a bounce is starting)
  3. Bullish reversal candle pattern on current bar:
       Hammer, Bullish Engulfing, Bullish Harami,
       Morning Star, Piercing Line, Dragonfly Doji,
       Inverted Hammer, 3 White Soldiers
  4. Price above EMA200 × 0.93 (not a crash, structural dip)
  5. Volume >= 0.9× average (candle has substance)

FILTERS:
  - No Full Bear EMA stack allowed (would be a downtrend, not a dip)
    → exception: if pattern is very strong (Morning Star / 3WS)
  - SL: below the pattern low (wick tip) + 0.2% buffer
  - TP: recent swing high or fixed RR (2.0 default)

BEST TIMEFRAMES: 4h, 6h, 1h (higher TF = more reliable)
"""

import uuid, time
import numpy as np
try:
    import talib
except ImportError:
    import talib_shim as talib
from typing import Optional

# ── Parameters ────────────────────────────────────────────────────────────────
# Tightened based on 30-day backtest results:
#   RSI 28-35 = 61.1% WR  ✅  (was 18-48 = 47% WR)
#   PKT 20-23 = 60-63% WR ✅  (your trading window)
#   Bear EMA  = 52% WR    ✅  (bounces in downtrend work better)
RSI_LO          = 28    # raised from 18 (18-28 zone showed 33% WR)
RSI_HI          = 38    # lowered from 48 (35-48 zone showed 45-47% WR)
MIN_RR          = 1.5
MAX_RR          = 4.0
MAX_SL_PCT      = 0.035
MIN_SL_PCT      = 0.010  # was 0.002 — raised to 1.0% to prevent wick stop-outs
TRAIL_ACTIVATE_R = 1.5
TRAIL_DISTANCE_R = 0.5

# PKT time filter — 19:00-23:59 PKT = 14:00-18:59 UTC
# Backtest showed 20:00-23:00 PKT = 60-63% WR vs 24-48% WR at other hours
PKT_GOOD_UTC    = {14, 15, 16, 17, 18}  # 19:00-23:59 PKT
USE_TIME_FILTER = True   # set False to disable for comparison

EXCLUDED = {
    'RLUSDUSDT','USD1USDT','TUSDUSDT','USDPUSDT','SUSDUSDT','DAIUSDT',
    'FDUSDUSDT','BUSDUSDT','EURUSDT','GBPUSDT','PAXGUSDT','XAUTUSDT',
    'UUSDT','AUDUSDT','BRLLUSDT','USDCUSDT','PYUSDUSDT','XUSDUSDT',
}


def compute_candle_reversal(candles: list, pair: str, timeframe: str,
                             btc_mode: str = 'both') -> list:
    """
    Bullish Candle Reversal — fires when a strong bullish pattern
    appears in the RSI oversold zone (18-48).

    Returns list of signal dicts.
    """
    if pair in EXCLUDED or len(candles) < 60:
        return []

    opens   = np.array([c['open']   for c in candles], dtype=np.float64)
    highs   = np.array([c['high']   for c in candles], dtype=np.float64)
    lows    = np.array([c['low']    for c in candles], dtype=np.float64)
    closes  = np.array([c['close']  for c in candles], dtype=np.float64)
    volumes = np.array([c['volume'] for c in candles], dtype=np.float64)

    # Indicators
    rsi     = talib.RSI(closes, 14)
    atr     = talib.ATR(highs, lows, closes, 14)
    ema50   = talib.EMA(closes, 50)
    ema200  = talib.EMA(closes, 200) if len(closes) >= 200 else np.full(len(closes), np.nan)
    ema21   = talib.EMA(closes, 21)
    ema7    = talib.EMA(closes, 7)

    # All bullish candle patterns
    hammer    = talib.CDLHAMMER(opens, highs, lows, closes)
    engulf    = talib.CDLENGULFING(opens, highs, lows, closes)
    harami    = talib.CDLHARAMI(opens, highs, lows, closes)
    harami_c  = talib.CDLHARAMICROSS(opens, highs, lows, closes)
    morning   = talib.CDLMORNINGSTAR(opens, highs, lows, closes, penetration=0)
    morning_d = talib.CDLMORNINGDOJISTAR(opens, highs, lows, closes, penetration=0)
    piercing  = talib.CDLPIERCING(opens, highs, lows, closes)
    dragon    = talib.CDLDRAGONFLYDOJI(opens, highs, lows, closes)
    inv_ham   = talib.CDLINVERTEDHAMMER(opens, highs, lows, closes)
    three_ws  = talib.CDL3WHITESOLDIERS(opens, highs, lows, closes)

    i = len(candles) - 1
    if i < 30:
        return []

    for v in [rsi[i], atr[i], ema50[i]]:
        if np.isnan(v):
            return []

    cur_rsi = float(rsi[i])
    cur_atr = float(atr[i])
    close   = closes[i]
    low     = lows[i]
    e50     = float(ema50[i])
    e200    = float(ema200[i]) if not np.isnan(ema200[i]) else close * 0.8
    e21     = float(ema21[i])  if not np.isnan(ema21[i])  else close
    e7      = float(ema7[i])   if not np.isnan(ema7[i])   else close

    # ── Gate 1: RSI must be in oversold zone (28-38) ─────────────────────────
    if not (RSI_LO <= cur_rsi <= RSI_HI):
        return []

    # ── Gate 1b: PKT time filter (19:00-23:59 PKT = 14:00-18:59 UTC) ────────
    if USE_TIME_FILTER:
        from datetime import datetime, timezone
        candle_utc_h = datetime.fromtimestamp(candles[-1]['time'], tz=timezone.utc).hour
        if candle_utc_h not in PKT_GOOD_UTC:
            return []

    # ── Gate 2: RSI was lower recently (bounce starting, not still falling) ──
    rsi_recent_min = min(
        float(rsi[i-j]) for j in range(1, min(6, i+1))
        if not np.isnan(rsi[i-j])
    ) if i >= 1 else cur_rsi
    if rsi_recent_min > cur_rsi:    # RSI still falling — wait
        return []

    # ── Gate 3: Detect bullish candle patterns ────────────────────────────────
    found_patterns = []
    pattern_score  = 0

    if hammer[i]   != 0: found_patterns.append("🔨 Hammer");          pattern_score += 8
    if engulf[i]   > 0:  found_patterns.append("🟢 Bullish Engulfing"); pattern_score += 12
    if harami[i]   > 0:  found_patterns.append("Bullish Harami");      pattern_score += 7
    if harami_c[i] > 0:  found_patterns.append("Bullish Harami Cross"); pattern_score += 8
    if morning[i]  != 0: found_patterns.append("🌅 Morning Star");      pattern_score += 15
    if morning_d[i]!= 0: found_patterns.append("🌅 Morning Doji Star"); pattern_score += 14
    if piercing[i] != 0: found_patterns.append("Piercing Line");        pattern_score += 9
    if dragon[i]   != 0: found_patterns.append("🐉 Dragonfly Doji");    pattern_score += 10
    if inv_ham[i]  != 0: found_patterns.append("Inverted Hammer");      pattern_score += 7
    if three_ws[i] != 0: found_patterns.append("🕯️ 3 White Soldiers");  pattern_score += 16

    if not found_patterns:
        return []

    is_strong_pattern = pattern_score >= 14   # Morning Star, 3WS, Engulfing

    # ── Gate 4: Price must be above EMA200 × 0.93 (no crashes) ──────────────
    if close < e200 * 0.93:
        return []

    # ── Gate 5: EMA stack — prefer bear/mixed (backtest: Bear=52%, Bull=48%) ─
    # Full Bull EMA in oversold zone with candle pattern = usually still in dip
    # Bear EMA = price recovering from downtrend = stronger reversal signal
    full_bull = e7 > e21 > e50
    if full_bull:
        return []   # Skip Full Bull — 30d backtest showed these are weakest

    # ── Gate 6: Volume ────────────────────────────────────────────────────────
    vol_avg = float(np.mean(volumes[max(0,i-20):i])) if i >= 20 else float(volumes[i])
    if volumes[i] < vol_avg * 0.9:
        return []
    vol_ratio = volumes[i] / max(vol_avg, 1e-10)

    # ── Risk management ───────────────────────────────────────────────────────
    # SL below the pattern's low + buffer
    sl      = low * 0.998
    sl_dist = close - sl
    if sl_dist <= 0:
        return []

    # Enforce minimum SL = 1.5×ATR to avoid wick stop-outs
    min_sl = 1.5 * cur_atr
    if sl_dist < min_sl:
        sl      = close - min_sl
        sl_dist = min_sl

    sl_pct = sl_dist / close
    if sl_pct < MIN_SL_PCT or sl_pct > MAX_SL_PCT:
        return []

    # TP: recent swing high or fixed RR
    recent_high = float(np.max(highs[max(0,i-20):i]))
    if recent_high > close * 1.01:
        rr_natural = (recent_high - close) / sl_dist
        if rr_natural >= MIN_RR:
            tp = recent_high * 0.998
            rr = round(min(rr_natural, MAX_RR), 2)
        else:
            rr = 2.0
            tp = close + rr * sl_dist
    else:
        rr = 2.0
        tp = close + rr * sl_dist

    if rr < MIN_RR or tp <= close:
        return []

    # ── Confidence ────────────────────────────────────────────────────────────
    conf = 60

    # Pattern quality
    conf += min(pattern_score, 20)

    # RSI depth (deeper = stronger reversal potential)
    if cur_rsi <= 25: conf += 8
    elif cur_rsi <= 32: conf += 5
    elif cur_rsi <= 40: conf += 3

    # Volume
    if vol_ratio >= 1.5: conf += 6
    if vol_ratio >= 2.0: conf += 4

    # EMA alignment
    if close > e50:  conf += 5   # already above EMA50 = trend intact
    if close > e200: conf += 4   # above EMA200 = macro structure ok

    # RR quality
    if rr >= 3.0: conf += 5
    elif rr >= 2.0: conf += 3

    # BTC alignment bonus
    if btc_mode == 'long': conf += 8
    elif btc_mode == 'short': conf -= 5   # counter-trend penalty

    conf = min(int(conf), 100)
    tier = 'GOLDEN' if conf >= 82 else 'SILVER'

    # EMA stack label
    e100 = talib.EMA(closes, 100)[i] if not np.isnan(talib.EMA(closes, 100)[i]) else close
    def stack_lbl(a,b,c,d,e):
        if any(np.isnan(v) for v in [a,b,c,d,e]): return 'N/A'
        if a>b>c>d>e: return 'Full Bull 7>21>50>100>200'
        if a<b<c<d<e: return 'Full Bear 7<21<50<100<200'
        if a>b>c: return 'Bull 7>21>50'
        if a<b<c: return 'Bear 7<21<50'
        return 'Mixed'

    reasons = [f'🕯️ Strategy: Candle Reversal (LONG) — {timeframe}']
    for pat in found_patterns[:3]:
        reasons.append(f'→ {pat}')
    reasons.append(f'📊 RSI={cur_rsi:.1f} in oversold zone (bounce confirmed)')
    if vol_ratio >= 1.5:
        reasons.append(f'📈 Volume {vol_ratio:.1f}× avg — strong candle')
    if rr >= 3.0:
        reasons.append(f'💎 Strong R:R 1:{rr}')
    elif rr >= 2.0:
        reasons.append(f'✅ Good R:R 1:{rr}')

    # Dynamic trailing stop — adapts gap to current ATR to avoid wick stop-outs
    from trail_engine import compute_dynamic_trail
    trail = compute_dynamic_trail(candles, close, sl_price, is_long=True,
                                  strategy='CANDLE_REVERSAL')
    trail_act = trail['trailActivate']
    trail_gap = trail['trailDistance']

    sig = {
        'id':            str(uuid.uuid4()),
        'pair':          pair,
        'timeframe':     timeframe,
        'type':          'LONG',
        'tier':          tier,
        'confidence':    conf,
        'btc_aligned':   (btc_mode == 'long'),
        'reasons':       reasons,
        'entry':         float(round(close, 8)),
        'stopLoss':      float(round(sl,    8)),
        'takeProfit':    float(round(tp,    8)),
        'riskReward':    rr,
        'trailActivate': float(round(trail_act, 8)),
        'trailDistance': float(round(trail_gap, 8)),
        'trailActivateR': trail['trailActivateR'],
        'trailDistanceR': trail['trailDistanceR'],
        'timestamp':     int(time.time() * 1000),
        'candleTime':    candles[-1]['time'],
        'source':        'live',
        'setup_type':    'CANDLE_REVERSAL',
        'indicators': {
            'rsi':              float(round(cur_rsi, 2)),
            'rsi_4h':           None,
            'rsi_1d':           None,
            'emaStack':         stack_lbl(e7, e21, e50, e100, e200),
            'macdCross':        False,
            'patterns':         found_patterns,
            'fvg':              None,
            'nearLevel':        None,
            'patternScore':     pattern_score,
            'fvgScore':         0,
            'structScore':      conf // 3,
            'adx':              20.0,
            'adx_strong':       False,
            'bb_pos':           0.2,
            'at_lower_bb':      cur_rsi <= 30,
            'at_upper_bb':      False,
            'bb_squeeze':       False,
            'vol_delta_rising': bool(vol_ratio >= 1.2),
            'vol_delta_falling':False,
            'btc_aligned':      btc_mode == 'long',
            'btc_mode':         btc_mode,
            'strategy':         'CANDLE_REVERSAL',
            'strategy_reason':  (
                f'Candle Reversal LONG — {", ".join(found_patterns[:2])} '
                f'in oversold zone (RSI={cur_rsi:.1f}). '
                f'SL below pattern low ${sl:.4f}. BTC: {btc_mode}.'
            ),
            'vol_ratio':        float(round(vol_ratio, 2)),
            'rsi_bounce':       float(round(cur_rsi - rsi_recent_min, 2)),
        },
    }
    return [sig]
