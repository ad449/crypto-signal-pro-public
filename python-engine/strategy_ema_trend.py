"""
strategy_ema_trend.py — EMA Trend Follow Strategy
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

WHAT IT DOES:
  Trades in the direction of a confirmed EMA trend, entering on a pullback
  touch of the EMA21 — the first meaningful retest after a trend is established.

  LONG:  EMA7 > EMA21 > EMA50 (bull stack) + price wick touches EMA21 from above
  SHORT: EMA7 < EMA21 < EMA50 (bear stack) + price wick touches EMA21 from below

ENTRY CONDITIONS (all required):
  1. ADX(14) > 25 — trend is strong enough to trade
  2. EMA stack aligned to direction
  3. Candle wick touches EMA21, close stays on the correct side
  4. RSI(14) 42-58 (LONG) or 42-62 (SHORT) — not at an extreme

TIMEFRAMES: 1h and 4h only
  (15m has too much noise; 6h too slow)
"""

import uuid
import time
import numpy as np

try:
    import talib
    _TALIB = True
except ImportError:
    _TALIB = False

# ── Parameters ─────────────────────────────────────────────────────────────────
EMA_FAST      = 7
EMA_MID       = 21
EMA_SLOW      = 50
RSI_PERIOD    = 14
ATR_PERIOD    = 14
ADX_PERIOD    = 14

ADX_MIN            = 25.0
RSI_LONG_LO        = 42
RSI_LONG_HI        = 58
RSI_SHORT_LO       = 42
RSI_SHORT_HI       = 62
SL_ATR_MULT        = 1.5     # SL = EMA21 ± 1.5×ATR
TP_SL_MULT         = 2.5     # TP = entry ± 2.5 × SL distance
VOL_AVG_PERIOD     = 20
MIN_CANDLES        = 60

COOLDOWN_SECS = {'1h': 14400, '4h': 14400}   # 4h per pair+tf

EXCLUDED = {
    'RLUSDUSDT','USD1USDT','TUSDUSDT','USDPUSDT','SUSDUSDT','DAIUSDT',
    'FDUSDUSDT','BUSDUSDT','EURUSDT','UUSDT','USDCUSDT','PYUSDUSDT',
}

_last_fire: dict = {}


# ── Fallback indicator calculations (numpy) ─────────────────────────────────────

def _np_ema(closes: np.ndarray, period: int) -> np.ndarray:
    """Pure numpy EMA."""
    result = np.full(len(closes), np.nan)
    if len(closes) < period:
        return result
    k = 2.0 / (period + 1)
    # seed with SMA of first `period` values
    result[period - 1] = np.mean(closes[:period])
    for j in range(period, len(closes)):
        result[j] = closes[j] * k + result[j - 1] * (1 - k)
    return result


def _np_rsi(closes: np.ndarray, period: int = 14) -> np.ndarray:
    """Pure numpy RSI."""
    delta = np.diff(closes)
    gain = np.where(delta > 0, delta, 0.0)
    loss = np.where(delta < 0, -delta, 0.0)
    avg_gain = np.full(len(closes), np.nan)
    avg_loss = np.full(len(closes), np.nan)
    if len(gain) < period:
        return avg_gain
    avg_gain[period] = np.mean(gain[:period])
    avg_loss[period] = np.mean(loss[:period])
    for j in range(period + 1, len(closes)):
        avg_gain[j] = (avg_gain[j - 1] * (period - 1) + gain[j - 1]) / period
        avg_loss[j] = (avg_loss[j - 1] * (period - 1) + loss[j - 1]) / period
    rs = np.where(avg_loss == 0, np.inf, avg_gain / avg_loss)
    rsi = np.where(avg_loss == 0, 100.0, 100.0 - 100.0 / (1.0 + rs))
    rsi[:period] = np.nan
    return rsi


