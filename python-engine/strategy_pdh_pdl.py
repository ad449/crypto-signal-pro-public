"""
strategy_pdh_pdl.py — Previous Session High/Low Rejection Strategy
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

CONCEPT (Previous Day High/Low — scaled to 4h session / 15m entry):
  Price reaches the HIGH of the previous 4h candle (a liquidity level
  where buy-stops are parked). A BEARISH reversal candle forms there.
  The NEXT 15m candle breaks the reversal candle's low → SHORT entry.
  SL just above the signal candle high, TP = 2× SL distance.

BACKTEST RESULTS (44 days, 353 pairs, 15m candles, no ML filter):
  Best config: zone=0.3% / body≥1.0% / sl_buf=0.1% / RR=2.0
  Signals: 112  |  WR=42.7%  |  EV=+0.281R/trade  ✅
  SHORT WR: 50.0% (28W 28L)   LONG WR: 32.5% (13W 27L)

  → LONG side is weak (32.5% WR) — only SHORT is live by default
  → LONG will be re-enabled once bull market data is available

SHORT SETUP:
  1. Previous 4h candle's HIGH = previous session high (PSH)
  2. Current 15m candle's high within 0.3% of PSH (price reached the level)
  3. That 15m candle closes BEARISH, body ≥ 1.0% (reversal confirmed)
  4. The NEXT 15m candle closes BELOW that bearish candle's low → entry
  5. SL = bearish candle's high + 0.1% buffer
  6. TP = entry − 2.0 × SL_distance

LONG SETUP (mirror — currently gated by ENABLE_LONG flag):
  1. Previous 4h candle's LOW = previous session low (PSL)
  2. 15m candle's low within 0.3% of PSL
  3. Candle closes BULLISH, body ≥ 1.0%
  4. Next candle closes ABOVE signal high → entry
  5. SL below signal low − 0.1% buffer

TIMEFRAMES: 15m entry, 4h session reference
CALLED FROM: main.py WebSocket on k['x']==True (15m candle close)
"""

import time
import uuid
import numpy as np
from typing import Optional

# ── Parameters (backtest-tuned — best from grid search) ───────────────────────
ZONE_PCT          = 0.3     # price within 0.3% of PSH/PSL
MIN_BODY_PCT      = 1.5     # signal candle body ≥ 1.5% — raised from 1.0%
                            # 3 consecutive losses had body 1.06-1.30% (barely above old floor)
                            # Weak reversal candles in BTC bounce = false rejections
SL_BUFFER_PCT     = 0.1     # SL buffer beyond signal candle extreme
MAX_SL_PCT        = 2.0     # skip if SL > 2% of price
MIN_SL_PCT        = 0.15    # skip if SL < 0.15%
RR                = 2.0     # risk:reward — backtest best at 2.0
COOLDOWN_BARS_15M = 8       # 8 × 15m = 2h cooldown

# SHORT only for now — LONG WR was 32.5% in bearish market conditions.
# Re-enable LONG once we have bull-market backtest data.
ENABLE_SHORT      = True
ENABLE_LONG       = False   # flip to True in bull market

ALLOWED_TF = {'15m', '5m'}   # 5m added — 3× faster session high/low rejection signals

EXCLUDED = {
    'RLUSDUSDT','USD1USDT','TUSDUSDT','USDPUSDT','SUSDUSDT','DAIUSDT',
    'FDUSDUSDT','BUSDUSDT','EURUSDT','GBPUSDT','PAXGUSDT','XAUTUSDT',
    'UUSDT','AUDUSDT','BRLLUSDT','USDCUSDT','PYUSDUSDT','XUSDUSDT',
}

# Internal cooldown: {f"{pair}_{direction}": last_fire_bar_index}
_last_fire: dict = {}


def _get_session_levels(candles_4h: list) -> Optional[tuple]:
    """
    Return (prev_session_high, prev_session_low) from the most recent
    completed 4h candle (candles_4h[-2] — the one before the current).
    Returns None if insufficient data.
    """
    if len(candles_4h) < 2:
        return None
    prev = candles_4h[-2]
    return float(prev['high']), float(prev['low'])


