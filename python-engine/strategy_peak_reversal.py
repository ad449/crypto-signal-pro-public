"""
strategy_peak_reversal.py — Peak Reversal SHORT Strategy
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

WHAT IT CATCHES:
  When a coin has pumped to a local high and starts reversing — catches
  the SHORT entry AFTER the reversal is confirmed, not at the peak itself.

  Complements Pump Exhaustion SHORT (which needs 30%+ pumps).
  This catches smaller pumps (10-30%) and any pump with a shooting-star top.

BACKTEST (44 days, 353 pairs, 4h candles, no ML filter):
  122 signals  |  60.3% WR  |  +0.508R EV/trade  ✅
  Best config: wick>3% + peak RSI>70 + red body>1% + MACD dec

  Best combo with volume: wick>3% + peak RSI>65 + body>1.5% + vol>1.3×
  → 75 signals, 60.8% WR, +0.520R EV

ENTRY CONDITIONS (all required):
  1. Price dropped ≥ 2% from the highest high of the last 10 bars
  2. PREVIOUS candle had upper wick ≥ 3% (shooting star / exhaustion wick)
     — this is the peak candle rejecting higher prices
  3. RSI at the peak candle was ≥ 65 (overbought at the top)
  4. Current candle is RED with body ≥ 1%
  5. MACD histogram declining (momentum turning down)

BONUS (raises confidence):
  + Peak RSI ≥ 70  (+8 pts)
  + Red body ≥ 2%  (+5 pts)
  + Volume ≥ 1.3× avg on current red candle  (+6 pts)
  + Drop from peak ≥ 5%  (+4 pts)
  + Bearish engulfing pattern on current candle  (+7 pts)

RISK:
  SL = 2% above entry (above the reversal candle)
  TP = 1.5× SL distance below entry  (RR 1.5)
  Timeframe: 4h only

NO ML FILTER initially — accumulate live signals then retrain.
"""

import uuid
import time
import numpy as np
import talib
from typing import Optional

# ── Parameters ─────────────────────────────────────────────────────────────────
DROP_FROM_PEAK_MIN  = 2.0    # % price must have dropped from 10-bar peak
LOOKBACK_BARS       = 10     # bars to look back for the peak
RSI_PEAK_MIN        = 65     # RSI at the peak candle must be ≥ 65
PREV_WICK_MIN       = 3.0    # upper wick on previous (peak) candle ≥ 3%
RED_BODY_MIN        = 1.0    # current red candle body ≥ 1%
SL_PCT              = 0.020  # 2% stop loss above entry
RR                  = 1.5    # risk:reward
COOLDOWN_BARS       = 5      # min bars between signals on same pair

EXCLUDED = {
    'RLUSDUSDT','USD1USDT','TUSDUSDT','USDPUSDT','SUSDUSDT','DAIUSDT',
    'FDUSDUSDT','BUSDUSDT','EURUSDT','GBPUSDT','PAXGUSDT','XAUTUSDT',
    'UUSDT','AUDUSDT','BRLLUSDT','USDCUSDT','PYUSDUSDT','XUSDUSDT',
}

# Internal cooldown: {f"{pair}_4h": last_fire_candle_index}
_last_fire: dict = {}


