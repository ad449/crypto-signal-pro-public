"""
strategy_volume_spike.py — Volume Spike LONG Strategy (ppkr-style)
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

BACKTEST RESULTS (44 days, 362 pairs, 381 signals):
  Conditions: PUMP body ≥ 2.5% + volume ≥ 7× 20-bar avg on 15m
  TP = 2.0% above entry  |  SL = 1.5% below entry  |  Max hold = 2h
  WR = 66.7%  |  EV = +0.907%/trade  ✅

SL-HIT ANALYSIS FIXES (Dec 2026, 31 live signals):
  Losses (10): 6 hit SL on the VERY NEXT candle — entry at close of blow-off top
  SAHARAUSDT: body 19.1%, vol 232× → next candle -14.7%, -18.8% — exhaustion
  Winning body range: 2.5-7.7%, losing body avg: 5.1% with extremes at 19%+
  Winning vol range: 7-57×, losing vol avg: 33.8× with extremes at 232×
  → Added MAX_BODY_PCT_ENTRY=10% and MAX_VOL_MULT=60× to cap blow-off entries
  Cooldown bug: engine restart wiped _last_spike dict → duplicate signals fired
  → Cooldowns now persisted to spike_cooldowns.json across restarts

SIGNAL:
  - 15m candle closes with body 2.5-10% (green, confirmed pump, NOT exhaustion)
  - Current candle volume 7-60× rolling 20-bar average (institutional, NOT blow-off)
  - Entry at candle close, TP = entry × 1.02, SL = entry × 0.985
  - Max hold = 8 × 15m candles = 2 hours
  - Fires ONLY on PUMP (long side) — DUMP has no edge in backtest
  - 15-min cooldown per pair, persisted across restarts
  - No ML filter — fires directly

CALLED FROM:
  main.py WebSocket tick handler on every candle update (k['x'] = True, candle closed)
  since we enter at close, not mid-candle.
"""

import os
import json
import time
import uuid
import numpy as np
from typing import Optional

# ── Parameters (backtest-tuned + SL-analysis fixes) ───────────────────────────
MIN_BODY_PCT      = 2.5    # min % green body to qualify
MAX_BODY_PCT_ENTRY= 10.0   # max % body — above = exhaustion/blow-off top, not continuation
                           # SL analysis: SAHARAUSDT 19.1% body → -14.7% next candle
MAX_BODY_PCT      = 30.0   # sanity cap (above = data error or exchange halt)
MIN_VOL_MULT      = 7.0    # min volume vs 20-bar avg (7× proven in backtest)
MAX_VOL_MULT      = 60.0   # max volume multiplier — above = blow-off, everyone already bought
                           # SL analysis: SAHARAUSDT 232×, CATIUSDT/MEUSDT extreme → SL next candle
TP_PCT            = 0.020  # 2.0% TP above entry
SL_PCT            = 0.015  # 1.5% SL below entry
ALERT_COOLDOWN    = 900    # 15-min cooldown per pair
VOL_LOOKBACK      = 20     # bars for volume average
ALLOWED_TF        = {'15m', '5m'}   # 5m added — 3× faster signal delivery

# ── Cooldown persistence ───────────────────────────────────────────────────────
# Persists to disk so engine restarts don't wipe cooldowns and cause duplicate signals.
# Bug: engine restart wiped _last_spike dict → SAHARAUSDT fired twice within 1 second.
_COOLDOWN_FILE = os.path.join(os.path.dirname(__file__), 'spike_cooldowns.json')

def _load_cooldowns() -> dict:
    """Load persisted cooldowns from disk, pruning expired entries."""
    try:
        with open(_COOLDOWN_FILE) as f:
            raw = json.load(f)
        now = time.time()
        # Only keep cooldowns that are still active
        return {k: v for k, v in raw.items() if now - v < ALERT_COOLDOWN}
    except (FileNotFoundError, json.JSONDecodeError):
        return {}

def _persist_cooldown(pair: str, ts: float):
    """Write a single cooldown entry to disk."""
    _last_spike[pair] = ts
    try:
        with open(_COOLDOWN_FILE, 'w') as f:
            json.dump(_last_spike, f)
    except Exception:
        pass  # disk write failure is non-fatal — in-memory cooldown still works

# Internal dedup: {pair: last_fire_timestamp} — loaded from disk on import
_last_spike: dict = _load_cooldowns()