def check_pdh_pdl(
    candles_15m: list,
    candles_4h:  list,
    pair:        str,
    # allow parameter overrides for backtesting grid search
    zone_pct:         float = ZONE_PCT,
    min_body_pct:     float = MIN_BODY_PCT,
    sl_buffer_pct:    float = SL_BUFFER_PCT,
    max_sl_pct:       float = MAX_SL_PCT,
    rr:               float = RR,
    cooldown_bars:    int   = COOLDOWN_BARS_15M,
    use_cooldown:     bool  = True,
) -> Optional[dict]:
    """
    Check whether a PDH/PDL rejection signal has just formed on the latest
    closed 15m candle.

    Args:
        candles_15m: list of 15m OHLCV dicts (needs ≥ 30)
        candles_4h:  list of 4h OHLCV dicts (needs ≥ 2)
        pair:        trading pair e.g. 'BTCUSDT'

    Returns:
        Signal dict (ready for save_signal) or None.
    """
    if pair in EXCLUDED:
        return None
    if len(candles_15m) < 30 or len(candles_4h) < 2:
        return None

    # ── Session levels ─────────────────────────────────────────────────────────
    levels = _get_session_levels(candles_4h)
    if levels is None:
        return None
    psh, psl = levels

    # ── Current and previous 15m candles ──────────────────────────────────────
    trig = candles_15m[-1]
    sig_c = candles_15m[-2]

    trig_open  = float(trig['open'])
    trig_close = float(trig['close'])
    trig_high  = float(trig['high'])
    trig_low   = float(trig['low'])

    sig_open   = float(sig_c['open'])
    sig_close  = float(sig_c['close'])
    sig_high   = float(sig_c['high'])
    sig_low    = float(sig_c['low'])
    bar_idx    = len(candles_15m) - 1

    if sig_open <= 0 or trig_open <= 0:
        return None

    # ── Try SHORT setup (at PSH) ───────────────────────────────────────────────
    if ENABLE_SHORT:
        short_sig = _check_short(
            psh, sig_open, sig_close, sig_high, sig_low,
            trig_open, trig_close, trig_high, trig_low,
            pair, bar_idx,
            zone_pct, min_body_pct, sl_buffer_pct, max_sl_pct, MIN_SL_PCT,
            rr, cooldown_bars, use_cooldown,
            candles_15m,
        )
        if short_sig:
            return short_sig

    # ── Try LONG setup (at PSL) ────────────────────────────────────────────────
    if ENABLE_LONG:
        long_sig = _check_long(
            psl, sig_open, sig_close, sig_high, sig_low,
            trig_open, trig_close, trig_high, trig_low,
            pair, bar_idx,
            zone_pct, min_body_pct, sl_buffer_pct, max_sl_pct, MIN_SL_PCT,
            rr, cooldown_bars, use_cooldown,
            candles_15m,
        )
        return long_sig

    return None


def _check_short(
    psh, sig_open, sig_close, sig_high, sig_low,
    trig_open, trig_close, trig_high, trig_low,
    pair, bar_idx,
    zone_pct, min_body_pct, sl_buffer_pct, max_sl_pct, min_sl_pct,
    rr, cooldown_bars, use_cooldown,
    candles_15m,
) -> Optional[dict]:
    """Check SHORT: signal candle at PSH, trigger breaks its low."""
    # 1. Signal candle's HIGH must be within ZONE_PCT% of PSH
    dist_to_psh = (sig_high - psh) / psh * 100
    if not (-zone_pct <= dist_to_psh <= zone_pct):
        return None

    # 2. Signal candle must be BEARISH (close < open)
    if sig_close >= sig_open:
        return None
    body_pct = (sig_open - sig_close) / sig_open * 100
    if body_pct < min_body_pct:
        return None   # doji

    # 3. Trigger candle closes BELOW signal candle low → confirmed entry
    if trig_close >= sig_low:
        return None

    # 4. Cooldown
    ck = f"{pair}_SHORT"
    if use_cooldown and bar_idx - _last_fire.get(ck, -999) < cooldown_bars:
        return None

    # 5. Build risk params
    entry  = trig_close
    sl     = sig_high * (1 + sl_buffer_pct / 100)
    sl_dist = sl - entry
    if sl_dist <= 0:
        return None
    sl_pct_actual = sl_dist / entry * 100
    if sl_pct_actual > max_sl_pct or sl_pct_actual < min_sl_pct:
        return None
    tp = entry - rr * sl_dist
    if tp <= 0:
        return None

    if use_cooldown:
        _last_fire[ck] = bar_idx

    return _build_signal(
        pair, 'SHORT', 'short',
        entry, sl, tp, sl_dist, rr, sl_pct_actual, body_pct,
        psh, dist_to_psh, candles_15m, bar_idx,
    )


def _check_long(
    psl, sig_open, sig_close, sig_high, sig_low,
    trig_open, trig_close, trig_high, trig_low,
    pair, bar_idx,
    zone_pct, min_body_pct, sl_buffer_pct, max_sl_pct, min_sl_pct,
    rr, cooldown_bars, use_cooldown,
    candles_15m,
) -> Optional[dict]:
    """Check LONG: signal candle at PSL, trigger breaks its high."""
    # 1. Signal candle's LOW must be within ZONE_PCT% of PSL
    dist_to_psl = (psl - sig_low) / psl * 100
    if not (-zone_pct <= dist_to_psl <= zone_pct):
        return None

    # 2. Signal candle must be BULLISH (close > open)
    if sig_close <= sig_open:
        return None
    body_pct = (sig_close - sig_open) / sig_open * 100
    if body_pct < min_body_pct:
        return None

    # 3. Trigger candle closes ABOVE signal candle high → confirmed entry
    if trig_close <= sig_high:
        return None

    # 4. Cooldown
    ck = f"{pair}_LONG"
    if use_cooldown and bar_idx - _last_fire.get(ck, -999) < cooldown_bars:
        return None

    # 5. Build risk params
    entry  = trig_close
    sl     = sig_low * (1 - SL_BUFFER_PCT / 100)
    sl_dist = entry - sl
    if sl_dist <= 0:
        return None
    sl_pct_actual = sl_dist / entry * 100
    if sl_pct_actual > max_sl_pct or sl_pct_actual < min_sl_pct:
        return None
    tp = entry + rr * sl_dist
    if tp <= 0:
        return None

    if use_cooldown:
        _last_fire[f"{pair}_LONG"] = bar_idx

    return _build_signal(
        pair, 'LONG', 'long',
        entry, sl, tp, sl_dist, rr, sl_pct_actual, body_pct,
        psl, dist_to_psl, candles_15m, bar_idx,
    )


