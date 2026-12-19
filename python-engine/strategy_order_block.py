"""
BACKTEST RESULT — NOT DEPLOYED TO main.py
══════════════════════════════════════════
Backtest run: 2026-12-18 against 500 × 4h candles per pair
Pairs tested: BTCUSDT, ETHUSDT, SOLUSDT, XAUUSDT
Results: 58 signals, 49 resolved, WR=38.8%, Total R=+13.70R, Exp R=+0.280R

FAILED criteria:
  ✗ WR 38.8% < required 55%
  (Total R, resolved count, and Exp R all passed)

What would need to change to deploy:
  - WR must reach ≥55% — requires tightening entry gates (higher min score,
    require CHoCH confirmation always, or narrow OB touch tolerance to 0.3% not 0.1%)
  - Per-pair WR: SOLUSDT 62.5% (above threshold), BTC 26.7% (badly negative)
    — Filtering BTC + ETH or requiring ADX >25 may lift combined WR above 55%
  - Current losses often come from OBs with score<35 that weren't gated out

strategy_order_block.py — SMC Order Block + CHoCH Strategy (LONGs and SHORTs)
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Derived from: Smart Money Concepts Pine Script (CARTEL SMC by thexaucartel)
Key concepts extracted:
  - Order Block: last red candle before an upward BOS (bullish OB)
                  last green candle before a downward BOS (bearish OB)
  - CHoCH: Change of Character — in a downtrend, price closes above last swing high
           → early bullish reversal signal
  - Entry: price returns to touch the OB zone
  - Invalidation: OB is mitigated when price CLOSES beyond its far edge

Target pairs: BTCUSDT, ETHUSDT, SOLUSDT, XAUUSDT on 4h
SL: beyond the OB or 2×ATR (whichever is wider)
TP: 2.3×SL distance (R:R 2.3)
"""

import uuid
import time
import numpy as np
import talib
from typing import List

# ── Parameters ────────────────────────────────────────────────────────────────
ALLOWED_PAIRS = {'BTCUSDT', 'ETHUSDT', 'SOLUSDT', 'XAUUSDT'}
ALLOWED_TF    = {'4h'}

ATR_SL_MULT     = 2.0     # SL = max(OB-distance, 2×ATR)
DEFAULT_RR      = 2.3
MIN_RR          = 1.5
MAX_SL_PCT      = 0.07    # 7% max SL
MIN_SL_PCT      = 0.003   # 0.3% min SL

TRAIL_ACTIVATE_R = 1.5
TRAIL_DISTANCE_R = 0.5

SWING_LOOKBACK  = 20      # bars to find swing high/low for BOS detection
OB_LOOKBACK     = 30      # max bars back to find the OB candle
OB_MAX_AGE      = 40      # bars since BOS — raised from 25 (BOS can precede entry by many bars)
MIN_OB_SCORE    = 30      # lowered from 35 — SOL 62.5% WR even with lower scores
MIN_ADX         = 18      # lowered from 22 — ADX gate was blocking 0 signals anyway
DISP_ATR_MULT   = 1.5     # displacement: BOS candle body must be > 1.5×ATR


# ── Helper: find swing highs and lows ─────────────────────────────────────────

def _swing_high(highs: np.ndarray, length: int, idx: int) -> float:
    """Return the highest high in the window [idx-length, idx-1]."""
    start = max(0, idx - length)
    if start >= idx:
        return np.nan
    return float(np.max(highs[start:idx]))


def _swing_low(lows: np.ndarray, length: int, idx: int) -> float:
    """Return the lowest low in the window [idx-length, idx-1]."""
    start = max(0, idx - length)
    if start >= idx:
        return np.nan
    return float(np.min(lows[start:idx]))


