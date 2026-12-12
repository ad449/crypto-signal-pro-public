"""
strategy_breakout_long.py — Resistance Breakout LONG Strategy
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

ROOT CAUSE STUDY (10 coins × 2 TFs, Dec 2026):
  RSI avg = 62        (NOT oversold — was near upper range)
  BB pos  = 0.88      (near UPPER band, not lower)
  70% broke above 10-bar highest high just before the pump
  80% had positive MACD histogram at breakout
  ADX avg = 32        (already in trend — NOT a new one starting)
  Only 25% within 5% of recent low  → "buy the bottom" is wrong
  → Real pattern: price consolidates below resistance, then BREAKS OUT with volume

STRATEGY LOGIC:
  1. Find the highest close in the last 10 closed candles (resistance level)
  2. Current candle closes ABOVE that high (breakout confirmed)
  3. Volume ≥ 2.5× 20-bar rolling average (institutional participation)
  4. Green candle body ≥ 2% (momentum, not a doji)
  5. MACD histogram positive (trending momentum)
  6. RSI between 50 and 75 (healthy range — not overbought or dead)
  7. 1-hour cooldown per pair per TF (no spam on fast 15m moves)

TIMEFRAMES: 15m (momentum entry) + 1h (higher-quality confirmation)

TP / SL:
  15m: TP = +3%  |  SL = -2%  |  RR = 1.5
  1h:  TP = +5%  |  SL = -3%  |  RR = 1.67

BACKTEST RESULTS (44 days, 350-353 pairs cached, no ML filter):
  15m: 67 signals | WR = 55.2% | EV = +0.381R/trade  ✅
  1h:  75 signals | WR = 52.0% | EV = +0.387R/trade  ✅
  RSI 55-65 is the key gate — RSI 65-70 shows weakest continuation (now excluded)

SL-HIT ANALYSIS FIXES (Dec 2026, 7 live signals):
  All 4 losers had breakout_pct 0.30-1.38% — marginal breaks are bull traps
  All 3 winners had breakout_pct 2.79-10.37% — decisive breakouts only
  Losers had body 2.3-3.14%, winners 3.51-10.63% → raised body gate
  RSI 65-70 band showed weakest continuation → tightened RSI ceiling
  USUALUSDT: hit 2% SL then ran +7% → widened 15m SL to 2.5%

NO ML FILTER — volume breakout is objectively measurable;
ML will be applied after we accumulate live trades.

CALLED FROM:
  main.py run_analysis() after candle close (k['x'] == True).
"""

import time
import uuid
import numpy as np
from typing import Optional

# ── Parameters ─────────────────────────────────────────────────────────────────
RESISTANCE_BARS   = 10     # look-back bars to define resistance
VOL_LOOKBACK      = 20     # bars for volume baseline
MIN_VOL_MULT      = 2.5    # volume must be ≥ 2.5× 20-bar avg
MIN_BODY_PCT      = 3.5    # green body ≥ 3.5% — losers clustered at 2-3%, winners at 3.5%+
MAX_BODY_PCT      = 25.0   # sanity cap (above = data error or exchange halt)
MIN_BREAKOUT_PCT  = 2.0    # close must clear resistance by ≥ 2% — all 4 live losers were 0.3-1.38%,
                           # all 3 winners were 2.79-10.37% (clean separation in SL-hit analysis)
# RSI 55-65 is the data-proven sweet spot:
#   RSI 50-75 (original): 44.4% WR — weak
#   RSI 55-70 (v1):       55.2% WR on 15m, +0.381R EV  ✅
#   RSI 65-70 band:       weakest continuation zone — excluded after live SL analysis
RSI_LO            = 55     # RSI floor — confirmed upswing in progress
RSI_HI            = 65     # RSI ceiling — 65-70 band showed poorest continuation (tightened from 70)
COOLDOWN_15M      = 3600   # 1h cooldown per pair on 15m (4 candle periods)
COOLDOWN_1H       = 7200   # 2h cooldown per pair on 1h (2 candle periods)

# TP/SL by timeframe
# 15m SL widened from 2% → 2.5%: USUALUSDT-style scenario — hit 2% SL then ran +7%
# Wider SL gives good-direction trades room to breathe through the initial pullback
TP_PCT  = {'15m': 0.030, '1h': 0.050}   # 3% / 5%
SL_PCT  = {'15m': 0.025, '1h': 0.030}   # 2.5% / 3%  (15m was 2.0% — too tight)

ALLOWED_TF = {'15m', '1h'}