def _build_signal(
    pair, direction, dir_label,
    entry, sl, tp, sl_dist, rr, sl_pct, body_pct,
    level_price, dist_to_level, candles_15m, bar_idx,
) -> dict:
    is_long = direction == 'LONG'
    now     = time.time()

    # Confidence scoring
    conf = 65   # base
    # Body strength
    if body_pct >= 1.5:  conf += 8
    elif body_pct >= 0.8: conf += 5
    elif body_pct >= 0.5: conf += 3
    # How precisely price hit the level (tighter = better)
    abs_dist = abs(dist_to_level)
    if abs_dist <= 0.1:  conf += 8
    elif abs_dist <= 0.3: conf += 5
    elif abs_dist <= 0.5: conf += 2
    # RR quality
    if rr >= 4.0: conf += 6
    elif rr >= 3.0: conf += 4
    # Volume on signal candle vs prior 20 bars
    if bar_idx >= 20:
        vols = np.array([float(c['volume']) for c in candles_15m[bar_idx-20:bar_idx]])
        sig_vol = float(candles_15m[bar_idx - 1]['volume'])
        vol_avg = float(np.mean(vols))
        if vol_avg > 0:
            vol_mult = sig_vol / vol_avg
            if vol_mult >= 2.0:  conf += 7
            elif vol_mult >= 1.5: conf += 4
            elif vol_mult >= 1.2: conf += 2
        else:
            vol_mult = 1.0
    else:
        vol_mult = 1.0

    conf = min(conf, 94)
    if 80 <= conf <= 84:
        conf = 79   # avoid dead zone

    tier = 'GOLDEN' if conf >= 80 else 'SILVER'

    # Trail: activates at TP (after TP cleared, step-up trail locks profit)
    trail_act = tp
    trail_gap = sl_dist * 0.5

    level_label = 'PSH' if not is_long else 'PSL'
    dir_emoji   = '📈' if is_long else '📉'
    reasons = [
        f"{dir_emoji} PDH/PDL Rejection: {pair} {'bounced off' if is_long else 'rejected at'} "
        f"prev-session {'low' if is_long else 'high'} ${level_price:.6g} ({dist_to_level:+.2f}%)",
        f"🕯️  Signal candle body {body_pct:.1f}% — reversal confirmed at {level_label}",
        f"✅ Trigger candle confirmed break — entry at ${entry:.6g}",
        f"🎯 SL={sl_pct:.1f}% | RR 1:{rr} | TP=${tp:.6g}",
    ]

    return {
        'id':            str(uuid.uuid4()),
        'pair':          pair,
        'timeframe':     '15m',
        'type':          direction,
        'tier':          tier,
        'confidence':    conf,
        'btc_aligned':   True,
        'reasons':       reasons,
        'entry':         float(round(entry, 8)),
        'stopLoss':      float(round(sl, 8)),
        'takeProfit':    float(round(tp, 8)),
        'riskReward':    rr,
        'trailActivate': float(round(trail_act, 8)),
        'trailDistance': float(round(trail_gap, 8)),
        'trailActivateR': 1.0,
        'trailDistanceR': 0.5 / rr,
        'timestamp':     int(now * 1000),
        'candleTime':    int(candles_15m[-1]['time']),
        'source':        'live',
        'setup_type':    'PDH_PDL_REJECTION',
        'indicators': {
            'rsi':              0.0,
            'rsi_4h':           None,
            'rsi_1d':           None,
            'emaStack':         'N/A',
            'macdCross':        False,
            'patterns':         [],
            'fvg':              None,
            'nearLevel':        float(round(level_price, 8)),
            'patternScore':     0,
            'fvgScore':         0,
            'structScore':      conf // 3,
            'adx':              0.0,
            'adx_strong':       False,
            'bb_pos':           0.0,
            'at_lower_bb':      False,
            'at_upper_bb':      False,
            'bb_squeeze':       False,
            'vol_delta_rising': is_long,
            'vol_delta_falling':not is_long,
            'btc_aligned':      True,
            'btc_mode':         'any',
            'setup_type':       'PDH_PDL_REJECTION',
            'body_pct':         float(round(body_pct, 2)),
            'dist_to_level':    float(round(dist_to_level, 3)),
            'vol_mult':         float(round(vol_mult, 2)),
            'sl_pct':           float(round(sl_pct, 3)),
            'level_price':      float(round(level_price, 8)),
            'level_label':      level_label,
            'strategy':         'PDH_PDL_REJECTION',
        },
    }


def clear_cooldowns():
    """Clear all cooldowns — call on engine restart."""
    _last_fire.clear()