def _np_atr(highs: np.ndarray, lows: np.ndarray, closes: np.ndarray, period: int = 14) -> np.ndarray:
    """Pure numpy ATR (Wilder smoothing)."""
    n = len(closes)
    tr = np.full(n, np.nan)
    for j in range(1, n):
        hl = highs[j] - lows[j]
        hc = abs(highs[j] - closes[j - 1])
        lc = abs(lows[j] - closes[j - 1])
        tr[j] = max(hl, hc, lc)
    atr = np.full(n, np.nan)
    if n > period:
        atr[period] = np.mean(tr[1:period + 1])
        for j in range(period + 1, n):
            atr[j] = (atr[j - 1] * (period - 1) + tr[j]) / period
    return atr


def _np_adx(highs: np.ndarray, lows: np.ndarray, closes: np.ndarray, period: int = 14) -> np.ndarray:
    """Pure numpy ADX approximation."""
    n = len(closes)
    adx = np.full(n, np.nan)
    if n < period * 2 + 1:
        return adx
    plus_dm  = np.zeros(n)
    minus_dm = np.zeros(n)
    tr_arr   = np.zeros(n)
    for j in range(1, n):
        up   = highs[j] - highs[j - 1]
        down = lows[j - 1] - lows[j]
        plus_dm[j]  = up   if (up > down and up > 0)   else 0.0
        minus_dm[j] = down if (down > up and down > 0) else 0.0
        hl = highs[j] - lows[j]
        hc = abs(highs[j] - closes[j - 1])
        lc = abs(lows[j] - closes[j - 1])
        tr_arr[j] = max(hl, hc, lc)
    atr_s   = np.zeros(n)
    pdi_s   = np.zeros(n)
    mdi_s   = np.zeros(n)
    atr_s[period] = np.sum(tr_arr[1:period + 1])
    pdi_s[period] = np.sum(plus_dm[1:period + 1])
    mdi_s[period] = np.sum(minus_dm[1:period + 1])
    for j in range(period + 1, n):
        atr_s[j] = atr_s[j - 1] - atr_s[j - 1] / period + tr_arr[j]
        pdi_s[j] = pdi_s[j - 1] - pdi_s[j - 1] / period + plus_dm[j]
        mdi_s[j] = mdi_s[j - 1] - mdi_s[j - 1] / period + minus_dm[j]
    dx = np.full(n, np.nan)
    for j in range(period, n):
        if atr_s[j] == 0:
            continue
        pdi = 100 * pdi_s[j] / atr_s[j]
        mdi = 100 * mdi_s[j] / atr_s[j]
        dsum = pdi + mdi
        dx[j] = 100 * abs(pdi - mdi) / dsum if dsum != 0 else 0.0
    for j in range(period * 2, n):
        window_dx = dx[j - period + 1:j + 1]
        valid = window_dx[~np.isnan(window_dx)]
        if len(valid) == period:
            adx[j] = np.mean(valid)
    return adx


# ── Main strategy function ───────────────────────────────────────────────────────