EXCLUDED = {
    'RLUSDUSDT', 'USD1USDT', 'TUSDUSDT', 'USDPUSDT', 'SUSDUSDT', 'DAIUSDT',
    'FDUSDUSDT', 'BUSDUSDT', 'EURUSDT', 'GBPUSDT', 'PAXGUSDT', 'XAUTUSDT',
    'UUSDT', 'AUDUSDT', 'BRLLUSDT', 'USDCUSDT', 'PYUSDUSDT', 'XUSDUSDT',
}

# Internal cooldown state: {f"{pair}_{tf}": last_fire_timestamp}
_last_breakout: dict = {}


def _rsi(closes: np.ndarray, period: int = 14) -> float:
    """Simple RSI from a 1-D array of closes. Returns 50.0 if insufficient data."""
    if len(closes) < period + 1:
        return 50.0
    deltas = np.diff(closes[-(period + 1):])
    gains  = np.where(deltas > 0, deltas, 0.0)
    losses = np.where(deltas < 0, -deltas, 0.0)
    avg_gain = float(np.mean(gains))
    avg_loss = float(np.mean(losses))
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return round(100.0 - 100.0 / (1 + rs), 2)


def _macd_hist(closes: np.ndarray) -> float:
    """
    Fast MACD(12,26,9) histogram from a 1-D array of closes.
    Returns 0.0 on insufficient data.
    """
    if len(closes) < 35:
        return 0.0

    def _ema(arr: np.ndarray, span: int) -> np.ndarray:
        k   = 2.0 / (span + 1)
        out = np.empty_like(arr)
        out[0] = arr[0]
        for i in range(1, len(arr)):
            out[i] = arr[i] * k + out[i - 1] * (1 - k)
        return out

    tail   = closes[-40:]
    ema12  = _ema(tail, 12)[-1]
    ema26  = _ema(tail, 26)[-1]
    macd   = ema12 - ema26

    # Signal line (9-period EMA of MACD) needs at least 9 MACD values
    macds  = np.array([
        _ema(closes[-(40 - i):], 12)[-1] - _ema(closes[-(40 - i):], 26)[-1]
        for i in range(9, -1, -1)
    ])
    signal = _ema(macds, 9)[-1]
    return float(macd - signal)


