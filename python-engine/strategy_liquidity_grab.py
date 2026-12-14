"""
strategy_liquidity_grab.py — Liquidity Grab (Stop Hunt) Strategy
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

WHAT IT CATCHES:
  Stop hunts / liquidity sweeps — price briefly wicks below/above a swing
  extreme, triggering stop-losses, then sharply reverses.

  LONG (liquidity sweep of lows):
    Price wicks below the recent swing low (last 20 candles) by 0.3-2%,
    then closes BACK ABOVE the swing low = trapped shorts, longs get filled.

  SHORT (liquidity sweep of highs):
    Price wicks above the recent swing high by 0.3-2%,
    then closes BACK BELOW the swing high = trapped longs, shorts get filled.

ENTRY CONDITIONS (all required):
  LONG:
    1. Current low < 20-bar swing low by 0.3-2% (wick pierces the level)
    2. Current close > swing low (closed back above = reclaim)
    3. Wick size ≥ 0.5% of price (meaningful sweep, not noise)
    4. Volume spike on this candle > 1.5× 20-bar average (stop-hunt volume)
    5. RSI < 45 (oversold confirmation of the sweep)

  SHORT:
    1. Current high > 20-bar swing high by 0.3-2%
    2. Current close < swing high (closed back below)
    3. Wick size ≥ 0.5% of price
    4. Volume spike > 1.5× average
    5. RSI > 55

Timeframe: 4h only. SL: 1× ATR. TP: 2× ATR. Confidence base 65 + bonuses.
ML exempt.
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

LOOKBACK_BARS   = 20
SWEEP_MIN_PCT   = 0.3    # wick must pierce level by at least 0.3%
SWEEP_MAX_PCT   = 2.0    # wick must not pierce more than 2% (too far = breakdown)
WICK_MIN_PCT    = 0.5    # wick size must be ≥ 0.5% of price
VOL_MULT_MIN    = 1.5    # volume must be ≥ 1.5× average
RSI_LONG_MAX    = 45     # RSI < 45 for LONG
RSI_SHORT_MIN   = 55     # RSI > 55 for SHORT
SL_ATR_MULT     = 1.0
TP_ATR_MULT     = 2.0
RR              = 2.0

_last_fire: dict = {}
_COOLDOWN = 14400   # 4h cooldown per pair


def compute_liquidity_grab_signals(
    candles: list,
    pair: str,
    timeframe: str,
    btc_trend_cache: dict = None,
) -> list:
    """
    Liquidity Grab (Stop Hunt) Strategy — fires on 4h wick sweeps.

    Args:
        candles:         OHLCV dict list (needs ≥ 50)
        pair:            e.g. 'SOLUSDT'
        timeframe:       '4h' only
        btc_trend_cache: optional dict with 'bullish', 'adx', 'regime' keys

    Returns:
        List with 0 or 1 signal dict.
    """
    if pair in EXCLUDED or timeframe != '4h':
        return []
    if len(candles) < 50:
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

    rsi_arr = talib.RSI(closes, 14)
    atr_arr = talib.ATR(highs, lows, closes, 14)
    adx_arr = talib.ADX(highs, lows, closes, 14)

    if any(np.isnan(v) for v in [rsi_arr[i], atr_arr[i]]):
        return []

    cur_close = float(closes[i])
    cur_open  = float(opens[i])
    cur_high  = float(highs[i])
    cur_low   = float(lows[i])
    cur_rsi   = float(rsi_arr[i])
    cur_atr   = float(atr_arr[i])
    cur_adx   = float(adx_arr[i]) if not np.isnan(adx_arr[i]) else 20.0

    if cur_close <= 0 or cur_atr / cur_close < 0.001:
        return []

    # Volume ratio
    vol_avg   = float(np.mean(volumes[max(0, i-20):i])) if i >= 20 else float(np.mean(volumes[:i+1]))
    vol_ratio = float(volumes[i]) / vol_avg if vol_avg > 0 else 1.0

    # Swing high/low from last LOOKBACK_BARS (excluding current candle)
    lb_start = max(0, i - LOOKBACK_BARS)
    swing_low  = float(np.min(lows [lb_start:i]))
    swing_high = float(np.max(highs[lb_start:i]))

    # EMA stack
    e7_arr  = talib.EMA(closes, 7)
    e21_arr = talib.EMA(closes, 21)
    e50_arr = talib.EMA(closes, 50)
    stack = 'N/A'
    if not any(np.isnan(v) for v in [e7_arr[i], e21_arr[i], e50_arr[i]]):
        e7_v, e21_v, e50_v = float(e7_arr[i]), float(e21_arr[i]), float(e50_arr[i])
        if e7_v < e21_v < e50_v:   stack = 'Bear 7<21<50'
        elif e7_v > e21_v > e50_v: stack = 'Bull 7>21>50'
        else:                      stack = 'Mixed'

    btc_bullish = True
    if btc_trend_cache:
        btc_bullish = btc_trend_cache.get('bullish', True)

    direction    = None
    sweep_level  = 0.0
    sweep_pct    = 0.0
    wick_size_pct= 0.0

    # ── LONG: wick below swing low, close back above ──────────────────────────
    if cur_low < swing_low and cur_close > swing_low:
        sweep_pct_v = (swing_low - cur_low) / swing_low * 100
        wick_pct_v  = (swing_low - cur_low) / cur_close * 100
        if (SWEEP_MIN_PCT <= sweep_pct_v <= SWEEP_MAX_PCT and
                wick_pct_v >= WICK_MIN_PCT and
                vol_ratio >= VOL_MULT_MIN and
                cur_rsi < RSI_LONG_MAX and
                btc_bullish):
            direction     = 'LONG'
            sweep_level   = swing_low
            sweep_pct     = sweep_pct_v
            wick_size_pct = wick_pct_v

    # ── SHORT: wick above swing high, close back below ────────────────────────
    if direction is None and cur_high > swing_high and cur_close < swing_high:
        sweep_pct_v = (cur_high - swing_high) / swing_high * 100
        wick_pct_v  = (cur_high - swing_high) / cur_close * 100
        if (SWEEP_MIN_PCT <= sweep_pct_v <= SWEEP_MAX_PCT and
                wick_pct_v >= WICK_MIN_PCT and
                vol_ratio >= VOL_MULT_MIN and
                cur_rsi > RSI_SHORT_MIN):
            direction     = 'SHORT'
            sweep_level   = swing_high
            sweep_pct     = sweep_pct_v
            wick_size_pct = wick_pct_v

    if direction is None:
        return []

    # ── Risk management ───────────────────────────────────────────────────────
    if direction == 'LONG':
        entry = cur_close
        sl    = entry - SL_ATR_MULT * cur_atr
        tp    = entry + TP_ATR_MULT * cur_atr
    else:
        entry = cur_close
        sl    = entry + SL_ATR_MULT * cur_atr
        tp    = entry - TP_ATR_MULT * cur_atr

    if tp <= 0 or sl <= 0:
        return []
    sl_dist = abs(entry - sl)
    if sl_dist / entry < 0.003:
        return []

    actual_rr = round(abs(tp - entry) / sl_dist, 2) if sl_dist > 0 else RR

    # ── Confidence scoring ────────────────────────────────────────────────────
    score   = 65
    reasons = []

    reasons.append(
        f"{'🟢' if direction == 'LONG' else '🔴'} Liquidity grab — wick {'below' if direction == 'LONG' else 'above'} "
        f"swing {'low' if direction == 'LONG' else 'high'} by {sweep_pct:.1f}%, "
        f"closed {'above' if direction == 'LONG' else 'below'} = trapped {'shorts' if direction == 'LONG' else 'longs'}"
    )
    reasons.append(f"📊 Volume {vol_ratio:.1f}× avg — stop-hunt volume spike")
    reasons.append(f"RSI {cur_rsi:.0f} {'oversold' if direction == 'LONG' else 'overbought'} at sweep")

    if sweep_pct >= 1.0:
        score += 7
        reasons.append(f"💎 Deep sweep {sweep_pct:.1f}% — high conviction reversal")
    elif sweep_pct >= 0.5:
        score += 4

    if vol_ratio >= 2.5:
        score += 8
        reasons.append(f"📊 High volume {vol_ratio:.1f}× — institutional stop hunt")
    elif vol_ratio >= 2.0:
        score += 5
    elif vol_ratio >= 1.5:
        score += 3

    if wick_size_pct >= 1.0:
        score += 5
        reasons.append(f"🕯️  Strong rejection wick {wick_size_pct:.1f}%")

    if cur_adx < 20:
        score += 4
        reasons.append(f"↔️ ADX {cur_adx:.0f} — ranging market, liquidity grabs work best")

    btc_aligned = (direction == 'SHORT' and not btc_bullish) or \
                  (direction == 'LONG'  and btc_bullish)
    if btc_aligned:
        score += 5
        reasons.append("✅ BTC trend aligned")

    reasons.append(f"🎯 SL 1×ATR | TP 2×ATR | R:R {actual_rr}")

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
        'setup_type':    'LIQUIDITY_GRAB',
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
            'setup_type':       'LIQUIDITY_GRAB',
            'strategy':         'LIQUIDITY_GRAB',
            'ml_score':         0.0,
            'sweep_level':      float(round(sweep_level, 8)),
            'sweep_pct':        float(round(sweep_pct, 2)),
            'wick_size_pct':    float(round(wick_size_pct, 2)),
            'vol_ratio':        float(round(vol_ratio, 2)),
        },
    }]


def clear_cooldowns() -> None:
    """Clear all cooldowns — call on engine restart."""
    _last_fire.clear()
