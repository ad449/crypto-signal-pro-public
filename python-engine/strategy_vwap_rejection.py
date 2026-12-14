"""
strategy_vwap_rejection.py — VWAP Rejection Strategy
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

WHAT IT CATCHES:
  Mean-reversion setup used by institutional traders.
  When price spikes above VWAP then closes back below → SHORT (rejection).
  When price spikes below VWAP then closes back above → LONG (reclaim).

  VWAP (Volume-Weighted Average Price) is the institutional reference price.
  A spike that fails to hold above/below VWAP = trapped traders → reversal.

ENTRY CONDITIONS (all required):
  SHORT:
    1. Candle high spiked ≥ 1.5% above VWAP
    2. Candle closes BELOW VWAP (rejected)
    3. RSI > 55 (slight overbought to confirm rejection)
    4. Volume on this candle > 1.5× 20-bar average (institutional rejection)
    5. ADX < 30 (not in a strong trend — mean reversion needs ranging market)

  LONG:
    1. Candle low spiked ≥ 1.5% below VWAP
    2. Candle closes ABOVE VWAP (reclaimed)
    3. RSI < 45 (slight oversold to confirm reclaim)
    4. Volume > 1.5× average
    5. ADX < 30

VWAP: cumulative (price × volume) / cumulative volume, reset at UTC midnight.
SL: 1× ATR from entry. TP: 2× ATR. Minimum R:R 2.0.
Confidence: base 65 + bonuses. ML exempt (new strategy, accumulating data).
Timeframes: 1h and 4h.
"""

import uuid
import time
import numpy as np
import talib
from datetime import datetime, timezone

EXCLUDED = {
    'RLUSDUSDT','USD1USDT','TUSDUSDT','USDPUSDT','SUSDUSDT','DAIUSDT',
    'FDUSDUSDT','BUSDUSDT','EURUSDT','GBPUSDT','PAXGUSDT','XAUTUSDT',
    'UUSDT','AUDUSDT','BRLLUSDT','USDCUSDT','PYUSDUSDT','XUSDUSDT',
}

SPIKE_MIN_PCT  = 1.5    # spike must be ≥ 1.5% from VWAP
RSI_SHORT_MIN  = 55     # RSI must be ≥ 55 for SHORT
RSI_LONG_MAX   = 45     # RSI must be ≤ 45 for LONG
VOL_MULT_MIN   = 1.5    # volume must be ≥ 1.5× average
ADX_MAX        = 30     # ADX must be < 30 (ranging market)
SL_ATR_MULT    = 1.0    # SL = 1× ATR
TP_ATR_MULT    = 2.0    # TP = 2× ATR
RR             = 2.0

_last_fire: dict = {}
_COOLDOWN = {'1h': 3600, '4h': 14400}


def _compute_session_vwap(candles: list) -> float:
    """
    Compute VWAP from midnight UTC to the current candle.
    Uses (high+low+close)/3 as typical price.
    Resets at UTC midnight each day.
    """
    midnight_ts = None
    # Find the first candle on today's UTC date
    if candles:
        last_time = candles[-1]['time']
        dt = datetime.fromtimestamp(last_time, tz=timezone.utc)
        midnight_dt = dt.replace(hour=0, minute=0, second=0, microsecond=0)
        midnight_ts = int(midnight_dt.timestamp())

    cum_pv = 0.0
    cum_v  = 0.0
    for c in candles:
        if midnight_ts is not None and c['time'] < midnight_ts:
            continue
        tp = (c['high'] + c['low'] + c['close']) / 3.0
        v  = c['volume']
        cum_pv += tp * v
        cum_v  += v

    if cum_v <= 0:
        return 0.0
    return cum_pv / cum_v


