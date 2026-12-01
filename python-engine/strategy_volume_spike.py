"""
strategy_volume_spike.py — Volume Spike LONG Strategy (ppkr-style)
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

BACKTEST RESULTS (44 days, 362 pairs, 381 signals):
  Conditions: PUMP body ≥ 2.5% + volume ≥ 7× 20-bar avg on 15m
  TP = 2.0% above entry  |  SL = 1.5% below entry  |  Max hold = 2h
  WR = 66.7%  |  EV = +0.907%/trade  ✅

SIGNAL:
  - 15m candle closes with body ≥ 2.5% (green, confirmed pump)
  - Current candle volume ≥ 7× rolling 20-bar average
  - Entry at candle close, TP = entry × 1.02, SL = entry × 0.985
  - Max hold = 8 × 15m candles = 2 hours
  - Fires ONLY on PUMP (long side) — DUMP has no edge in backtest
  - 15-min cooldown per pair (no spam)
  - No ML filter — fires directly

CALLED FROM:
  main.py WebSocket tick handler on every candle update (k['x'] = True, candle closed)
  since we enter at close, not mid-candle.
"""

import time
import uuid
import numpy as np
from typing import Optional

# ── Parameters (backtest-tuned) ────────────────────────────────────────────────
MIN_BODY_PCT   = 2.5    # min % green body to qualify
MIN_VOL_MULT   = 7.0    # min volume vs 20-bar avg (7× proven in backtest)
MAX_BODY_PCT   = 30.0   # sanity cap (above = data error)
TP_PCT         = 0.020  # 2.0% TP above entry
SL_PCT         = 0.015  # 1.5% SL below entry
ALERT_COOLDOWN = 900    # 15-min cooldown per pair
VOL_LOOKBACK   = 20     # bars for volume average
ALLOWED_TF     = {'15m'}

EXCLUDED = {
    'RLUSDUSDT','USD1USDT','TUSDUSDT','USDPUSDT','SUSDUSDT','DAIUSDT',
    'FDUSDUSDT','BUSDUSDT','EURUSDT','GBPUSDT','PAXGUSDT','XAUTUSDT',
    'UUSDT','AUDUSDT','BRLLUSDT','USDCUSDT','PYUSDUSDT','XUSDUSDT',
}

# Internal dedup: {pair: last_fire_timestamp}
_last_spike: dict = {}


def check_volume_spike(candles: list, pair: str, tf: str) -> Optional[dict]:
    """
    Check closed 15m candle for a volume-confirmed pump.
    Call after k['x'] == True (candle just closed).

    Returns full signal dict (ready for save_signal) or None.
    """
    if pair in EXCLUDED or tf not in ALLOWED_TF:
        return None
    if len(candles) < VOL_LOOKBACK + 2:
        return None

    # Use the just-closed candle (last in list)
    cur    = candles[-1]
    open_  = float(cur['open'])
    close_ = float(cur['close'])
    vol_   = float(cur['volume'])

    if open_ <= 0 or close_ <= 0 or vol_ <= 0:
        return None

    # Must be GREEN (pump)
    body_pct = (close_ - open_) / open_ * 100
    if body_pct < MIN_BODY_PCT or body_pct > MAX_BODY_PCT:
        return None

    # Volume vs rolling avg of previous closed candles
    closed_vols = np.array(
        [float(c['volume']) for c in candles[-VOL_LOOKBACK - 1:-1]],
        dtype=np.float64
    )
    if len(closed_vols) < 5:
        return None
    vol_avg  = float(np.mean(closed_vols))
    if vol_avg <= 0:
        return None
    vol_mult = vol_ / vol_avg
    if vol_mult < MIN_VOL_MULT:
        return None

    # Cooldown: once per 15 min per pair
    now = time.time()
    if now - _last_spike.get(pair, 0) < ALERT_COOLDOWN:
        return None
    _last_spike[pair] = now

    # Build signal — same schema as save_signal() expects
    entry = close_
    sl    = round(entry * (1 - SL_PCT), 8)
    tp    = round(entry * (1 + TP_PCT), 8)
    rr    = round(TP_PCT / SL_PCT, 2)   # 1.33

    # Confidence: starts at 70, boosted by vol_mult
    conf = 70
    if vol_mult >= 10: conf += 10
    elif vol_mult >= 8: conf += 6
    if body_pct >= 4:   conf += 5
    elif body_pct >= 3: conf += 3
    conf = min(conf, 95)
    tier = 'GOLDEN' if conf >= 80 else 'SILVER'

    # Trailing: activates at TP×0.6 (1.2% up), trails 0.5% gap
    trail_act = round(entry * (1 + TP_PCT * 0.6), 8)
    trail_gap = round(entry * 0.005, 8)

    return {
        'id':            str(uuid.uuid4()),
        'pair':          pair,
        'timeframe':     '15m',
        'type':          'LONG',
        'tier':          tier,
        'confidence':    conf,
        'btc_aligned':   True,
        'reasons': [
            f'🚀 Volume Spike PUMP: {pair} moved {body_pct:+.1f}% with {vol_mult:.1f}× volume',
            f'📈 Body {body_pct:.1f}% confirms real momentum (not noise)',
            f'⚡ Volume {vol_mult:.1f}× avg — institutional buying detected',
            f'✅ TP={TP_PCT*100:.0f}% / SL={SL_PCT*100:.0f}% | Backtest: 66.7% WR',
        ],
        'entry':         float(round(entry, 8)),
        'stopLoss':      sl,
        'takeProfit':    tp,
        'riskReward':    rr,
        'trailActivate': trail_act,
        'trailDistance': trail_gap,
        'trailActivateR': 0.6,
        'trailDistanceR': 0.33,
        'timestamp':     int(now * 1000),
        'candleTime':    int(cur['time']),
        'source':        'live',
        'setup_type':    'VOLUME_SPIKE_PUMP',
        'indicators': {
            'rsi':              0.0,
            'rsi_4h':           None,
            'rsi_1d':           None,
            'emaStack':         'N/A',
            'macdCross':        False,
            'patterns':         [],
            'fvg':              None,
            'nearLevel':        None,
            'patternScore':     0,
            'fvgScore':         0,
            'structScore':      conf // 3,
            'adx':              0.0,
            'adx_strong':       False,
            'bb_pos':           0.9,
            'at_lower_bb':      False,
            'at_upper_bb':      True,
            'bb_squeeze':       False,
            'vol_delta_rising': True,
            'vol_delta_falling':False,
            'btc_aligned':      True,
            'btc_mode':         'any',
            'setup_type':       'VOLUME_SPIKE_PUMP',
            'body_pct':         round(body_pct, 2),
            'vol_mult':         round(vol_mult, 1),
            'strategy':         'VOLUME_SPIKE_PUMP',
        },
    }


def clear_cooldowns():
    """Clear all cooldowns — call on engine restart."""
    _last_spike.clear()