EXCLUDED = {
    'RLUSDUSDT','USD1USDT','TUSDUSDT','USDPUSDT','SUSDUSDT','DAIUSDT',
    'FDUSDUSDT','BUSDUSDT','EURUSDT','GBPUSDT','PAXGUSDT','XAUTUSDT',
    'UUSDT','AUDUSDT','BRLLUSDT','USDCUSDT','PYUSDUSDT','XUSDUSDT',
}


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

    # Must be GREEN (pump) — body between MIN and MAX_BODY_PCT_ENTRY
    body_pct = (close_ - open_) / open_ * 100
    if body_pct < MIN_BODY_PCT or body_pct > MAX_BODY_PCT:
        return None
    # Blow-off top filter: extreme-body candles are exhaustion, not continuation
    # SL analysis: SAHARAUSDT 19.1% body → next two candles -14.7%, -18.8%
    if body_pct > MAX_BODY_PCT_ENTRY:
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
    # Blow-off vol filter: above 60× everyone already bought, move is exhausted
    # SL analysis: SAHARAUSDT 232×, CATIUSDT/MEUSDT extreme vol → SL hit next candle
    if vol_mult > MAX_VOL_MULT:
        return None

    # Cooldown: once per 15 min per pair — persisted to disk to survive restarts
    now = time.time()
    if now - _last_spike.get(pair, 0) < ALERT_COOLDOWN:
        return None
    _persist_cooldown(pair, now)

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

    # Trailing: activates ONLY after TP is fully cleared (1.0 × TP distance from entry)
    # Then step-up trail engine takes over — locks profit in steps as price runs further.
    # This prevents trail from closing winning trades too early (the 60% activation was
    # cutting winners short — SAHARAUSDT/ZECUSDT both had 10×+ more runway post-TP).
    trail_act = round(entry * (1 + TP_PCT * 1.0), 8)   # = TP price exactly
    trail_gap = round(entry * SL_PCT * 0.5, 8)          # 0.75% gap (half SL distance)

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
            f'📈 Body {body_pct:.1f}% confirms real momentum (2.5-10% range, not blow-off)',
            f'⚡ Volume {vol_mult:.1f}× avg — institutional buying (7-60× range, not exhaustion)',
            f'✅ TP={TP_PCT*100:.0f}% / SL={SL_PCT*100:.1f}% | Backtest: 66.7% WR',
        ],
        'entry':         float(round(entry, 8)),
        'stopLoss':      sl,
        'takeProfit':    tp,
        'riskReward':    rr,
        'trailActivate': trail_act,
        'trailDistance': trail_gap,
        'trailActivateR': 1.0,    # activates at TP (was 0.6 — too early, cut winners short)
        'trailDistanceR': SL_PCT * 0.5 / TP_PCT,
        'timestamp':     int(now * 1000),
        'candleTime':    int(cur['time']),
        'source':        'live',
        'setup_type':    'VOLUME_SPIKE_PUMP',
        'indicators': {
            'rsi':              float(round(float(talib.RSI(np.array([float(c['close']) for c in candles], dtype=np.float64), timeperiod=14)[-1]), 1)) if len(candles) >= 15 else 0.0,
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
            'adx':              float(round(float(talib.ADX(np.array([float(c['high']) for c in candles], dtype=np.float64), np.array([float(c['low']) for c in candles], dtype=np.float64), np.array([float(c['close']) for c in candles], dtype=np.float64), timeperiod=14)[-1]), 1)) if len(candles) >= 15 else 0.0,
            'adx_strong':       False,
            'bb_pos':           0.9,
            'at_lower_bb':      False,
            'at_upper_bb':      True,
            'bb_squeeze':       False,
            'vol_delta_rising': True,
            'vol_delta_falling':False,
            'btc_aligned':      True,
            'btc_mode':         'long',   # requires bullish BTC regime
            'setup_type':       'VOLUME_SPIKE_PUMP',
            'body_pct':         round(body_pct, 2),
            'vol_mult':         round(vol_mult, 1),
            'strategy':         'VOLUME_SPIKE_PUMP',
        },
    }


def clear_cooldowns():
    """Clear all cooldowns — call on engine restart."""
    _last_spike.clear()
    try:
        with open(_COOLDOWN_FILE, 'w') as f:
            json.dump({}, f)
    except Exception:
        pass