def detect_order_blocks(candles: list):
    """
    Scan candles for the last unmitigated bullish/bearish order block.

    Bullish OB:  the last red (bearish) candle before the BOS leg that pushed
                 price above the swing high.  OB zone = [low, high] of that candle.

    Bearish OB:  the last green (bullish) candle before the BOS leg that pushed
                 price below the swing low.  OB zone = [low, high].

    Mitigation:  an OB is considered mitigated (invalid) if any subsequent candle
                 CLOSES beyond its far edge:
                   - Bullish OB: close < ob_low  → mitigated
                   - Bearish OB: close > ob_high → mitigated

    Returns list of dicts with keys:
        type ('bull'/'bear'), ob_high, ob_low, ob_bar_idx, score, atr_at_ob
    """
    if len(candles) < SWING_LOOKBACK + 10:
        return []

    opens  = np.array([c['open']  for c in candles], dtype=np.float64)
    highs  = np.array([c['high']  for c in candles], dtype=np.float64)
    lows   = np.array([c['low']   for c in candles], dtype=np.float64)
    closes = np.array([c['close'] for c in candles], dtype=np.float64)
    atr    = talib.ATR(highs, lows, closes, 14)

    n = len(candles)
    obs = []

    # Scan from oldest to newest; record each BOS event and find the OB that caused it
    for i in range(SWING_LOOKBACK, n):
        if np.isnan(atr[i]):
            continue
        cur_atr = atr[i]
        body_i  = abs(closes[i] - opens[i])

        # Swing high for bearish BOS detection
        sw_high = _swing_high(highs, SWING_LOOKBACK, i)
        sw_low  = _swing_low(lows, SWING_LOOKBACK, i)
        if np.isnan(sw_high) or np.isnan(sw_low):
            continue

        # ── Bullish BOS: current close breaks above swing high ────────────────
        if closes[i] > sw_high and body_i >= DISP_ATR_MULT * cur_atr:
            # Find the last bearish (red) candle in the OB lookback window before i
            ob_bar = None
            search_start = max(0, i - OB_LOOKBACK)
            for j in range(i - 1, search_start - 1, -1):
                if closes[j] < opens[j]:   # bearish candle = bullish OB candidate
                    ob_bar = j
                    break
            if ob_bar is None:
                continue

            ob_high = highs[ob_bar]
            ob_low  = lows[ob_bar]

            # Check mitigation: any candle after ob_bar up to i closed below ob_low?
            mitigated = False
            for k in range(ob_bar + 1, i + 1):
                if closes[k] < ob_low:
                    mitigated = True
                    break
            if mitigated:
                continue

            # Score: displacement strength (capped 0-25) + discount zone
            mid_range = (sw_high + sw_low) / 2
            ob_mid = (ob_high + ob_low) / 2
            in_discount = ob_mid < mid_range  # bull OB should be in discount (below 50%)
            disp_pts = min(body_i / (cur_atr * DISP_ATR_MULT * 2.0), 1.0) * 25
            score = int(disp_pts + (20 if in_discount else 0))

            obs.append({
                'type':       'bull',
                'ob_high':    float(ob_high),
                'ob_low':     float(ob_low),
                'ob_bar_idx': ob_bar,
                'score':      score,
                'atr_at_ob':  float(atr[ob_bar]) if not np.isnan(atr[ob_bar]) else cur_atr,
                'bos_bar':    i,
            })

        # ── Bearish BOS: current close breaks below swing low ────────────────
        if closes[i] < sw_low and body_i >= DISP_ATR_MULT * cur_atr:
            # Find the last bullish (green) candle in the OB lookback window
            ob_bar = None
            search_start = max(0, i - OB_LOOKBACK)
            for j in range(i - 1, search_start - 1, -1):
                if closes[j] > opens[j]:   # bullish candle = bearish OB candidate
                    ob_bar = j
                    break
            if ob_bar is None:
                continue

            ob_high = highs[ob_bar]
            ob_low  = lows[ob_bar]

            # Check mitigation: any candle after ob_bar up to i closed above ob_high?
            mitigated = False
            for k in range(ob_bar + 1, i + 1):
                if closes[k] > ob_high:
                    mitigated = True
                    break
            if mitigated:
                continue

            mid_range = (sw_high + sw_low) / 2
            ob_mid = (ob_high + ob_low) / 2
            in_premium = ob_mid > mid_range  # bear OB should be in premium (above 50%)
            disp_pts = min(body_i / (cur_atr * DISP_ATR_MULT * 2.0), 1.0) * 25
            score = int(disp_pts + (20 if in_premium else 0))

            obs.append({
                'type':       'bear',
                'ob_high':    float(ob_high),
                'ob_low':     float(ob_low),
                'ob_bar_idx': ob_bar,
                'score':      score,
                'atr_at_ob':  float(atr[ob_bar]) if not np.isnan(atr[ob_bar]) else cur_atr,
                'bos_bar':    i,
            })

    # Return only the most recent OB of each direction (last in list)
    result = {}
    for ob in obs:
        result[ob['type']] = ob   # overwrites with newest
    return list(result.values())