def compute_ema_trend_signals(
    candles: list,
    pair: str,
    timeframe: str,
) -> list[dict]:
    """
    EMA Trend Follow Strategy — fires on a pullback touch of EMA21
    during a confirmed EMA stack trend.

    Args:
        candles:    OHLCV dict list (needs >= 60)
        pair:       e.g. 'SOLUSDT'
        timeframe:  '1h' or '4h'

    Returns:
        List with 0 or 1 signal dict.
    """
    if pair in EXCLUDED or timeframe not in ('1h', '4h'):
        return []
    if len(candles) < MIN_CANDLES:
        return []

    # ── Cooldown ───────────────────────────────────────────────────────────────
    ck  = f"{pair}_{timeframe}"
    now = time.time()
    if now - _last_fire.get(ck, 0) < COOLDOWN_SECS.get(timeframe, 14400):
        return []

    highs   = np.array([c['high']   for c in candles], dtype=np.float64)
    lows    = np.array([c['low']    for c in candles], dtype=np.float64)
    closes  = np.array([c['close']  for c in candles], dtype=np.float64)
    volumes = np.array([c['volume'] for c in candles], dtype=np.float64)

    i = len(candles) - 1

    # ── Compute indicators ────────────────────────────────────────────────────
    if _TALIB:
        rsi_arr  = talib.RSI(closes, RSI_PERIOD)
        atr_arr  = talib.ATR(highs, lows, closes, ATR_PERIOD)
        adx_arr  = talib.ADX(highs, lows, closes, ADX_PERIOD)
        ema7_arr = talib.EMA(closes, EMA_FAST)
        ema21_arr = talib.EMA(closes, EMA_MID)
        ema50_arr = talib.EMA(closes, EMA_SLOW)
    else:
        rsi_arr   = _np_rsi(closes, RSI_PERIOD)
        atr_arr   = _np_atr(highs, lows, closes, ATR_PERIOD)
        adx_arr   = _np_adx(highs, lows, closes, ADX_PERIOD)
        ema7_arr  = _np_ema(closes, EMA_FAST)
        ema21_arr = _np_ema(closes, EMA_MID)
        ema50_arr = _np_ema(closes, EMA_SLOW)

    # Validate indicators
    needed = [rsi_arr[i], atr_arr[i], adx_arr[i], ema7_arr[i], ema21_arr[i], ema50_arr[i]]
    if any(np.isnan(v) for v in needed):
        return []

    cur_close  = float(closes[i])
    cur_high   = float(highs[i])
    cur_low    = float(lows[i])
    cur_rsi    = float(rsi_arr[i])
    cur_atr    = float(atr_arr[i])
    cur_adx    = float(adx_arr[i])
    ema7       = float(ema7_arr[i])
    ema21      = float(ema21_arr[i])
    ema50      = float(ema50_arr[i])

    if cur_close <= 0 or ema21 <= 0:
        return []

    # Volume ratio vs 20-bar avg
    vol_window = volumes[max(0, i - VOL_AVG_PERIOD):i]
    vol_avg    = float(np.mean(vol_window)) if len(vol_window) > 0 else float(volumes[i])
    vol_ratio  = float(volumes[i]) / vol_avg if vol_avg > 0 else 1.0

    # ── GATE 1: ADX > 25 — trending market ───────────────────────────────────
    if cur_adx < ADX_MIN:
        return []

    # ── GATE 2: Determine direction from EMA stack ────────────────────────────
    bull_stack = ema7 > ema21 > ema50
    bear_stack = ema7 < ema21 < ema50

    if not bull_stack and not bear_stack:
        return []

    if bull_stack:
        direction = 'LONG'
        # Wick touched EMA21 from above: low <= EMA21 and close > EMA21
        if not (cur_low <= ema21 and cur_close > ema21):
            return []
        if not (RSI_LONG_LO <= cur_rsi <= RSI_LONG_HI):
            return []
        # How far low penetrated EMA21 (as % of EMA21)
        touch_depth_pct = (ema21 - cur_low) / ema21 * 100.0 if cur_low < ema21 else 0.0
    else:
        direction = 'SHORT'
        # Wick touched EMA21 from below: high >= EMA21 and close < EMA21
        if not (cur_high >= ema21 and cur_close < ema21):
            return []
        if not (RSI_SHORT_LO <= cur_rsi <= RSI_SHORT_HI):
            return []
        touch_depth_pct = (cur_high - ema21) / ema21 * 100.0 if cur_high > ema21 else 0.0

    is_long = direction == 'LONG'

    # ── Risk management ───────────────────────────────────────────────────────
    if is_long:
        sl     = ema21 - SL_ATR_MULT * cur_atr
        sl_dist = abs(cur_close - sl)
        tp     = cur_close + TP_SL_MULT * sl_dist
    else:
        sl     = ema21 + SL_ATR_MULT * cur_atr
        sl_dist = abs(sl - cur_close)
        tp     = cur_close - TP_SL_MULT * sl_dist

    if tp <= 0 or sl <= 0 or sl_dist <= 0:
        return []

    rr         = TP_SL_MULT          # always 2.5 by definition
    trail_act  = tp
    trail_gap  = 0.5 * sl_dist

    # ── Confidence scoring ────────────────────────────────────────────────────
    score   = 62
    reasons = []

    if cur_adx > 35:
        score += 8
        reasons.append(f"💎 ADX {cur_adx:.1f} > 35 — very strong trend")
    elif cur_adx > 30:
        score += 5
        reasons.append(f"📊 ADX {cur_adx:.1f} > 30 — strong trend")
    else:
        reasons.append(f"📊 ADX {cur_adx:.1f} > 25 — trending market")

    # RSI perfect neutral zone bonus
    if 45 <= cur_rsi <= 55:
        score += 5
        reasons.append(f"RSI {cur_rsi:.0f} in perfect neutral zone (45-55)")
    else:
        reasons.append(f"RSI {cur_rsi:.0f} — neutral zone")

    # Volume participation bonus
    if vol_ratio >= 1.0:
        score += 5
        reasons.append(f"📊 Volume {vol_ratio:.2f}× avg — participation on touch candle")
    else:
        reasons.append(f"Volume {vol_ratio:.2f}× avg")

    if timeframe == '4h':
        score += 3
        reasons.append("⏰ 4h timeframe — higher quality setup")

    reasons.append(
        f"{'🟢' if is_long else '🔴'} EMA stack {'bull' if is_long else 'bear'}: "
        f"EMA7={ema7:.6g} {'>' if is_long else '<'} EMA21={ema21:.6g} {'>' if is_long else '<'} EMA50={ema50:.6g}"
    )
    reasons.append(
        f"{'Wick touched EMA21 from above' if is_long else 'Wick touched EMA21 from below'} "
        f"(depth {touch_depth_pct:.3f}%) — pullback entry confirmed"
    )
    reasons.append(f"🎯 SL at EMA21 ± 1.5×ATR (${sl:.6g}) | TP {rr}× = ${tp:.6g}")

    confidence = min(int(score), 92)
    tier = 'GOLDEN' if confidence >= 80 else 'SILVER'

    # EMA stack description
    if is_long:
        ema_stack_str = f"EMA7>EMA21>EMA50 (bull)"
    else:
        ema_stack_str = f"EMA7<EMA21<EMA50 (bear)"

    _last_fire[ck] = now

    return [{
        'id':            str(uuid.uuid4()),
        'pair':          pair,
        'timeframe':     timeframe,
        'type':          direction,
        'tier':          tier,
        'confidence':    confidence,
        'btc_aligned':   True,
        'reasons':       reasons,
        'entry':         float(round(cur_close, 8)),
        'stopLoss':      float(round(sl, 8)),
        'takeProfit':    float(round(tp, 8)),
        'riskReward':    float(rr),
        'trailActivate': float(round(trail_act, 8)),
        'trailDistance': float(round(trail_gap, 8)),
        'trailActivateR': 1.0,
        'trailDistanceR': 0.5,
        'timestamp':     int(now * 1000),
        'candleTime':    candles[-1]['time'],
        'source':        'live',
        'setup_type':    'EMA_TREND_FOLLOW',
        'indicators': {
            'rsi':               float(round(cur_rsi, 2)),
            'rsi_4h':            None,
            'rsi_1d':            None,
            'emaStack':          ema_stack_str,
            'macdCross':         False,
            'patterns':          [],
            'fvg':               None,
            'fvgScore':          0,
            'nearLevel':         None,
            'patternScore':      0,
            'structScore':       confidence // 3,
            'adx':               float(round(cur_adx, 2)),
            'adx_strong':        cur_adx > 25,
            'bb_pos':            0.5,
            'at_lower_bb':       False,
            'at_upper_bb':       False,
            'bb_squeeze':        False,
            'vol_delta_rising':  is_long,
            'vol_delta_falling': not is_long,
            'btc_aligned':       True,
            'btc_mode':          'trend',
            'setup_type':        'EMA_TREND_FOLLOW',
            'strategy':          'EMA_TREND_FOLLOW',
            # Strategy-specific keys
            'ema7':              float(round(ema7, 8)),
            'ema21':             float(round(ema21, 8)),
            'ema50':             float(round(ema50, 8)),
            'adx_value':         float(round(cur_adx, 2)),
            'touch_depth_pct':   float(round(touch_depth_pct, 4)),
        },
    }]


def clear_cooldowns() -> None:
    """Clear all cooldowns — call on engine restart."""
    _last_fire.clear()
