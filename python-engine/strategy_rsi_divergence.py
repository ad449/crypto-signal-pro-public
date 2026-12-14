"""
strategy_rsi_divergence.py — RSI Divergence Strategy
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

WHAT IT CATCHES:
  Classic momentum divergence:
  - Bearish divergence: price makes HIGHER HIGH but RSI makes LOWER HIGH → SHORT
    (momentum weakening even as price rises = reversal likely)
  - Bullish divergence: price makes LOWER LOW but RSI makes HIGHER LOW → LONG
    (momentum strengthening even as price falls = reversal likely)

ENTRY CONDITIONS (all required):
  BEARISH DIVERGENCE (SHORT):
    1. Price: current high > previous swing high (within last 20 candles)
    2. RSI:   current RSI < previous RSI at that swing high (lower RSI = less momentum)
    3. RSI difference ≥ 5 points
    4. Price difference ≥ 1%
    5. Divergence spans ≥ 5 candles
    6. ADX < 35 (divergences fail in strong trends)
    7. Current candle is RED (bearish confirmation)

  BULLISH DIVERGENCE (LONG):
    1. Price: current low < previous swing low
    2. RSI:   current RSI > previous RSI at that swing low (higher RSI = more momentum)
    3. RSI difference ≥ 5 points
    4. Price difference ≥ 1%
    5. Divergence spans ≥ 5 candles
    6. ADX < 35
    7. Current candle is GREEN

Timeframe: 4h only (best signal quality for divergences).
SL: 1× ATR. TP: 2× ATR. Confidence base 65 + bonuses. ML exempt.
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

LOOKBACK_BARS  = 20   # bars to look back for the previous swing
MIN_SPAN_BARS  = 5    # divergence must span at least 5 candles
RSI_DIFF_MIN   = 5.0  # RSI difference must be ≥ 5 points
PRICE_DIFF_MIN = 1.0  # price difference must be ≥ 1%
ADX_MAX        = 35   # ADX must be < 35 (not a strong trend)
SL_ATR_MULT    = 1.0
TP_ATR_MULT    = 2.0
RR             = 2.0

_last_fire: dict = {}
_COOLDOWN = 14400   # 4h cooldown per pair


def _find_swing_high(highs: np.ndarray, rsi: np.ndarray,
                     end_idx: int, lookback: int) -> tuple:
    """
    Find the most recent swing high within lookback bars before end_idx.
    A swing high is a local peak: high[i] > high[i-1] and high[i] > high[i+1].
    Returns (bar_index, price_high, rsi_at_high).
    """
    best_idx   = -1
    best_high  = -np.inf
    best_rsi   = 0.0

    start = max(1, end_idx - lookback)
    for idx in range(start, end_idx - 1):
        if highs[idx] > highs[idx - 1] and highs[idx] > highs[idx + 1]:
            if highs[idx] > best_high:
                best_high = float(highs[idx])
                best_idx  = idx
                best_rsi  = float(rsi[idx]) if not np.isnan(rsi[idx]) else 0.0

    return best_idx, best_high, best_rsi


def _find_swing_low(lows: np.ndarray, rsi: np.ndarray,
                    end_idx: int, lookback: int) -> tuple:
    """
    Find the most recent swing low within lookback bars before end_idx.
    Returns (bar_index, price_low, rsi_at_low).
    """
    best_idx  = -1
    best_low  = np.inf
    best_rsi  = 0.0

    start = max(1, end_idx - lookback)
    for idx in range(start, end_idx - 1):
        if lows[idx] < lows[idx - 1] and lows[idx] < lows[idx + 1]:
            if lows[idx] < best_low:
                best_low = float(lows[idx])
                best_idx = idx
                best_rsi = float(rsi[idx]) if not np.isnan(rsi[idx]) else 0.0

    return best_idx, best_low, best_rsi


def compute_rsi_divergence_signals(
    candles: list,
    pair: str,
    timeframe: str,
    btc_trend_cache: dict = None,
) -> list:
    """
    RSI Divergence Strategy — fires on 4h bearish or bullish divergence.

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

    # ADX gate
    if cur_adx >= ADX_MAX:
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

    btc_bullish = True
    if btc_trend_cache:
        btc_bullish = btc_trend_cache.get('bullish', True)

    direction   = None
    swing_idx   = -1
    swing_price = 0.0
    swing_rsi   = 0.0
    rsi_diff    = 0.0
    price_diff  = 0.0

    # ── BEARISH DIVERGENCE: price HH, RSI LH → SHORT ─────────────────────────
    is_red = cur_close < cur_open
    if is_red:
        sh_idx, sh_price, sh_rsi = _find_swing_high(highs, rsi_arr, i, LOOKBACK_BARS)
        if sh_idx >= 0:
            span = i - sh_idx
            if span >= MIN_SPAN_BARS:
                p_diff = (cur_high - sh_price) / sh_price * 100
                r_diff = sh_rsi - cur_rsi   # positive = current RSI lower than swing RSI
                if p_diff >= PRICE_DIFF_MIN and r_diff >= RSI_DIFF_MIN:
                    direction   = 'SHORT'
                    swing_idx   = sh_idx
                    swing_price = sh_price
                    swing_rsi   = sh_rsi
                    rsi_diff    = r_diff
                    price_diff  = p_diff

    # ── BULLISH DIVERGENCE: price LL, RSI HL → LONG ──────────────────────────
    is_green = cur_close > cur_open
    if direction is None and is_green:
        sl_idx, sl_price, sl_rsi = _find_swing_low(lows, rsi_arr, i, LOOKBACK_BARS)
        if sl_idx >= 0:
            span = i - sl_idx
            if span >= MIN_SPAN_BARS:
                p_diff = (sl_price - cur_low) / sl_price * 100
                r_diff = cur_rsi - sl_rsi   # positive = current RSI higher than swing RSI
                if p_diff >= PRICE_DIFF_MIN and r_diff >= RSI_DIFF_MIN:
                    if not btc_bullish:
                        pass   # don't fire LONG in bear BTC
                    else:
                        direction   = 'LONG'
                        swing_idx   = sl_idx
                        swing_price = sl_price
                        swing_rsi   = sl_rsi
                        rsi_diff    = r_diff
                        price_diff  = p_diff

    if direction is None:
        return []

    # ── Risk management ───────────────────────────────────────────────────────
    if direction == 'SHORT':
        entry = cur_close
        sl    = entry + SL_ATR_MULT * cur_atr
        tp    = entry - TP_ATR_MULT * cur_atr
    else:
        entry = cur_close
        sl    = entry - SL_ATR_MULT * cur_atr
        tp    = entry + TP_ATR_MULT * cur_atr

    if tp <= 0 or sl <= 0:
        return []
    sl_dist = abs(entry - sl)
    if sl_dist / entry < 0.003:
        return []

    actual_rr = round(abs(tp - entry) / sl_dist, 2) if sl_dist > 0 else RR

    # ── Confidence scoring ────────────────────────────────────────────────────
    score   = 65
    reasons = []

    span_bars = i - swing_idx
    reasons.append(
        f"{'📉' if direction == 'SHORT' else '📈'} RSI {'bearish' if direction == 'SHORT' else 'bullish'} divergence — "
        f"price {'higher high' if direction == 'SHORT' else 'lower low'} "
        f"({price_diff:.1f}%) but RSI {'lower high' if direction == 'SHORT' else 'higher low'} "
        f"({rsi_diff:.1f}pt divergence)"
    )
    reasons.append(f"⏱️  Divergence spans {span_bars} bars — confirmed momentum shift")
    reasons.append(f"RSI current {cur_rsi:.0f} vs swing RSI {swing_rsi:.0f}")

    if rsi_diff >= 15:
        score += 10
        reasons.append(f"💎 Strong divergence — RSI gap {rsi_diff:.0f} pts")
    elif rsi_diff >= 10:
        score += 7
        reasons.append(f"📊 Solid divergence — RSI gap {rsi_diff:.0f} pts")
    elif rsi_diff >= 5:
        score += 4

    if span_bars >= 10:
        score += 5
        reasons.append(f"⏱️  Long span {span_bars} bars — higher reliability")

    if price_diff >= 3.0:
        score += 5
        reasons.append(f"📈 Large price divergence {price_diff:.1f}%")
    elif price_diff >= 2.0:
        score += 3

    if cur_adx < 20:
        score += 5
        reasons.append(f"↔️ ADX {cur_adx:.0f} — ranging market, divergences work best")
    elif cur_adx < 25:
        score += 3

    # Volume confirmation
    vol_avg   = float(np.mean(volumes[max(0, i-20):i])) if i >= 20 else float(np.mean(volumes[:i+1]))
    vol_ratio = float(volumes[i]) / vol_avg if vol_avg > 0 else 1.0
    if vol_ratio >= 1.5:
        score += 5
        reasons.append(f"📊 Volume {vol_ratio:.1f}× avg — confirmation")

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
        'setup_type':    'RSI_DIVERGENCE',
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
            'setup_type':       'RSI_DIVERGENCE',
            'strategy':         'RSI_DIVERGENCE',
            'ml_score':         0.0,
            'rsi_diff':         float(round(rsi_diff, 1)),
            'price_diff':       float(round(price_diff, 2)),
            'span_bars':        int(span_bars),
            'swing_price':      float(round(swing_price, 8)),
            'swing_rsi':        float(round(swing_rsi, 1)),
            'vol_ratio':        float(round(vol_ratio, 2)),
        },
    }]


def clear_cooldowns() -> None:
    """Clear all cooldowns — call on engine restart."""
    _last_fire.clear()
