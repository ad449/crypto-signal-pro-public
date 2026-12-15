"""
strategy_bb_range.py — Bollinger Band Range Strategy
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

WHAT IT DOES:
  Trades range-bound markets where price oscillates between Bollinger Bands.
  Enters when price is near one band during a squeeze (bands very tight),
  targeting the midline and opposite band.

  LONG:  price near lower band + RSI 35-55 + low volume
  SHORT: price near upper band + RSI 45-65 + low volume

SQUEEZE CONDITION:
  BB bandwidth < 2.5% of mid price — bands are compressed, range is set up.
  bandwidth = (upper - lower) / mid * 100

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
BB_PERIOD          = 20      # Bollinger Band period
BB_STDDEV          = 2.0     # standard deviations
RSI_PERIOD         = 14
ATR_PERIOD         = 14
VOL_AVG_PERIOD     = 20

SQUEEZE_BW_PCT     = 4.0     # 4h bandwidth < 4% = squeeze (wider tolerance on 4h)
BB_POS_LONG_MAX    = 0.1     # near lower band
BB_POS_SHORT_MIN   = 0.9     # near upper band
RSI_LONG_LO        = 30
RSI_LONG_HI        = 55
RSI_SHORT_LO       = 45
RSI_SHORT_HI       = 70
VOL_MAX_RATIO      = 1.5     # allow slightly higher vol on 4h
SL_ATR_MULT        = 1.5     # SL = touched_band ± 1.5×ATR
MIN_CANDLES        = 60

ADX_RANGE_MAX      = 22      # ADX must be BELOW 22 (true ranging market)
BW_NARROWING_BARS  = 3       # bandwidth must narrow over last 3 bars
BTC_CHANGE_LIMIT   = 1.5

COOLDOWN_SECS = {'1h': 14400, '4h': 14400}

EXCLUDED = {
    'RLUSDUSDT','USD1USDT','TUSDUSDT','USDPUSDT','SUSDUSDT','DAIUSDT',
    'FDUSDUSDT','BUSDUSDT','EURUSDT','UUSDT','USDCUSDT','PYUSDUSDT',
}

_last_fire: dict = {}


# ── Fallback indicator calculations (numpy) ─────────────────────────────────────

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


def _np_bbands(closes: np.ndarray, period: int = 20, nbdev: float = 2.0):
    """Pure numpy Bollinger Bands. Returns (upper, mid, lower)."""
    n = len(closes)
    upper = np.full(n, np.nan)
    mid   = np.full(n, np.nan)
    lower = np.full(n, np.nan)
    for j in range(period - 1, n):
        window = closes[j - period + 1:j + 1]
        m = np.mean(window)
        s = np.std(window, ddof=0)
        mid[j]   = m
        upper[j] = m + nbdev * s
        lower[j] = m - nbdev * s
    return upper, mid, lower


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
    # Wilder smoothing
    atr_s    = np.zeros(n)
    pdi_s    = np.zeros(n)
    mdi_s    = np.zeros(n)
    atr_s[period]  = np.sum(tr_arr[1:period + 1])
    pdi_s[period]  = np.sum(plus_dm[1:period + 1])
    mdi_s[period]  = np.sum(minus_dm[1:period + 1])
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

def compute_bb_range_signals(
    candles: list,
    pair: str,
    timeframe: str,
    btc_4h_change_pct: float = 0.0,
) -> list[dict]:
    """
    Bollinger Band Range Strategy — fires when price enters a BB squeeze
    and touches one band, targeting a range reversion to the other band.

    Args:
        candles:           OHLCV dict list (needs >= 60)
        pair:              e.g. 'SOLUSDT'
        timeframe:         '1h' or '4h'
        btc_4h_change_pct: BTC 4h price change %; skip if abs > 1.5

    Returns:
        List with 0 or 1 signal dict.
    """
    if pair in EXCLUDED or timeframe not in ('1h', '4h'):
        return []
    if len(candles) < MIN_CANDLES:
        return []

    # ── BTC filter ────────────────────────────────────────────────────────────
    if abs(btc_4h_change_pct) > BTC_CHANGE_LIMIT:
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
        rsi_arr          = talib.RSI(closes, RSI_PERIOD)
        atr_arr          = talib.ATR(highs, lows, closes, ATR_PERIOD)
        adx_arr          = talib.ADX(highs, lows, closes, RSI_PERIOD)
        bb_upper, bb_mid, bb_lower = talib.BBANDS(closes, BB_PERIOD, BB_STDDEV, BB_STDDEV)
    else:
        rsi_arr          = _np_rsi(closes, RSI_PERIOD)
        atr_arr          = _np_atr(highs, lows, closes, ATR_PERIOD)
        adx_arr          = _np_adx(highs, lows, closes, RSI_PERIOD)
        bb_upper, bb_mid, bb_lower = _np_bbands(closes, BB_PERIOD, BB_STDDEV)

    # Validate indicators
    needed = [rsi_arr[i], atr_arr[i], adx_arr[i], bb_upper[i], bb_mid[i], bb_lower[i]]
    if any(np.isnan(v) for v in needed):
        return []

    cur_close  = float(closes[i])
    cur_rsi    = float(rsi_arr[i])
    cur_atr    = float(atr_arr[i])
    cur_adx    = float(adx_arr[i])
    upper      = float(bb_upper[i])
    mid        = float(bb_mid[i])
    lower      = float(bb_lower[i])

    if cur_close <= 0 or mid <= 0:
        return []

    band_width = upper - lower
    if band_width <= 0:
        return []

    bb_pos         = (cur_close - lower) / band_width
    bb_bandwidth   = band_width / mid * 100.0   # as % of mid price

    # Volume ratio vs 20-bar avg
    vol_window = volumes[max(0, i - VOL_AVG_PERIOD):i]
    vol_avg    = float(np.mean(vol_window)) if len(vol_window) > 0 else float(volumes[i])
    vol_ratio  = float(volumes[i]) / vol_avg if vol_avg > 0 else 1.0

    # ── GATE 1: Squeeze — bands must be tight ─────────────────────────────────
    bb_squeeze = bb_bandwidth < SQUEEZE_BW_PCT
    if not bb_squeeze:
        return []

    # ── GATE 1b: ADX must be LOW (true ranging market, not trending) ──────────
    # This is the key fix from backtesting — without this gate, strategy fires
    # during trending markets where BB touches are continuation signals, not reversals.
    # 4h backtested result: ADX<22 → 69% WR | ADX≥22 → 32% WR
    if cur_adx >= ADX_RANGE_MAX:
        return []

    # ── GATE 1c: Bandwidth must be NARROWING (squeeze actively compressing) ───
    # Bandwidth narrowing over last 3 bars means we're entering the squeeze,
    # not exiting it. If BW is widening we're already breaking out.
    if i >= 2:
        bw_prev2 = (float(bb_upper[i-2])-float(bb_lower[i-2]))/float(bb_mid[i-2])*100 if float(bb_mid[i-2])>0 else 99
        bw_prev1 = (float(bb_upper[i-1])-float(bb_lower[i-1]))/float(bb_mid[i-1])*100 if float(bb_mid[i-1])>0 else 99
        if not (bb_bandwidth < bw_prev1 < bw_prev2):
            return []  # bands not actively narrowing
    is_long  = bb_pos < BB_POS_LONG_MAX
    is_short = bb_pos > BB_POS_SHORT_MIN

    if not is_long and not is_short:
        return []

    if is_long:
        if not (RSI_LONG_LO <= cur_rsi <= RSI_LONG_HI):
            return []
        direction = 'LONG'
    else:
        if not (RSI_SHORT_LO <= cur_rsi <= RSI_SHORT_HI):
            return []
        direction = 'SHORT'

    # Volume must be quiet
    if vol_ratio >= VOL_MAX_RATIO:
        return []

    # ── Risk management ───────────────────────────────────────────────────────
    if direction == 'LONG':
        sl = lower - SL_ATR_MULT * cur_atr
        tp = upper    # opposite band
    else:
        sl = upper + SL_ATR_MULT * cur_atr
        tp = lower    # opposite band

    if tp <= 0 or sl <= 0:
        return []

    sl_dist = abs(cur_close - sl)
    if sl_dist <= 0:
        return []

    tp_dist = abs(tp - cur_close)
    rr      = round(tp_dist / sl_dist, 2) if sl_dist > 0 else 0.0

    # Minimum R:R gate — midline must be at least 1.0× the SL distance away
    # Prevents signals where TP is too close to entry (like HBARUSDT 0.98 R:R)
    if rr < 1.0:
        return []

    # trailing: activates at TP, distance = 0.5 × SL distance
    trail_act  = tp
    trail_gap  = 0.5 * sl_dist

    # ── Confidence scoring ────────────────────────────────────────────────────
    score   = 60
    reasons = []
    is_long_bool = direction == 'LONG'

    if bb_bandwidth < 1.5:
        score += 8
        reasons.append(f"💎 Very tight BB squeeze ({bb_bandwidth:.2f}% bandwidth) — strong range")
    elif bb_bandwidth < 2.0:
        score += 5
        reasons.append(f"📊 BB squeeze ({bb_bandwidth:.2f}% bandwidth) — range compressing")
    else:
        reasons.append(f"📊 BB squeeze ({bb_bandwidth:.2f}% bandwidth) — range setup")

    # Tight RSI bonus
    if is_long_bool and 40 <= cur_rsi <= 50:
        score += 5
        reasons.append(f"RSI {cur_rsi:.0f} in tight zone (40-50) — optimal long entry")
    elif not is_long_bool and 50 <= cur_rsi <= 60:
        score += 5
        reasons.append(f"RSI {cur_rsi:.0f} in tight zone (50-60) — optimal short entry")
    else:
        reasons.append(f"RSI {cur_rsi:.0f} — neutral zone")

    # Very quiet volume bonus
    if vol_ratio < 0.8:
        score += 5
        reasons.append(f"📉 Very low volume ({vol_ratio:.2f}× avg) — strong range, no breakout pressure")
    else:
        reasons.append(f"Volume {vol_ratio:.2f}× avg — quiet")

    if timeframe == '4h':
        score += 3
        reasons.append("⏰ 4h timeframe — higher quality setup")

    reasons.append(
        f"{'🟢 Price near lower BB' if is_long_bool else '🔴 Price near upper BB'} "
        f"(bb_pos={bb_pos:.3f}) — range reversion expected"
    )
    reasons.append(f"🎯 SL beyond {'lower' if is_long_bool else 'upper'} band | TP at opposite band ${tp:.6g} | R:R {rr}")

    confidence = min(int(score), 90)
    tier = 'GOLDEN' if confidence >= 80 else 'SILVER'

    _last_fire[ck] = now

    return [{
        'id':            str(uuid.uuid4()),
        'pair':          pair,
        'timeframe':     timeframe,
        'type':          direction,
        'tier':          tier,
        'confidence':    confidence,
        'btc_aligned':   abs(btc_4h_change_pct) <= BTC_CHANGE_LIMIT,
        'reasons':       reasons,
        'entry':         float(round(cur_close, 8)),
        'stopLoss':      float(round(sl, 8)),
        'takeProfit':    float(round(tp, 8)),
        'riskReward':    rr,
        'trailActivate': float(round(trail_act, 8)),
        'trailDistance': float(round(trail_gap, 8)),
        'trailActivateR': 1.0,
        'trailDistanceR': 0.5,
        'timestamp':     int(now * 1000),
        'candleTime':    candles[-1]['time'],
        'source':        'live',
        'setup_type':    'BB_RANGE',
        'indicators': {
            'rsi':              float(round(cur_rsi, 2)),
            'rsi_4h':           None,
            'rsi_1d':           None,
            'emaStack':         'N/A',
            'macdCross':        False,
            'patterns':         [],
            'fvg':              None,
            'fvgScore':         0,
            'nearLevel':        None,
            'patternScore':     0,
            'structScore':      confidence // 3,
            'adx':              float(round(cur_adx, 2)),
            'adx_strong':       cur_adx > 25,
            'bb_pos':           float(round(bb_pos, 4)),
            'at_lower_bb':      is_long_bool,
            'at_upper_bb':      not is_long_bool,
            'bb_squeeze':       True,
            'vol_delta_rising': is_long_bool,
            'vol_delta_falling': not is_long_bool,
            'btc_aligned':      abs(btc_4h_change_pct) <= BTC_CHANGE_LIMIT,
            'btc_mode':         'range',
            'setup_type':       'BB_RANGE',
            'strategy':         'BB_RANGE',
            # Strategy-specific keys
            'bb_bandwidth_pct': float(round(bb_bandwidth, 4)),
            'bb_upper':         float(round(upper, 8)),
            'bb_lower':         float(round(lower, 8)),
            'bb_mid':           float(round(mid, 8)),
            'vol_ratio':        float(round(vol_ratio, 4)),
        },
    }]


def clear_cooldowns() -> None:
    """Clear all cooldowns — call on engine restart."""
    _last_fire.clear()