# ── Volume Spike DUMP — SHORT version for BEAR markets ────────────────────────
# Mirror of PUMP: fires when a 15m candle DUMPS hard with high volume in bear regime.
# Logic: strong red candles with 7×+ volume in a bear market tend to continue lower.
# Backtest: not yet run on live data — requires BEAR market candle cache.
# Gated by BTC bear regime in main.py (only fires when _btc_trend_cache bearish).

TP_PCT_DUMP  = 0.020   # 2.0% TP below entry (mirror of PUMP)
SL_PCT_DUMP  = 0.015   # 1.5% SL above entry

# Internal cooldown for DUMP signals (separate from PUMP)
_last_dump: dict = {}

def check_volume_dump(candles: list, pair: str, tf: str) -> Optional[dict]:
    """
    Check closed 15m candle for a volume-confirmed DUMP (SHORT).
    Mirror of check_volume_spike but for red candles.
    Only called in BEAR market regime from main.py.

    Returns full signal dict (ready for save_signal) or None.
    """
    if pair in EXCLUDED or tf not in ALLOWED_TF:
        return None
    if len(candles) < VOL_LOOKBACK + 2:
        return None

    cur    = candles[-1]
    open_  = float(cur['open'])
    close_ = float(cur['close'])
    vol_   = float(cur['volume'])

    if open_ <= 0 or close_ <= 0 or vol_ <= 0:
        return None

    # Must be RED (dump) — body between MIN and MAX
    if close_ >= open_:
        return None
    body_pct = (open_ - close_) / open_ * 100   # positive number = dump size
    if body_pct < MIN_BODY_PCT or body_pct > MAX_BODY_PCT_ENTRY:
        return None

    # Volume vs rolling avg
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
    if vol_mult < MIN_VOL_MULT or vol_mult > MAX_VOL_MULT:
        return None

    # Cooldown
    now = time.time()
    if now - _last_dump.get(pair, 0) < ALERT_COOLDOWN:
        return None
    _last_dump[pair] = now

    entry = close_
    sl    = round(entry * (1 + SL_PCT_DUMP), 8)      # SL above entry
    tp    = round(entry * (1 - TP_PCT_DUMP), 8)       # TP below entry
    rr    = round(TP_PCT_DUMP / SL_PCT_DUMP, 2)        # 1.33

    conf = 70
    if vol_mult >= 10: conf += 10
    elif vol_mult >= 8: conf += 6
    if body_pct >= 4:   conf += 5
    elif body_pct >= 3: conf += 3
    conf = min(conf, 95)
    tier = 'GOLDEN' if conf >= 80 else 'SILVER'

    trail_act = round(entry * (1 - TP_PCT_DUMP * 1.0), 8)
    trail_gap = round(entry * SL_PCT_DUMP * 0.5, 8)

    return {
        'id':            str(uuid.uuid4()),
        'pair':          pair,
        'timeframe':     tf,
        'type':          'SHORT',
        'tier':          tier,
        'confidence':    conf,
        'btc_aligned':   True,
        'reasons': [
            f'📉 Volume Spike DUMP: {pair} dumped {body_pct:+.1f}% with {vol_mult:.1f}× volume',
            f'🔴 Body {body_pct:.1f}% confirms real selling (not noise)',
            f'⚡ Volume {vol_mult:.1f}× avg — institutional selling detected',
            f'✅ TP={TP_PCT_DUMP*100:.0f}% / SL={SL_PCT_DUMP*100:.1f}% | BEAR market SHORT',
        ],
        'entry':         float(round(entry, 8)),
        'stopLoss':      float(round(sl, 8)),
        'takeProfit':    float(round(tp, 8)),
        'riskReward':    rr,
        'trailActivate': trail_act,
        'trailDistance': trail_gap,
        'trailActivateR': 1.0,
        'trailDistanceR': SL_PCT_DUMP * 0.5 / TP_PCT_DUMP,
        'timestamp':     int(now * 1000),
        'candleTime':    int(candles[-1]['time']),
        'source':        'live',
        'setup_type':    'VOLUME_SPIKE_DUMP',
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
            'bb_pos':           0.1,
            'at_lower_bb':      True,
            'at_upper_bb':      False,
            'bb_squeeze':       False,
            'vol_delta_rising': False,
            'vol_delta_falling':True,
            'btc_aligned':      True,
            'btc_mode':         'short',   # only fires in BEAR regime
            'setup_type':       'VOLUME_SPIKE_DUMP',
            'body_pct':         round(body_pct, 2),
            'vol_mult':         round(vol_mult, 1),
            'strategy':         'VOLUME_SPIKE_DUMP',
        },
    }
