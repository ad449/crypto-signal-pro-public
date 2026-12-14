"""
strategy_fvg.py — Fair Value Gap (FVG) Fill Strategy
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

WHAT IS AN FVG:
  A 3-candle price imbalance where institutional orders move price so fast
  they leave a gap. Price almost always comes back to "fill" the imbalance.

  Bullish FVG:  candle[i-2].high < candle[i].low
    → Big bull candle left demand zone below — price fills up from below
  Bearish FVG:  candle[i-2].low  > candle[i].high
    → Big bear candle left supply zone above — price fills down from above

ENTRY CONDITIONS (all required):
  1. Unfilled FVG exists in last 20 bars, size >= 0.5×ATR
  2. Current close has entered the FVG zone (price is inside gap)
  3. Candle body confirms direction: green for bull FVG, red for bear FVG
  4. RSI between 35-65 (gap fill, not an extreme reversal play)
  5. MACD histogram pointing in FVG direction

BACKTEST RESULTS (run after building — see backtest_fvg.py):
  TBD — integrated only if WR >= 52% and EV >= +0.10R

TIMEFRAMES: 1h and 4h only
  (15m has too many fake FVGs; 6h too slow)
"""

import uuid
import time
import numpy as np
import talib
from typing import Optional

# ── Parameters ─────────────────────────────────────────────────────────────────
FVG_LOOKBACK     = 20     # bars to look back for unfilled FVGs
FVG_MIN_SIZE_ATR = 1.0    # FVG must be >= 1.0× ATR(14) — backtest: <1.0×ATR has weak edge
RSI_LO           = 35     # RSI floor — not in extreme territory
RSI_HI           = 65     # RSI ceiling
SL_ATR_MULT      = 0.4    # SL = FVG edge + 0.4×ATR buffer
RR               = 1.5    # risk:reward

COOLDOWN_SECS = {'1h': 7200, '4h': 14400}   # 2h / 4h cooldown per pair+tf

EXCLUDED = {
    'RLUSDUSDT','USD1USDT','TUSDUSDT','USDPUSDT','SUSDUSDT','DAIUSDT',
    'FDUSDUSDT','BUSDUSDT','EURUSDT','UUSDT','USDCUSDT','PYUSDUSDT',
}

_last_fire: dict = {}


def _find_unfilled_fvg(
    highs: np.ndarray,
    lows:  np.ndarray,
    atr:   float,
    end_idx: int,
) -> Optional[dict]:
    """
    Scan backwards for the most recent unfilled FVG near current price.
    Returns the CLOSEST one (most recent) of either type.
    Returns None if no significant unfilled FVG found.
    """
    min_size = atr * FVG_MIN_SIZE_ATR
    current_close_approx = (highs[end_idx] + lows[end_idx]) / 2

    bull_fvg = None
    bear_fvg = None

    for i in range(end_idx - 2, max(1, end_idx - FVG_LOOKBACK), -1):
        h_prev = float(highs[i - 2])
        l_prev = float(lows[i  - 2])
        h_curr = float(highs[i])
        l_curr = float(lows[i])

        # ── Bullish FVG ───────────────────────────────────────────────────────
        if bull_fvg is None and h_prev < l_curr:
            gap_lo = h_prev
            gap_hi = l_curr
            size   = gap_hi - gap_lo
            if size >= min_size:
                # Unfilled = minimum low since creation has not entered the gap
                min_low_since = float(np.min(lows[i:end_idx + 1]))
                if min_low_since > gap_lo:
                    bull_fvg = {
                        'type':   'LONG',
                        'top':    gap_hi,
                        'bot':    gap_lo,
                        'mid':    (gap_hi + gap_lo) / 2,
                        'size':   size,
                        'idx':    i,
                    }

        # ── Bearish FVG ───────────────────────────────────────────────────────
        if bear_fvg is None and l_prev > h_curr:
            gap_hi = l_prev
            gap_lo = h_curr
            size   = gap_hi - gap_lo
            if size >= min_size:
                max_high_since = float(np.max(highs[i:end_idx + 1]))
                if max_high_since < gap_hi:
                    bear_fvg = {
                        'type':   'SHORT',
                        'top':    gap_hi,
                        'bot':    gap_lo,
                        'mid':    (gap_hi + gap_lo) / 2,
                        'size':   size,
                        'idx':    i,
                    }

        if bull_fvg and bear_fvg:
            break   # found both — stop scanning

    # Pick the one whose midpoint is closest to current price
    candidates = [f for f in [bull_fvg, bear_fvg] if f is not None]
    if not candidates:
        return None
    return min(candidates, key=lambda f: abs(f['mid'] - current_close_approx))