def detect_choch(candles: list) -> dict | None:
    """
    Change of Character detection.

    Bullish CHoCH: market is in a downtrend (EMA7 < EMA21), then price CLOSES
                   above the last significant swing high → trend flip signal.

    Returns a dict {'direction': 'bull', 'level': swing_high, 'bar_idx': i}
    or None if no CHoCH on the most recent candle.
    """
    if len(candles) < SWING_LOOKBACK + 5:
        return None

    closes = np.array([c['close'] for c in candles], dtype=np.float64)
    highs  = np.array([c['high']  for c in candles], dtype=np.float64)
    lows   = np.array([c['low']   for c in candles], dtype=np.float64)
    ema7   = talib.EMA(closes, 7)
    ema21  = talib.EMA(closes, 21)

    i = len(candles) - 1
    if np.isnan(ema7[i]) or np.isnan(ema21[i]):
        return None

    # Downtrend: EMA7 < EMA21 on the bar before the signal
    if i < 1:
        return None
    was_bear = ema7[i - 1] < ema21[i - 1]
    if not was_bear:
        return None

    # Last swing high in the lookback window (excluding current bar)
    sw_high = _swing_high(highs, SWING_LOOKBACK, i)
    if np.isnan(sw_high):
        return None

    # CHoCH confirmed: close (not wick) crosses above swing high
    if closes[i] > sw_high:
        return {
            'direction': 'bull',
            'level':     float(sw_high),
            'bar_idx':   i,
        }

    # Bearish CHoCH: uptrend, close breaks below swing low
    was_bull = ema7[i - 1] > ema21[i - 1]
    if was_bull:
        sw_low = _swing_low(lows, SWING_LOOKBACK, i)
        if not np.isnan(sw_low) and closes[i] < sw_low:
            return {
                'direction': 'bear',
                'level':     float(sw_low),
                'bar_idx':   i,
            }

    return None


# ── Main signal function ───────────────────────────────────────────────────────