def compute_vwap_rejection_signals(
    candles: list,
    pair: str,
    timeframe: str,
    btc_trend_cache: dict = None,
) -> list:
    """
    VWAP Rejection Strategy.

    Args:
        candles:         OHLCV dict list (needs ≥ 50)
        pair:            e.g. 'SOLUSDT'
        timeframe:       '1h' or '4h'
        btc_trend_cache: optional dict with 'bullish', 'adx', 'regime' keys

    Returns:
        List with 0 or 1 signal dict.
    """
    if pair in EXCLUDED or timeframe not in ('1h', '4h'):
        return []
    if len(candles) < 50:
        return []

    # Cooldown
    ck  = f"{pair}_{timeframe}"
    now = time.time()
    if now - _last_fire.get(ck, 0) < _COOLDOWN.get(timeframe, 3600):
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

    # VWAP
    vwap = _compute_session_vwap(candles)
    if vwap <= 0:
        return []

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

    # BTC alignment
    btc_bullish = True
    if btc_trend_cache:
        btc_bullish = btc_trend_cache.get('bullish', True)

    # ── ADX gate: not in a strong trend ──────────────────────────────────────
    if cur_adx >= ADX_MAX:
        return []

    # ── Determine signal direction ────────────────────────────────────────────
    spike_above = (cur_high - vwap) / vwap * 100   # how far high spiked above VWAP
    spike_below = (vwap - cur_low)  / vwap * 100   # how far low spiked below VWAP

    direction = None

    # SHORT: spike above VWAP then closed below
    if spike_above >= SPIKE_MIN_PCT and cur_close < vwap:
        if cur_rsi >= RSI_SHORT_MIN and vol_ratio >= VOL_MULT_MIN:
            direction = 'SHORT'

    # LONG: spike below VWAP then closed above
    if direction is None and spike_below >= SPIKE_MIN_PCT and cur_close > vwap:
        if cur_rsi <= RSI_LONG_MAX and vol_ratio >= VOL_MULT_MIN:
            direction = 'LONG'

    if direction is None:
        return []

    # BTC alignment gate
    if direction == 'LONG' and not btc_bullish:
        return []

    # ── Risk management ───────────────────────────────────────────────────────
    if direction == 'SHORT':
        entry = cur_close
        sl    = entry + SL_ATR_MULT * cur_atr
        tp    = entry - TP_ATR_MULT * cur_atr
        spike_pct = spike_above
    else:
        entry = cur_close
        sl    = entry - SL_ATR_MULT * cur_atr
        tp    = entry + TP_ATR_MULT * cur_atr
        spike_pct = spike_below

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
        f"{'🔴' if direction == 'SHORT' else '🟢'} VWAP {direction} rejection — "
        f"spike {spike_pct:.1f}% {'above' if direction == 'SHORT' else 'below'} VWAP, "
        f"closed {'below' if direction == 'SHORT' else 'above'}"
    )
    reasons.append(f"📊 Volume {vol_ratio:.1f}× avg — institutional participation")
    reasons.append(f"RSI {cur_rsi:.0f} {'overbought rejection' if direction == 'SHORT' else 'oversold reclaim'}")

    if spike_pct >= 3.0:
        score += 10
        reasons.append(f"💎 Strong spike {spike_pct:.1f}% — high conviction rejection")
    elif spike_pct >= 2.0:
        score += 6
        reasons.append(f"📈 Spike {spike_pct:.1f}% — solid rejection")

    if vol_ratio >= 2.5:
        score += 8
        reasons.append(f"📊 High volume {vol_ratio:.1f}× — distribution/accumulation confirmed")
    elif vol_ratio >= 2.0:
        score += 5

    if cur_adx < 20:
        score += 5
        reasons.append(f"↔️ ADX {cur_adx:.0f} — ranging market, mean reversion favoured")

    if direction == 'SHORT' and cur_rsi >= 65:
        score += 5
        reasons.append(f"📉 RSI {cur_rsi:.0f} — overbought")
    elif direction == 'LONG' and cur_rsi <= 35:
        score += 5
        reasons.append(f"📈 RSI {cur_rsi:.0f} — oversold")

    # BTC aligned bonus
    btc_aligned = (direction == 'SHORT' and not btc_bullish) or \
                  (direction == 'LONG'  and btc_bullish)
    if btc_aligned:
        score += 5
        reasons.append("✅ BTC trend aligned")

    if timeframe == '4h':
        score += 4
        reasons.append("⏰ 4h timeframe — higher quality setup")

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
        'setup_type':    'VWAP_REJECTION',
        'indicators': {
            'rsi':              float(round(cur_rsi, 2)),
            'rsi_4h':           None,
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
            'setup_type':       'VWAP_REJECTION',
            'strategy':         'VWAP_REJECTION',
            'ml_score':         0.0,
            'vwap':             float(round(vwap, 8)),
            'spike_pct':        float(round(spike_pct, 2)),
            'vol_ratio':        float(round(vol_ratio, 2)),
        },
    }]


def clear_cooldowns() -> None:
    """Clear all cooldowns — call on engine restart."""
    _last_fire.clear()