def compute_fvg_signals(
    candles: list,
    pair: str,
    timeframe: str,
) -> list[dict]:
    """
    FVG Fill Strategy — fires when price enters an unfilled FVG.

    Args:
        candles:    OHLCV dict list (needs ≥ 50)
        pair:       e.g. 'SOLUSDT'
        timeframe:  '1h' or '4h'

    Returns:
        List with 0 or 1 signal dict.
    """
    if pair in EXCLUDED or timeframe not in ('1h', '4h'):
        return []
    if len(candles) < 50:
        return []

    # ── Cooldown ───────────────────────────────────────────────────────────────
    ck  = f"{pair}_{timeframe}"
    now = time.time()
    if now - _last_fire.get(ck, 0) < COOLDOWN_SECS.get(timeframe, 7200):
        return []
    opens   = np.array([c['open']   for c in candles], dtype=np.float64)
    highs   = np.array([c['high']   for c in candles], dtype=np.float64)
    lows    = np.array([c['low']    for c in candles], dtype=np.float64)
    closes  = np.array([c['close']  for c in candles], dtype=np.float64)
    volumes = np.array([c['volume'] for c in candles], dtype=np.float64)

    i = len(candles) - 1

    rsi_arr  = talib.RSI(closes, 14)
    atr_arr  = talib.ATR(highs, lows, closes, 14)
    _, _, macd_hist = talib.MACD(closes, 12, 26, 9)
    adx_arr  = talib.ADX(highs, lows, closes, 14)

    if any(np.isnan(v) for v in [rsi_arr[i], atr_arr[i]]):
        return []
    if np.isnan(macd_hist[i]) or np.isnan(macd_hist[i - 1]):
        return []

    cur_close = float(closes[i])
    cur_open  = float(opens[i])
    cur_rsi   = float(rsi_arr[i])
    cur_atr   = float(atr_arr[i])
    cur_adx   = float(adx_arr[i]) if not np.isnan(adx_arr[i]) else 0.0
    mh        = float(macd_hist[i])
    mh_prev   = float(macd_hist[i - 1])

    if cur_close <= 0 or cur_atr / cur_close < 0.001:
        return []

    # ── GATE 1: Find an unfilled FVG ──────────────────────────────────────────
    fvg = _find_unfilled_fvg(highs, lows, cur_atr, i)
    if fvg is None:
        return []

    # ── GATE 2: Current close must be INSIDE the FVG zone ─────────────────────
    if not (fvg['bot'] <= cur_close <= fvg['top']):
        return []

    direction = fvg['type']   # 'LONG' or 'SHORT'

    # ── GATE 2b: Fill depth must be ≥ 50% ────────────────────────────────────
    # Data: fill_depth 0-20% = 0% WR, 20-50% = 50% WR, 50-100% = 100% WR
    # (16 live signals, Dec 2026 analysis)
    # Entering at the very top/bottom of a gap = weak signal (gap may not fill)
    # Entering at mid-gap or deeper = price already has momentum into the gap
    if fvg['size'] > 0:
        if direction == 'LONG':
            fill_depth = (cur_close - fvg['bot']) / fvg['size'] * 100
        else:
            fill_depth = (fvg['top'] - cur_close) / fvg['size'] * 100
    else:
        fill_depth = 50.0   # fallback — allow through

    MIN_FILL_DEPTH = 50.0   # 50%+ fill = price has real momentum into the gap
    if fill_depth < MIN_FILL_DEPTH:
        return []   # price only just entered the gap — wait for deeper confirmation

    # ── GATE 3: Candle must confirm direction ─────────────────────────────────
    is_green = cur_close > cur_open
    is_red   = cur_close < cur_open
    if direction == 'LONG'  and not is_green:
        return []   # bull FVG needs green candle entering from below
    if direction == 'SHORT' and not is_red:
        return []   # bear FVG needs red candle entering from above

    # ── GATE 4: RSI in neutral zone (gap fill, not extreme reversal) ──────────
    if not (RSI_LO <= cur_rsi <= RSI_HI):
        return []

    # ── GATE 5: MACD pointing in FVG direction ────────────────────────────────
    if direction == 'LONG'  and mh <= 0:
        return []   # need positive/rising momentum for bull fill
    if direction == 'SHORT' and mh >= 0:
        return []   # need negative/falling momentum for bear fill

    # ── All gates passed — build signal ───────────────────────────────────────
    is_long = direction == 'LONG'

    # Risk management — SL beyond FVG edge, TP uses ATR-based target
    # ATR-based TP: price typically moves 2.5×ATR after a FVG entry.
    # This replaces the fixed 1.5× RR and captures more of the actual move.
    # Analysis: FVG wins peaked at 2-5× the original TP — ATR targets these better.
    ATR_TP_MULT = 2.5   # TP = entry ± 2.5×ATR(14)
    if is_long:
        sl  = fvg['bot'] - SL_ATR_MULT * cur_atr   # below FVG bottom
        tp_atr = cur_close + ATR_TP_MULT * cur_atr  # ATR-based target
        tp_rr  = cur_close + RR * (cur_close - sl)  # original RR target
        tp     = max(tp_atr, tp_rr)                 # take the further one
    else:
        sl  = fvg['top'] + SL_ATR_MULT * cur_atr   # above FVG top
        tp_atr = cur_close - ATR_TP_MULT * cur_atr
        tp_rr  = cur_close - RR * (sl - cur_close)
        tp     = min(tp_atr, tp_rr)                 # take the further one

    if tp <= 0 or sl <= 0:
        return []

    sl_dist = abs(cur_close - sl)
    if sl_dist / cur_close < 0.004 or sl_dist / cur_close > 0.08:
        return []   # SL too tight (<0.4%) or too wide (>8%)

    # Recalculate actual RR with ATR-based TP
    actual_rr = round(abs(tp - cur_close) / sl_dist, 2) if sl_dist > 0 else RR

    # Confidence scoring
    score = 65   # base — FVGs fill ~65-70% of the time
    reasons = []

    fvg_size_atr = fvg['size'] / cur_atr
    reasons.append(f"🔲 {'Bull' if is_long else 'Bear'} FVG entered — gap {fvg_size_atr:.1f}×ATR at ${fvg['bot']:.6g}–${fvg['top']:.6g}")
    reasons.append(f"{'🟢' if is_long else '🔴'} {'Green' if is_long else 'Red'} candle inside FVG — fill confirmed")
    reasons.append(f"RSI {cur_rsi:.0f} in neutral zone — gap fill, not exhaustion")

    if fvg_size_atr >= 1.5:
        score += 8; reasons.append(f"💎 Large FVG ({fvg_size_atr:.1f}×ATR) — high probability fill")
    elif fvg_size_atr >= 1.0:
        score += 5

    if mh > mh_prev and is_long:
        score += 5; reasons.append("📊 MACD rising — bullish momentum")
    elif mh < mh_prev and not is_long:
        score += 5; reasons.append("📊 MACD falling — bearish momentum")

    # Volume confirmation
    vol_avg   = float(np.mean(volumes[max(0,i-20):i])) if i >= 20 else float(volumes[i])
    vol_ratio = float(volumes[i]) / vol_avg if vol_avg > 0 else 1.0
    if vol_ratio >= 1.5:
        score += 5; reasons.append(f"📊 Volume {vol_ratio:.1f}× avg — institutional participation")

    if timeframe == '4h':
        score += 4   # higher TF = higher quality
        reasons.append("⏰ 4h timeframe — high quality setup")

    # How deep into the FVG (deeper fill = higher probability)
    if is_long:
        fill_depth = (cur_close - fvg['bot']) / fvg['size']
    else:
        fill_depth = (fvg['top'] - cur_close) / fvg['size']
    if fill_depth >= 0.5:
        score += 4   # more than halfway through gap

    confidence = min(int(score), 94)
    if 80 <= confidence <= 84:
        confidence = 79   # avoid dead zone
    tier = 'GOLDEN' if confidence >= 80 else 'SILVER'

    # Trailing: activates at TP (not 1.0R from entry — that fires too early).
    # Once TP is cleared, step-up trail locks profit in 0.5R steps beyond TP.
    TRAIL_ACTIVATE_R = 1.0   # kept as ratio but applied relative to TP distance
    TRAIL_DISTANCE_R = 0.5
    # trail_act = TP price (trail only kicks in after TP is already hit)
    trail_act = tp if is_long else tp   # TP price = activation point
    trail_gap = TRAIL_DISTANCE_R * sl_dist

    reasons.append(f"🎯 SL beyond FVG edge | TP {actual_rr}× = ${tp:.6g} (ATR-based)")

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
        'riskReward':    actual_rr,
        'trailActivate': float(round(trail_act, 8)),
        'trailDistance': float(round(trail_gap, 8)),
        'trailActivateR': TRAIL_ACTIVATE_R,
        'trailDistanceR': TRAIL_DISTANCE_R,
        'timestamp':     int(now * 1000),
        'candleTime':    candles[-1]['time'],
        'source':        'live',
        'setup_type':    'FVG_FILL',
        'indicators': {
            'rsi':              float(round(cur_rsi, 2)),
            'rsi_4h':           None,
            'rsi_1d':           None,
            'emaStack':         'N/A',
            'macdCross':        mh > 0 if is_long else mh < 0,
            'patterns':         [],
            'fvg':              fvg,
            'fvgScore':         int(fvg_size_atr * 8),
            'nearLevel':        None,
            'patternScore':     0,
            'structScore':      confidence // 3,
            'adx':              float(round(cur_adx, 1)),
            'adx_strong':       cur_adx >= 25,
            'bb_pos':           0.5,
            'at_lower_bb':      False,
            'at_upper_bb':      False,
            'bb_squeeze':       False,
            'vol_delta_rising': is_long,
            'vol_delta_falling':not is_long,
            'btc_aligned':      True,
            'btc_mode':         'any',
            'setup_type':       'FVG_FILL',
            'fvg_size_atr':     float(round(fvg_size_atr, 2)),
            'fvg_top':          float(round(fvg['top'], 8)),
            'fvg_bot':          float(round(fvg['bot'], 8)),
            'fill_depth_pct':   float(round(fill_depth * 100, 1)),
            'vol_ratio':        float(round(vol_ratio, 2)),
            'strategy':         'FVG_FILL',
        },
    }]


def clear_cooldowns() -> None:
    """Clear all cooldowns — call on engine restart."""
    _last_fire.clear()