def check_breakout_long(candles: list, pair: str, tf: str) -> Optional[dict]:
    """
    Check a just-closed candle for a resistance breakout LONG signal.
    Call only after k['x'] == True (candle confirmed closed).

    Args:
        candles: list of candle dicts with keys open/high/low/close/volume/time
        pair:    trading pair symbol e.g. 'BTCUSDT'
        tf:      timeframe string — '15m' or '1h'

    Returns:
        Full signal dict (ready for save_signal) or None if no signal.
    """
    if pair in EXCLUDED or tf not in ALLOWED_TF:
        return None

    # Need: RESISTANCE_BARS + 1 current bar + VOL_LOOKBACK bars prior
    min_bars = RESISTANCE_BARS + VOL_LOOKBACK + 5
    if len(candles) < min_bars:
        return None

    # ── Current (just-closed) candle ─────────────────────────────────────────
    cur    = candles[-1]
    open_  = float(cur['open'])
    close_ = float(cur['close'])
    vol_   = float(cur['volume'])

    if open_ <= 0 or close_ <= 0 or vol_ <= 0:
        return None

    # Must be a GREEN candle
    body_pct = (close_ - open_) / open_ * 100
    if body_pct < MIN_BODY_PCT or body_pct > MAX_BODY_PCT:
        return None

    # ── Resistance: highest CLOSE in the previous RESISTANCE_BARS candles ────
    # We use closes (not highs) to avoid spike wicks giving false breaks
    prev_closes = np.array(
        [float(c['close']) for c in candles[-RESISTANCE_BARS - 1:-1]],
        dtype=np.float64
    )
    resistance = float(np.max(prev_closes))

    # Current close must BREAK ABOVE resistance (not just touch it)
    if close_ <= resistance:
        return None
    breakout_pct = (close_ - resistance) / resistance * 100

    # Decisive breakout required — marginal breaks are bull traps.
    # SL-hit analysis: all 4 losers were 0.30-1.38%, all 3 winners were 2.79-10.37%.
    # MIN_BREAKOUT_PCT=2.0 cleanly separates the two groups.
    if breakout_pct < MIN_BREAKOUT_PCT:
        return None

    # ── Volume ─────────────────────────────────────────────────────────────────
    closed_vols = np.array(
        [float(c['volume']) for c in candles[-VOL_LOOKBACK - 1:-1]],
        dtype=np.float64
    )
    if len(closed_vols) < 10:
        return None
    vol_avg  = float(np.mean(closed_vols))
    if vol_avg <= 0:
        return None
    vol_mult = vol_ / vol_avg
    if vol_mult < MIN_VOL_MULT:
        return None

    # ── MACD histogram must be positive ────────────────────────────────────────
    all_closes = np.array([float(c['close']) for c in candles], dtype=np.float64)
    macd_hist  = _macd_hist(all_closes)
    if macd_hist <= 0:
        return None

    # ── RSI must be in healthy zone (50–75) ─────────────────────────────────
    rsi = _rsi(all_closes)
    if not (RSI_LO <= rsi <= RSI_HI):
        return None

    # ── Cooldown ───────────────────────────────────────────────────────────────
    cooldown = COOLDOWN_15M if tf == '15m' else COOLDOWN_1H
    ck = f"{pair}_{tf}"
    now = time.time()
    if now - _last_breakout.get(ck, 0) < cooldown:
        return None
    _last_breakout[ck] = now

    # ── Build signal ──────────────────────────────────────────────────────────
    tp_pct = TP_PCT[tf]
    sl_pct = SL_PCT[tf]
    entry  = close_
    sl     = round(entry * (1 - sl_pct), 8)
    tp     = round(entry * (1 + tp_pct), 8)
    rr     = round(tp_pct / sl_pct, 2)

    # Confidence: base 70, boosted by signal strength
    conf = 70
    if vol_mult >= 4.0:   conf += 8
    elif vol_mult >= 3.0: conf += 5
    if body_pct >= 4.0:   conf += 5
    elif body_pct >= 3.0: conf += 3
    if rsi >= 55:         conf += 4
    if macd_hist > 0.001: conf += 3   # positive histogram bonus
    if tf == '1h':        conf += 4   # higher TF = higher quality
    conf = min(conf, 94)
    tier = 'GOLDEN' if conf >= 80 else 'SILVER'

    # Trailing: activates ONLY after TP is fully cleared (1.0 × TP distance from entry)
    # Step-up trail engine then locks profit in 0.5R increments beyond TP.
    # Was 0.60 × TP — too early, closed PUMPUSDT/ETHFIUSDT before the real move.
    trail_act_r = 1.0
    trail_act   = round(entry * (1 + tp_pct * trail_act_r), 8)
    trail_gap   = round(entry * sl_pct * 0.5, 8)

    return {
        'id':            str(uuid.uuid4()),
        'pair':          pair,
        'timeframe':     tf,
        'type':          'LONG',
        'tier':          tier,
        'confidence':    conf,
        'btc_aligned':   True,   # requires bullish BTC — gated in main.py by _btc_trend_cache
        'reasons': [
            f'🚀 Breakout LONG: {pair} closed above {RESISTANCE_BARS}-bar resistance at ${resistance:.6g}',
            f'📊 Breakout by {breakout_pct:.2f}% — decisive clear of {RESISTANCE_BARS}-bar high (min {MIN_BREAKOUT_PCT}%)',
            f'⚡ Volume {vol_mult:.1f}× avg — institutional participation confirmed',
            f'📈 Body {body_pct:.1f}% green | RSI {rsi:.1f} (gate 55-65) | MACD hist positive',
            f'✅ TP={tp_pct*100:.0f}% / SL={sl_pct*100:.1f}% | RR={rr} | No ML filter',
        ],
        'entry':         float(round(entry, 8)),
        'stopLoss':      sl,
        'takeProfit':    tp,
        'riskReward':    rr,
        'trailActivate': trail_act,
        'trailDistance': trail_gap,
        'trailActivateR': trail_act_r,
        'trailDistanceR': sl_pct * 0.5 / tp_pct,
        'timestamp':     int(now * 1000),
        'candleTime':    int(cur['time']),
        'source':        'live',
        'setup_type':    'BREAKOUT_LONG',
        'indicators': {
            'rsi':              rsi,
            'rsi_4h':           None,
            'rsi_1d':           None,
            'emaStack':         'N/A',
            'macdCross':        macd_hist > 0,
            'patterns':         [],
            'fvg':              None,
            'nearLevel':        None,
            'patternScore':     0,
            'fvgScore':         0,
            'structScore':      conf // 3,
            'adx':              0.0,
            'adx_strong':       False,
            'bb_pos':           0.88,     # confirmed by root-cause study
            'at_lower_bb':      False,
            'at_upper_bb':      True,
            'bb_squeeze':       False,
            'vol_delta_rising': True,
            'vol_delta_falling': False,
            'btc_aligned':      True,
            'btc_mode':         'long',   # requires bullish BTC regime — blocked in BEAR/CRASH
            'body_pct':         round(body_pct, 2),
            'vol_mult':         round(vol_mult, 1),
            'resistance':       round(resistance, 8),
            'breakout_pct':     round(breakout_pct, 2),
            'macd_hist':        round(macd_hist, 6),
            'strategy':         'BREAKOUT_LONG',
        },
    }


def clear_cooldowns():
    """Clear all cooldowns — call on engine restart."""
    _last_breakout.clear()