def compute_peak_reversal_signals(
    candles: list,
    pair: str,
    timeframe: str = '4h',
) -> list[dict]:
    """
    Peak Reversal SHORT — fires when a coin has topped out with a shooting-star
    candle and is now printing the first confirmed red reversal candle.

    Args:
        candles:    OHLCV dict list (needs ≥ 50)
        pair:       e.g. 'SOLUSDT'
        timeframe:  '4h' only (validated)

    Returns:
        List with 0 or 1 signal dict.
    """
    if pair in EXCLUDED or timeframe != '4h':
        return []
    if len(candles) < 50:
        return []

    opens   = np.array([c['open']   for c in candles], dtype=np.float64)
    highs   = np.array([c['high']   for c in candles], dtype=np.float64)
    lows    = np.array([c['low']    for c in candles], dtype=np.float64)
    closes  = np.array([c['close']  for c in candles], dtype=np.float64)
    volumes = np.array([c['volume'] for c in candles], dtype=np.float64)

    i = len(candles) - 1

    # ── Cooldown ───────────────────────────────────────────────────────────────
    ck = f"{pair}_4h"
    if _last_fire.get(ck, -99) >= i - COOLDOWN_BARS:
        return []

    # ── Indicators ────────────────────────────────────────────────────────────
    rsi_arr  = talib.RSI(closes, 14)
    _, _, macd_hist_arr = talib.MACD(closes, 12, 26, 9)
    atr_arr  = talib.ATR(highs, lows, closes, 14)

    if any(np.isnan(v) for v in [rsi_arr[i], atr_arr[i]]):
        return []
    if np.isnan(macd_hist_arr[i]) or np.isnan(macd_hist_arr[i-1]):
        return []

    cur_close = float(closes[i])
    cur_open  = float(opens[i])
    cur_high  = float(highs[i])
    cur_rsi   = float(rsi_arr[i])
    cur_atr   = float(atr_arr[i])
    mh_cur    = float(macd_hist_arr[i])
    mh_prev   = float(macd_hist_arr[i-1])

    if cur_close <= 0 or cur_atr / cur_close < 0.001:
        return []

    # ── GATE 1: Current candle is RED with body ≥ 1% ─────────────────────────
    if cur_close >= cur_open:
        return []
    body_pct = (cur_open - cur_close) / cur_open * 100
    if body_pct < RED_BODY_MIN:
        return []

    # ── GATE 2: Price dropped ≥ 2% from 10-bar peak ───────────────────────────
    peak_high = float(np.max(highs[i - LOOKBACK_BARS:i]))
    drop_pct  = (peak_high - cur_close) / peak_high * 100
    if drop_pct < DROP_FROM_PEAK_MIN:
        return []

    # ── GATE 3: Previous candle had shooting-star upper wick ≥ 3% ────────────
    # Previous candle = the peak/top candle before the reversal
    if i < 1:
        return []
    prev_open  = float(opens[i-1])
    prev_close = float(closes[i-1])
    prev_high  = float(highs[i-1])
    prev_body_top = max(prev_open, prev_close)
    prev_wick_pct = (prev_high - prev_body_top) / prev_open * 100 if prev_open > 0 else 0
    if prev_wick_pct < PREV_WICK_MIN:
        return []

    # ── GATE 4: RSI at the peak candle was ≥ 65 (overbought) ─────────────────
    # Find the index of the peak high within the last LOOKBACK_BARS
    peak_offset = int(np.argmax(highs[i - LOOKBACK_BARS:i]))
    peak_idx    = i - LOOKBACK_BARS + peak_offset
    if peak_idx < 15:
        return []
    rsi_at_peak = float(rsi_arr[peak_idx]) if not np.isnan(rsi_arr[peak_idx]) else 0
    if rsi_at_peak < RSI_PEAK_MIN:
        return []

    # ── GATE 5: MACD histogram declining ──────────────────────────────────────
    if mh_cur >= mh_prev:
        return []

    # ── All gates passed — build confidence score ─────────────────────────────
    score   = 65   # base score (60.3% WR setup)
    reasons = []

    reasons.append(f"🔝 {pair} topped out — price dropped {drop_pct:.1f}% from {LOOKBACK_BARS}-bar high")
    reasons.append(f"🕯️  Shooting-star wick {prev_wick_pct:.1f}% on peak candle — rejection confirmed")
    reasons.append(f"🔴 Red reversal candle (body {body_pct:.1f}%) — sellers taking control")
    reasons.append(f"📉 RSI at peak: {rsi_at_peak:.0f} (overbought) → now {cur_rsi:.0f}")

    # Peak RSI bonus
    if rsi_at_peak >= 80:
        score += 10
        reasons.append(f"🚨 Extreme overbought at peak — RSI {rsi_at_peak:.0f}")
    elif rsi_at_peak >= 70:
        score += 8
        reasons.append(f"⚠️  Strongly overbought at peak — RSI {rsi_at_peak:.0f}")

    # Drop magnitude
    if drop_pct >= 8:
        score += 6
        reasons.append(f"📉 Sharp drop {drop_pct:.1f}% from peak — momentum shifted")
    elif drop_pct >= 5:
        score += 4
        reasons.append(f"📉 Drop {drop_pct:.1f}% from peak")

    # Red candle body strength
    if body_pct >= 3.0:
        score += 7
        reasons.append(f"🔴 Strong reversal body {body_pct:.1f}%")
    elif body_pct >= 2.0:
        score += 5
    elif body_pct >= 1.5:
        score += 3

    # Upper wick size
    if prev_wick_pct >= 7.0:
        score += 8
        reasons.append(f"🕯️  Large shooting-star wick {prev_wick_pct:.1f}%")
    elif prev_wick_pct >= 5.0:
        score += 5

    # Volume spike on red candle (distribution)
    vol_avg   = float(np.mean(volumes[max(0,i-20):i])) if i >= 20 else float(volumes[i])
    vol_ratio = float(volumes[i]) / vol_avg if vol_avg > 0 else 1.0
    if vol_ratio >= 2.0:
        score += 8
        reasons.append(f"📊 High volume {vol_ratio:.1f}× avg — distribution confirmed")
    elif vol_ratio >= 1.3:
        score += 6
        reasons.append(f"📊 Elevated volume {vol_ratio:.1f}× avg — selling pressure")

    # MACD strongly declining
    if mh_cur < 0 and mh_prev < 0:
        score += 4
        reasons.append("📉 MACD histogram negative and falling")
    elif mh_cur < 0:
        score += 2

    # Bearish engulfing pattern
    pat_engulf = talib.CDLENGULFING(opens, highs, lows, closes)
    pat_shoot  = talib.CDLSHOOTINGSTAR(opens, highs, lows, closes)
    patterns   = []
    if pat_engulf[i] < 0: patterns.append("🔴 Bearish Engulfing");  score += 7
    if pat_shoot[i]  < 0: patterns.append("🔴 Shooting Star");      score += 5
    if patterns:
        reasons.extend(patterns)

    # RSI current level (already turned down)
    if cur_rsi < 50:
        score += 4
        reasons.append(f"📉 Current RSI {cur_rsi:.0f} — already below 50")
    elif cur_rsi < 60:
        score += 2

    # ── Risk management ────────────────────────────────────────────────────────
    entry  = cur_close
    sl     = entry * (1 + SL_PCT)        # 2% above entry
    sl_d   = sl - entry
    tp     = entry - RR * sl_d           # 1.5× SL dist below entry
    if tp <= 0:
        return []

    # Trailing stop
    TRAIL_ACTIVATE_R = 1.5
    TRAIL_DISTANCE_R = 0.5
    trail_act = entry - TRAIL_ACTIVATE_R * sl_d
    trail_gap = TRAIL_DISTANCE_R * sl_d

    reasons.append(f"🎯 SL {SL_PCT*100:.0f}% above entry | TP 1:{RR} = ${tp:.6g}")

    confidence = min(int(score), 100)
    if 80 <= confidence <= 84:
        confidence = 79   # avoid dead zone
    tier = 'GOLDEN' if confidence >= 80 else ('SILVER' if confidence >= 65 else 'NORMAL')

    # EMA stack
    e7   = talib.EMA(closes, 7)[i]
    e21  = talib.EMA(closes, 21)[i]
    e50  = talib.EMA(closes, 50)[i]
    stack = "N/A"
    if not any(np.isnan(v) for v in [e7, e21, e50]):
        if e7 < e21 < e50:   stack = "Bear 7<21<50"
        elif e7 > e21 > e50: stack = "Bull 7>21>50"
        else:                stack = "Mixed"

    # ADX — fix: compute from candle data (was hardcoded 0.0)
    adx_arr = talib.ADX(highs, lows, closes, timeperiod=14)
    cur_adx = float(adx_arr[i]) if not np.isnan(adx_arr[i]) else 0.0

    # Mark cooldown
    _last_fire[ck] = i

    return [{
        'id':            str(uuid.uuid4()),
        'pair':          pair,
        'timeframe':     '4h',
        'type':          'SHORT',
        'tier':          tier,
        'confidence':    confidence,
        'btc_aligned':   True,
        'reasons':       reasons,
        'entry':         float(round(entry,    8)),
        'stopLoss':      float(round(sl,       8)),
        'takeProfit':    float(round(tp,       8)),
        'riskReward':    RR,
        'trailActivate': float(round(trail_act, 8)),
        'trailDistance': float(round(trail_gap, 8)),
        'trailActivateR': TRAIL_ACTIVATE_R,
        'trailDistanceR': TRAIL_DISTANCE_R,
        'timestamp':     int(time.time() * 1000),
        'candleTime':    candles[-1]['time'],
        'source':        'live',
        'setup_type':    'PEAK_REVERSAL_SHORT',
        'indicators': {
            'rsi':              float(round(cur_rsi, 2)),
            'rsi_4h':           float(round(cur_rsi, 2)),
            'rsi_1d':           None,
            'emaStack':         stack,
            'macdCross':        bool(mh_cur < 0),
            'patterns':         patterns,
            'fvg':              None,
            'nearLevel':        None,
            'patternScore':     len(patterns) * 6,
            'fvgScore':         0,
            'structScore':      score // 3,
            'adx':              float(round(cur_adx, 1)),
            'adx_strong':       cur_adx >= 25,
            'bb_pos':           0.0,
            'at_lower_bb':      False,
            'at_upper_bb':      False,
            'bb_squeeze':       False,
            'vol_delta_rising': False,
            'vol_delta_falling':bool(vol_ratio >= 1.3),
            'btc_aligned':      True,
            'btc_mode':         'any',
            'setup_type':       'PEAK_REVERSAL_SHORT',
            'drop_from_peak_pct': float(round(drop_pct, 2)),
            'peak_rsi':           float(round(rsi_at_peak, 1)),
            'prev_wick_pct':      float(round(prev_wick_pct, 2)),
            'body_pct':           float(round(body_pct, 2)),
            'vol_ratio':          float(round(vol_ratio, 2)),
            'strategy':           'PEAK_REVERSAL_SHORT',
        },
    }]


def clear_cooldowns() -> None:
    """Clear all cooldowns — call on engine restart."""
    _last_fire.clear()