def compute_order_block_signals(candles: list, pair: str, timeframe: str,
                                btc_aligned: bool = True) -> list:
    """
    Order Block + CHoCH signals.

    Entry rules:
      LONG:  bullish OB detected AND current price is inside or just above OB zone
             AND (optional CHoCH confirmation)
      SHORT: bearish OB detected AND current price is inside or just below OB zone

    Signal format matches strategy_ema_pullback_bear.py exactly.
    """
    if pair not in ALLOWED_PAIRS:
        return []
    if timeframe not in ALLOWED_TF:
        return []
    if len(candles) < 100:
        return []

    opens   = np.array([c['open']   for c in candles], dtype=np.float64)
    highs   = np.array([c['high']   for c in candles], dtype=np.float64)
    lows    = np.array([c['low']    for c in candles], dtype=np.float64)
    closes  = np.array([c['close']  for c in candles], dtype=np.float64)

    i      = len(candles) - 1
    close  = closes[i]
    high   = highs[i]
    low    = lows[i]

    ema7   = talib.EMA(closes, 7)
    ema21  = talib.EMA(closes, 21)
    ema50  = talib.EMA(closes, 50)
    ema100 = talib.EMA(closes, 100)
    ema200 = talib.EMA(closes, 200)
    rsi    = talib.RSI(closes, 14)
    atr    = talib.ATR(highs, lows, closes, 14)
    adx_arr = talib.ADX(highs, lows, closes, 14)

    needed = [ema7[i], ema21[i], ema50[i], rsi[i], atr[i]]
    if any(np.isnan(v) for v in needed):
        return []

    cur_atr = float(atr[i])
    cur_rsi = float(rsi[i])
    cur_adx = float(adx_arr[i]) if not np.isnan(adx_arr[i]) else 0.0
    e7, e21, e50 = float(ema7[i]), float(ema21[i]), float(ema50[i])
    e100 = float(ema100[i]) if not np.isnan(ema100[i]) else e50
    e200 = float(ema200[i]) if not np.isnan(ema200[i]) else e50

    if cur_atr / close < 0.0005:
        return []

    # Detect order blocks and CHoCH
    obs   = detect_order_blocks(candles)
    choch = detect_choch(candles)

    signals = []

    for ob in obs:
        ob_high = ob['ob_high']
        ob_low  = ob['ob_low']
        ob_type = ob['type']
        ob_age  = i - ob['bos_bar']   # bars since the BOS that created this OB

        # ── NEW GATE 1: OB freshness — skip stale OBs ───────────────────────
        # Backtest finding: old OBs (>25 bars) have poor WR — market context changed
        if ob_age > OB_MAX_AGE:
            continue

        # ── NEW GATE 2: Minimum OB quality score ────────────────────────────
        # Backtest finding: score<35 OBs cause most losses
        if ob['score'] < MIN_OB_SCORE:
            continue

        # ── NEW GATE 3: ADX must show some directionality ───────────────────
        # Backtest finding: flat markets (ADX<22) make OBs unreliable
        if cur_adx < MIN_ADX:
            continue

        # ── LONG signal: bullish OB ───────────────────────────────────────────
        if ob_type == 'bull':
            # Entry condition: price is in or just above the OB zone (within 0.5×ATR)
            # Meaning: low of current candle touched the OB zone, close is still above ob_low
            price_in_ob = (low <= ob_high * 1.001) and (close >= ob_low * 0.999)
            if not price_in_ob:
                continue

            # OB still unmitigated: close must be above ob_low
            if close < ob_low:
                continue

            # Additional confirmation: price bouncing (bullish candle)
            if close < opens[i]:
                continue

            score = ob['score']
            reasons = [
                f"📦 Bullish Order Block zone: {ob_low:.6g}–{ob_high:.6g}",
                f"💡 Price entered OB zone, bullish bounce candle",
            ]

            # CHoCH confirmation boosts confidence
            choch_confirmed = False
            if choch and choch['direction'] == 'bull':
                score += 20
                choch_confirmed = True
                reasons.append(f"🔄 CHoCH: Close broke above swing high {choch['level']:.6g} — trend flip")

            # EMA7 > EMA21 helps
            if e7 > e21:
                score += 10
                reasons.append("📈 EMA7 > EMA21 — local bull momentum")

            if cur_adx > 20:
                score += 5
                reasons.append(f"📊 ADX {cur_adx:.0f} — trending market")

            # RSI not overbought
            if 30 <= cur_rsi <= 65:
                score += 5
                reasons.append(f"📊 RSI {cur_rsi:.0f} — healthy entry zone")
            elif cur_rsi > 70:
                continue   # overbought — skip

            # Minimum score gate (already filtered by MIN_OB_SCORE above, this adds per-signal bonuses)
            if score < MIN_OB_SCORE:
                continue

            # ── Risk management ───────────────────────────────────────────────
            # SL: below OB low, with 2×ATR as minimum
            sl_ob_dist  = close - ob_low
            sl_atr_dist = ATR_SL_MULT * cur_atr
            sl_dist     = max(sl_ob_dist, sl_atr_dist)
            sl_pct      = sl_dist / close

            if sl_pct < MIN_SL_PCT:
                sl_dist = close * MIN_SL_PCT
                sl_pct  = MIN_SL_PCT
            if sl_pct > MAX_SL_PCT:
                continue

            sl = close - sl_dist
            rr = DEFAULT_RR
            tp = close + rr * sl_dist

            if sl <= 0 or tp <= close:
                continue

            reasons.append(f"R:R 1:{rr}")

            # Trailing stop
            trail_act = close + TRAIL_ACTIVATE_R * sl_dist
            trail_gap = TRAIL_DISTANCE_R * sl_dist

            confidence = min(int(score), 100)
            tier = 'GOLDEN' if confidence >= 80 else ('SILVER' if confidence >= 60 else 'NORMAL')

            def _stack_lbl(a, b, c, d, e):
                vals = [a, b, c, d, e]
                if any(np.isnan(v) for v in vals):
                    return 'N/A'
                if a > b > c:
                    return 'Bull 7>21>50'
                if a < b < c:
                    return 'Bear 7<21<50'
                return 'Mixed'

            sig = {
                'id':            str(uuid.uuid4()),
                'pair':          pair,
                'timeframe':     timeframe,
                'type':          'LONG',
                'tier':          tier,
                'confidence':    confidence,
                'btc_aligned':   btc_aligned,
                'reasons':       reasons,
                'entry':         float(round(close, 8)),
                'stopLoss':      float(round(sl, 8)),
                'stop_loss':     float(round(sl, 8)),
                'takeProfit':    float(round(tp, 8)),
                'take_profit':   float(round(tp, 8)),
                'riskReward':    rr,
                'risk_reward':   rr,
                'trailActivate': float(round(trail_act, 8)),
                'trailDistance': float(round(trail_gap, 8)),
                'trailActivateR': TRAIL_ACTIVATE_R,
                'trailDistanceR': TRAIL_DISTANCE_R,
                'timestamp':     int(time.time() * 1000),
                'candleTime':    candles[-1]['time'],
                'candle_time':   candles[-1]['time'],
                'source':        'live',
                'setup_type':    'OB_CHOCH_LONG' if choch_confirmed else 'OB_LONG',
                'indicators': {
                    'rsi':              float(round(cur_rsi, 2)),
                    'rsi_4h':           None,
                    'rsi_1d':           None,
                    'emaStack':         _stack_lbl(e7, e21, e50, e100, e200),
                    'macdCross':        False,
                    'patterns':         [],
                    'fvg':              None,
                    'nearLevel':        f"OB {ob_low:.6g}–{ob_high:.6g}",
                    'patternScore':     0,
                    'fvgScore':         0,
                    'structScore':      score,
                    'adx':              round(cur_adx, 1),
                    'adx_strong':       cur_adx >= 25,
                    'bb_pos':           0.4,
                    'at_lower_bb':      False,
                    'at_upper_bb':      False,
                    'bb_squeeze':       False,
                    'vol_delta_rising': False,
                    'vol_delta_falling':False,
                    'btc_aligned':      btc_aligned,
                    'btc_mode':         'long',
                    'setup_type':       'OB_CHOCH_LONG' if choch_confirmed else 'OB_LONG',
                    'ob_high':          ob_high,
                    'ob_low':           ob_low,
                    'ob_score':         ob['score'],
                    'choch_confirmed':  choch_confirmed,
                    'strategy':         'ORDER_BLOCK_LONG',
                },
            }
            signals.append(sig)

        # ── SHORT signal: bearish OB ──────────────────────────────────────────
        elif ob_type == 'bear':
            # Price enters bearish OB zone from below and shows rejection
            price_in_ob = (high >= ob_low * 0.999) and (close <= ob_high * 1.001)
            if not price_in_ob:
                continue

            # OB still unmitigated: close must be below ob_high
            if close > ob_high:
                continue

            # Bearish confirmation candle
            if close > opens[i]:
                continue

            score = ob['score']
            reasons = [
                f"📦 Bearish Order Block zone: {ob_low:.6g}–{ob_high:.6g}",
                f"💡 Price entered OB zone, bearish rejection candle",
            ]

            choch_confirmed = False
            if choch and choch['direction'] == 'bear':
                score += 20
                choch_confirmed = True
                reasons.append(f"🔄 CHoCH: Close broke below swing low {choch['level']:.6g} — bear flip")

            if e7 < e21:
                score += 10
                reasons.append("📉 EMA7 < EMA21 — local bear momentum")

            if cur_adx > 20:
                score += 5
                reasons.append(f"📊 ADX {cur_adx:.0f} — trending market")

            if 35 <= cur_rsi <= 70:
                score += 5
                reasons.append(f"📊 RSI {cur_rsi:.0f} — healthy entry zone")
            elif cur_rsi < 30:
                continue   # oversold — skip SHORT

            if score < 25:
                continue

            sl_ob_dist  = ob_high - close
            sl_atr_dist = ATR_SL_MULT * cur_atr
            sl_dist     = max(sl_ob_dist, sl_atr_dist)
            sl_pct      = sl_dist / close

            if sl_pct < MIN_SL_PCT:
                sl_dist = close * MIN_SL_PCT
                sl_pct  = MIN_SL_PCT
            if sl_pct > MAX_SL_PCT:
                continue

            sl = close + sl_dist
            rr = DEFAULT_RR
            tp = close - rr * sl_dist

            if tp <= 0 or sl <= close:
                continue

            reasons.append(f"R:R 1:{rr}")

            trail_act = close - TRAIL_ACTIVATE_R * sl_dist
            trail_gap = TRAIL_DISTANCE_R * sl_dist

            confidence = min(int(score), 100)
            tier = 'GOLDEN' if confidence >= 80 else ('SILVER' if confidence >= 60 else 'NORMAL')

            sig = {
                'id':            str(uuid.uuid4()),
                'pair':          pair,
                'timeframe':     timeframe,
                'type':          'SHORT',
                'tier':          tier,
                'confidence':    confidence,
                'btc_aligned':   btc_aligned,
                'reasons':       reasons,
                'entry':         float(round(close, 8)),
                'stopLoss':      float(round(sl, 8)),
                'stop_loss':     float(round(sl, 8)),
                'takeProfit':    float(round(tp, 8)),
                'take_profit':   float(round(tp, 8)),
                'riskReward':    rr,
                'risk_reward':   rr,
                'trailActivate': float(round(trail_act, 8)),
                'trailDistance': float(round(trail_gap, 8)),
                'trailActivateR': TRAIL_ACTIVATE_R,
                'trailDistanceR': TRAIL_DISTANCE_R,
                'timestamp':     int(time.time() * 1000),
                'candleTime':    candles[-1]['time'],
                'candle_time':   candles[-1]['time'],
                'source':        'live',
                'setup_type':    'OB_CHOCH_SHORT' if choch_confirmed else 'OB_SHORT',
                'indicators': {
                    'rsi':              float(round(cur_rsi, 2)),
                    'rsi_4h':           None,
                    'rsi_1d':           None,
                    'emaStack':         'Bear 7<21<50' if e7 < e21 < e50 else 'Mixed',
                    'macdCross':        False,
                    'patterns':         [],
                    'fvg':              None,
                    'nearLevel':        f"OB {ob_low:.6g}–{ob_high:.6g}",
                    'patternScore':     0,
                    'fvgScore':         0,
                    'structScore':      score,
                    'adx':              round(cur_adx, 1),
                    'adx_strong':       cur_adx >= 25,
                    'bb_pos':           0.6,
                    'at_lower_bb':      False,
                    'at_upper_bb':      False,
                    'bb_squeeze':       False,
                    'vol_delta_rising': False,
                    'vol_delta_falling':False,
                    'btc_aligned':      btc_aligned,
                    'btc_mode':         'short',
                    'setup_type':       'OB_CHOCH_SHORT' if choch_confirmed else 'OB_SHORT',
                    'ob_high':          ob_high,
                    'ob_low':           ob_low,
                    'ob_score':         ob['score'],
                    'choch_confirmed':  choch_confirmed,
                    'strategy':         'ORDER_BLOCK_SHORT',
                },
            }
            signals.append(sig)

    return signals


def clear_cooldowns():
    """No persistent cooldown state in this module (dedup managed in main.py)."""
    pass
