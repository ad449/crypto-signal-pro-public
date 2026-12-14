"""
strategy_ema_crossover.py — EMA Crossover Strategy
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

WHAT IT CATCHES:
  EMA9/21 crossover with trend context filter — catches fresh trend continuation entries.

  LONG:  EMA9 crosses above EMA21 AND price is above EMA50 (uptrend context)
         The crossover fires within last 2 candles (fresh signal only).

  SHORT: EMA9 crosses below EMA21 AND price is below EMA50 (downtrend context)

ENTRY CONDITIONS (all required):
  LONG:
    1. EMA9 crossed above EMA21 within the last 2 candles (prev: EMA9 < EMA21, now: EMA9 > EMA21)
    2. Price (close) above EMA50
    3. Volume on crossover candle > 1.2× 20-bar average
    4. RSI between 45-65 (not overbought, not oversold — trend continuation zone)
    5. ADX > 20 (some trend present — not pure sideways)

  SHORT:
    1. EMA9 crossed below EMA21 within last 2 candles
    2. Price below EMA50
    3. Volume > 1.2× average
    4. RSI between 35-55
    5. ADX > 20

SL: below/above EMA50. TP: 2× SL distance. Confidence base 65 + bonuses.
Timeframe: 4h only. ML exempt.
"""

import uuid
import time
import numpy as np
import talib

EXCLUDED = {
    'RLUSDUSDT','USD1USDT','TUSDUSDT','USDPUSDT','SUSDUSDT','DAIUSDT',
    'FDUSDUSDT','BUSDUSDT','EURUSDT','GBPUSDT','PAXGUSDT','XAUTUSDT',
    'UUSDT','AUDUSDT','BRLLUSDT','USDCUSDT','PYUSDUSDT','XUSDUSDT',
}

VOL_MULT_MIN    = 1.2
ADX_MIN         = 20
RSI_LONG_MIN    = 45
RSI_LONG_MAX    = 65
RSI_SHORT_MIN   = 35
RSI_SHORT_MAX   = 55
CROSSOVER_BARS  = 2    # crossover must be within last 2 candles

_last_fire: dict = {}
_COOLDOWN = 14400   # 4h cooldown per pair


def compute_ema_crossover_signals(
    candles: list,
    pair: str,
    timeframe: str,
    btc_trend_cache: dict = None,
) -> list:
    """
    EMA Crossover Strategy — fires on 4h EMA9/21 crossover with EMA50 filter.

    Args:
        candles:         OHLCV dict list (needs ≥ 60)
        pair:            e.g. 'SOLUSDT'
        timeframe:       '4h' only
        btc_trend_cache: optional dict with 'bullish', 'adx', 'regime' keys

    Returns:
        List with 0 or 1 signal dict.
    """
    if pair in EXCLUDED or timeframe != '4h':
        return []
    if len(candles) < 60:
        return []

    # Cooldown
    ck  = f"{pair}_{timeframe}"
    now = time.time()
    if now - _last_fire.get(ck, 0) < _COOLDOWN:
        return []

    opens   = np.array([c['open']   for c in candles], dtype=np.float64)
    highs   = np.array([c['high']   for c in candles], dtype=np.float64)
    lows    = np.array([c['low']    for c in candles], dtype=np.float64)
    closes  = np.array([c['close']  for c in candles], dtype=np.float64)
    volumes = np.array([c['volume'] for c in candles], dtype=np.float64)

    i = len(candles) - 1

    rsi_arr  = talib.RSI(closes, 14)
    atr_arr  = talib.ATR(highs, lows, closes, 14)
    adx_arr  = talib.ADX(highs, lows, closes, 14)
    ema9_arr = talib.EMA(closes, 9)
    ema21_arr= talib.EMA(closes, 21)
    ema50_arr= talib.EMA(closes, 50)

    if any(np.isnan(v) for v in [rsi_arr[i], atr_arr[i], ema9_arr[i], ema21_arr[i], ema50_arr[i]]):
        return []
    if i < CROSSOVER_BARS + 1:
        return []

    cur_close = float(closes[i])
    cur_rsi   = float(rsi_arr[i])
    cur_atr   = float(atr_arr[i])
    cur_adx   = float(adx_arr[i]) if not np.isnan(adx_arr[i]) else 0.0
    ema9      = float(ema9_arr[i])
    ema21     = float(ema21_arr[i])
    ema50     = float(ema50_arr[i])

    if cur_close <= 0 or cur_atr / cur_close < 0.001:
        return []

    # ADX gate: some trend required
    if cur_adx < ADX_MIN:
        return []

    # Volume ratio
    vol_avg   = float(np.mean(volumes[max(0, i-20):i])) if i >= 20 else float(np.mean(volumes[:i+1]))

    # Detect crossover within last CROSSOVER_BARS
    direction = None
    xo_candle_idx = -1

    for lookback in range(0, CROSSOVER_BARS + 1):
        ci = i - lookback
        pi = ci - 1
        if pi < 0:
            break
        if np.isnan(ema9_arr[ci]) or np.isnan(ema21_arr[ci]):
            continue
        if np.isnan(ema9_arr[pi]) or np.isnan(ema21_arr[pi]):
            continue
        # Bullish crossover: was below, now above
        if float(ema9_arr[pi]) < float(ema21_arr[pi]) and float(ema9_arr[ci]) >= float(ema21_arr[ci]):
            direction = 'LONG'
            xo_candle_idx = ci
            break
        # Bearish crossover: was above, now below
        if float(ema9_arr[pi]) > float(ema21_arr[pi]) and float(ema9_arr[ci]) <= float(ema21_arr[ci]):
            direction = 'SHORT'
            xo_candle_idx = ci
            break

    if direction is None:
        return []

    btc_bullish = True
    if btc_trend_cache:
        btc_bullish = btc_trend_cache.get('bullish', True)

    # EMA50 context filter
    if direction == 'LONG'  and cur_close < ema50:
        return []   # price must be above EMA50 for LONG
    if direction == 'SHORT' and cur_close > ema50:
        return []   # price must be below EMA50 for SHORT

    # BTC alignment gate for LONG
    if direction == 'LONG' and not btc_bullish:
        return []

    # Volume gate on crossover candle
    xo_vol = float(volumes[xo_candle_idx])
    if xo_vol < vol_avg * VOL_MULT_MIN:
        return []

    # RSI gate
    if direction == 'LONG':
        if not (RSI_LONG_MIN <= cur_rsi <= RSI_LONG_MAX):
            return []
    else:
        if not (RSI_SHORT_MIN <= cur_rsi <= RSI_SHORT_MAX):
            return []

    vol_ratio = xo_vol / vol_avg if vol_avg > 0 else 1.0

    # EMA stack label
    if ema9 < ema21 < ema50:   stack = 'Bear 7<21<50'
    elif ema9 > ema21 > ema50: stack = 'Bull 7>21>50'
    else:                      stack = 'Mixed'

    # ── Risk management ───────────────────────────────────────────────────────
    # SL: beyond EMA50. TP: 2× SL distance.
    if direction == 'LONG':
        entry  = cur_close
        sl_raw = ema50 - cur_atr * 0.5    # just below EMA50
        sl     = min(sl_raw, entry - cur_atr)   # at least 1× ATR below
        tp     = entry + 2.0 * (entry - sl)
    else:
        entry  = cur_close
        sl_raw = ema50 + cur_atr * 0.5
        sl     = max(sl_raw, entry + cur_atr)
        tp     = entry - 2.0 * (sl - entry)

    if tp <= 0 or sl <= 0:
        return []
    sl_dist = abs(entry - sl)
    if sl_dist / entry < 0.003:
        return []

    actual_rr = round(abs(tp - entry) / sl_dist, 2) if sl_dist > 0 else 2.0

    # ── Confidence scoring ────────────────────────────────────────────────────
    score   = 65
    reasons = []

    reasons.append(
        f"{'🟢' if direction == 'LONG' else '🔴'} EMA9 crossed {'above' if direction == 'LONG' else 'below'} EMA21 "
        f"with price {'above' if direction == 'LONG' else 'below'} EMA50"
    )
    reasons.append(f"📊 Volume {vol_ratio:.1f}× avg on crossover — institutional confirmation")
    reasons.append(f"RSI {cur_rsi:.0f} in trend continuation zone")

    if cur_adx >= 30:
        score += 8
        reasons.append(f"📈 ADX {cur_adx:.0f} — strong trend, crossover reliable")
    elif cur_adx >= 25:
        score += 5
        reasons.append(f"ADX {cur_adx:.0f}")

    if vol_ratio >= 2.0:
        score += 7
        reasons.append(f"💎 High volume {vol_ratio:.1f}× — strong breakout signal")
    elif vol_ratio >= 1.5:
        score += 4

    if xo_candle_idx == i:
        score += 5
        reasons.append("⚡ Fresh crossover on current candle")

    btc_aligned = (direction == 'SHORT' and not btc_bullish) or \
                  (direction == 'LONG'  and btc_bullish)
    if btc_aligned:
        score += 5
        reasons.append("✅ BTC trend aligned")

    reasons.append(f"🎯 SL beyond EMA50 | TP 2×SL | R:R {actual_rr}")

    confidence = min(int(score), 94)
    if 80 <= confidence <= 84:
        confidence = 79
    tier = 'GOLDEN' if confidence >= 80 else ('SILVER' if confidence >= 65 else 'NORMAL')

    trail_act = tp
    trail_gap = 0.5 * sl_dist

    _last_fire[ck] = now

    return [{
        'id':            str(uuid.uuid4()),
        'pair':          pair,
        'timeframe':     timeframe,
        'type':          direction,
        'tier':          tier,
        'confidence':    confidence,
        'btc_aligned':   btc_aligned,
        'reasons':       reasons,
        'entry':         float(round(entry, 8)),
        'stopLoss':      float(round(sl, 8)),
        'takeProfit':    float(round(tp, 8)),
        'riskReward':    actual_rr,
        'trailActivate': float(round(trail_act, 8)),
        'trailDistance': float(round(trail_gap, 8)),
        'trailActivateR': 1.0,
        'trailDistanceR': 0.5,
        'timestamp':     int(now * 1000),
        'candleTime':    candles[-1]['time'],
        'source':        'live',
        'setup_type':    'EMA_CROSSOVER',
        'indicators': {
            'rsi':              float(round(cur_rsi, 2)),
            'rsi_4h':           float(round(cur_rsi, 2)),
            'rsi_1d':           None,
            'emaStack':         stack,
            'macdCross':        False,
            'patterns':         [],
            'fvg':              None,
            'nearLevel':        None,
            'patternScore':     0,
            'fvgScore':         0,
            'structScore':      confidence // 3,
            'adx':              float(round(cur_adx, 1)),
            'adx_strong':       cur_adx >= 25,
            'bb_pos':           0.5,
            'at_lower_bb':      False,
            'at_upper_bb':      False,
            'bb_squeeze':       False,
            'vol_delta_rising': direction == 'LONG',
            'vol_delta_falling':direction == 'SHORT',
            'btc_aligned':      btc_aligned,
            'btc_mode':         'bull' if btc_bullish else 'bear',
            'setup_type':       'EMA_CROSSOVER',
            'strategy':         'EMA_CROSSOVER',
            'ml_score':         0.0,
            'ema9':             float(round(ema9, 8)),
            'ema21':            float(round(ema21, 8)),
            'ema50':            float(round(ema50, 8)),
            'vol_ratio':        float(round(vol_ratio, 2)),
        },
    }]


def clear_cooldowns() -> None:
    """Clear all cooldowns — call on engine restart."""
    _last_fire.clear()
