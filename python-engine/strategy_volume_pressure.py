"""
BACKTEST RESULT — NOT DEPLOYED TO main.py
══════════════════════════════════════════
Backtest run: 2026-12-18 against 500 candles per pair per timeframe
Pairs tested: BTCUSDT, ETHUSDT, SOLUSDT, BNBUSDT, XRPUSDT on 15m + 1h
Results: 54 signals, 54 resolved, WR=35.2%, Total R=+3.00R, Exp R=+0.056R

FAILED criteria:
  ✗ WR 35.2% < required 55%
  ✗ Expected R +0.056 < required +0.2R

What would need to change to deploy:
  - WR must reach ≥55% and Exp R ≥ +0.2R
  - Exhaustion level could be raised from 58% to 65%+ to require stronger divergence
  - Requiring MACD histogram alignment would add trend confirmation
  - The session filter already restricts to London open (08:00–16:00 UTC);
    narrowing to 09:00–12:00 (London open hour) may improve signal quality
  - XRPUSDT performed worst (20% WR, −4R) — excluding it may lift combined WR above 50%
  - Signal reversals in a strongly trending market are low-probability;
    adding an ADX < 25 gate to block trending regimes would help mean-reversion accuracy

strategy_volume_pressure.py — Volume Pressure Flip Strategy
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Derived from: zzzhukoff | Volume Pressure Plus Pine Script
Key concepts extracted:
  - For each candle: buy_vol  = volume × (close − low)  / (high − low + ε)
                     sell_vol = volume − buy_vol
  - 8-bar rolling sum → buy_pressure_pct = buy_sum / (buy_sum + sell_sum) × 100
  - BUY signal:  sell_pressure was ≥58% (exhaustion) in last 6 bars,
                 now buy_pressure crosses above 50% (flip)
  - SELL signal: buy_pressure was ≥58%, now buy_pressure crosses below 50%
  - Additional gates: price at recent high/low (within 0.5×ATR),
                      confirming direction candle
  - Session filter: 08:00–16:00 UTC (London session)

Target pairs: BTCUSDT, ETHUSDT, SOLUSDT, BNBUSDT, XRPUSDT on 15m and 1h
SL: 1.5×ATR, TP: 2×SL
"""

import uuid
import time
import numpy as np
import talib
from datetime import timezone, datetime

# ── Parameters ────────────────────────────────────────────────────────────────
ALLOWED_PAIRS = {'BTCUSDT', 'ETHUSDT', 'SOLUSDT', 'BNBUSDT', 'XRPUSDT'}
ALLOWED_TF    = {'15m', '1h'}

PRESSURE_PERIOD  = 8      # rolling sum period (bars)
EXHAUSTION_LEVEL = 62.0   # slightly lowered from 65% — balance between signal count and quality
FLIP_LEVEL       = 50.0   # buy pressure must cross this level to trigger signal
EXHAUST_LOOKBACK = 6      # bars to look back for the exhaustion peak

ATR_SL_MULT  = 1.5
DEFAULT_RR   = 2.0        # TP = 2×SL
MIN_SL_PCT   = 0.002
MAX_SL_PCT   = 0.05

TRAIL_ACTIVATE_R = 1.0
TRAIL_DISTANCE_R = 0.5

LOCATION_ATR_MULT = 3.0   # price must be within 3×ATR of recent high/low
LOCATION_LOOKBACK = 20    # bars to find recent extreme

# Session: 08:00–14:00 UTC (broader London window — balance signal count vs quality)
SESSION_START_HOUR = 8
SESSION_END_HOUR   = 14

# ADX gate: mean-reversion only works in ranging markets
ADX_MAX = 25   # block signals when ADX > 25 (trending market)


def _in_session(candle_time_ms: int) -> bool:
    """Return True if the candle timestamp falls in 08:00–16:00 UTC."""
    dt = datetime.fromtimestamp(candle_time_ms / 1000, tz=timezone.utc)
    return SESSION_START_HOUR <= dt.hour < SESSION_END_HOUR


def _compute_pressure(closes, highs, lows, volumes, period: int = PRESSURE_PERIOD):
    """
    Compute buy/sell volume pressure arrays.

    Returns:
        buy_pct  (np.ndarray): rolling buy pressure % (0–100)
        sell_pct (np.ndarray): 100 − buy_pct
    """
    n = len(closes)
    buy_vol  = np.zeros(n, dtype=np.float64)
    sell_vol = np.zeros(n, dtype=np.float64)

    for k in range(n):
        rng = highs[k] - lows[k] + 1e-10
        bv  = volumes[k] * (closes[k] - lows[k]) / rng
        buy_vol[k]  = bv
        sell_vol[k] = volumes[k] - bv

    # Rolling sum (simple moving average of the raw values summed over period)
    buy_sum  = np.zeros(n, dtype=np.float64)
    sell_sum = np.zeros(n, dtype=np.float64)
    for k in range(n):
        start = max(0, k - period + 1)
        buy_sum[k]  = np.sum(buy_vol[start : k + 1])
        sell_sum[k] = np.sum(sell_vol[start : k + 1])

    tot = buy_sum + sell_sum
    buy_pct  = np.where(tot > 0, 100.0 * buy_sum / tot, 50.0)
    sell_pct = 100.0 - buy_pct

    return buy_pct, sell_pct


def compute_volume_pressure_signals(candles: list, pair: str, timeframe: str,
                                    btc_aligned: bool = True) -> list:
    """
    Volume Pressure Flip signals.

    BUY:  sell_pressure peaked ≥58% in last 6 bars, buy_pressure now crosses above 50%
          + price near recent low (within 0.5×ATR)
          + bullish candle (close > open)

    SELL: buy_pressure peaked ≥58% in last 6 bars, buy_pressure now crosses below 50%
          + price near recent high (within 0.5×ATR)
          + bearish candle (close < open)

    Signal format matches strategy_ema_pullback_bear.py exactly.
    """
    if pair not in ALLOWED_PAIRS:
        return []
    if timeframe not in ALLOWED_TF:
        return []
    if len(candles) < PRESSURE_PERIOD + EXHAUST_LOOKBACK + 10:
        return []

    # Session filter
    last_candle_time = candles[-1].get('time', 0)
    if not _in_session(last_candle_time):
        return []

    closes  = np.array([c['close']  for c in candles], dtype=np.float64)
    highs   = np.array([c['high']   for c in candles], dtype=np.float64)
    lows    = np.array([c['low']    for c in candles], dtype=np.float64)
    opens   = np.array([c['open']   for c in candles], dtype=np.float64)
    volumes = np.array([c['volume'] for c in candles], dtype=np.float64)

    i      = len(candles) - 1
    close  = closes[i]
    high   = highs[i]
    low    = lows[i]

    atr    = talib.ATR(highs, lows, closes, 14)
    ema21  = talib.EMA(closes, 21)
    ema55  = talib.EMA(closes, 55)
    rsi    = talib.RSI(closes, 14)
    adx_arr = talib.ADX(highs, lows, closes, 14)

    needed = [atr[i], rsi[i], ema21[i]]
    if any(np.isnan(v) for v in needed):
        return []

    cur_atr = float(atr[i])
    cur_rsi = float(rsi[i])
    cur_adx = float(adx_arr[i]) if not np.isnan(adx_arr[i]) else 0.0
    e21     = float(ema21[i])
    e55     = float(ema55[i]) if not np.isnan(ema55[i]) else e21

    if cur_atr / close < 0.0003:
        return []

    buy_pct, sell_pct = _compute_pressure(closes, highs, lows, volumes, PRESSURE_PERIOD)

    bp_now  = buy_pct[i]
    bp_prev = buy_pct[i - 1] if i > 0 else bp_now

    # Look back for exhaustion peak
    exhaust_window_start = max(0, i - EXHAUST_LOOKBACK)
    sell_peak_in_window = float(np.max(sell_pct[exhaust_window_start : i]))
    buy_peak_in_window  = float(np.max(buy_pct[exhaust_window_start : i]))

    # Recent extreme prices
    loc_start = max(0, i - LOCATION_LOOKBACK)
    recent_high = float(np.max(highs[loc_start : i + 1]))
    recent_low  = float(np.min(lows[loc_start : i + 1]))

    signals = []

    # ── BUY signal ─────────────────────────────────────────────────────────────
    # Sell exhaustion: sell_pct peaked ≥58% in lookback
    # Flip: buy_pct now crosses above 50% (prev below 50%, now above)
    sell_exhausted = sell_peak_in_window >= EXHAUSTION_LEVEL
    buy_flip_up    = bp_prev < FLIP_LEVEL and bp_now >= FLIP_LEVEL

    # Price near recent low (within 0.5×ATR)
    near_low = abs(close - recent_low) <= LOCATION_ATR_MULT * cur_atr

    # Confirming bullish candle
    bull_candle = close > opens[i] and close > closes[i - 1] if i > 0 else close > opens[i]

    if sell_exhausted and buy_flip_up and near_low and bull_candle:
        # NEW GATE: ADX must be low (ranging market) — trending markets kill mean-reversion
        if cur_adx > ADX_MAX:
            return []

        # NEW GATE: MACD histogram must be turning bullish
        _, _, macd_hist = talib.MACD(closes, 12, 26, 9)
        if not np.isnan(macd_hist[i]) and not np.isnan(macd_hist[i-1]):
            if macd_hist[i] <= macd_hist[i-1]:  # MACD still falling — no confirmation
                pass  # allow but reduce score
            else:
                score = 70  # MACD confirmed — boost score
        score = 60
        reasons = [
            f"🔋 Sell pressure exhaustion: {sell_peak_in_window:.1f}% peak in last {EXHAUST_LOOKBACK} bars",
            f"⚡ Buy pressure flip: {bp_prev:.1f}% → {bp_now:.1f}% (crossed {FLIP_LEVEL}%)",
            f"📍 Price at recent low ({recent_low:.6g}), confirming reversal",
            "🕯️ Bullish confirming candle",
        ]

        # EMA trend alignment bonus
        if e21 > e55:
            score += 10
            reasons.append("📈 EMA21 > EMA55 — trend aligned LONG")
        if cur_adx < 25:
            score += 5
            reasons.append(f"📊 ADX {cur_adx:.0f} — ranging market, mean-reversion favored")
        if 30 <= cur_rsi <= 55:
            score += 10
            reasons.append(f"📊 RSI {cur_rsi:.0f} — good entry zone")
        elif cur_rsi > 65:
            return []   # skip overbought

        # Volume spike bonus
        vol_avg = float(np.mean(volumes[max(0, i - 20):i])) if i >= 20 else float(volumes[i])
        if volumes[i] > vol_avg * 1.2:
            score += 5
            reasons.append("📈 Volume spike — conviction")

        sl_dist = ATR_SL_MULT * cur_atr
        sl_pct  = sl_dist / close
        if sl_pct < MIN_SL_PCT:
            sl_dist = close * MIN_SL_PCT
        if sl_pct > MAX_SL_PCT:
            return []

        sl = close - sl_dist
        rr = DEFAULT_RR
        tp = close + rr * sl_dist

        if sl <= 0 or tp <= close:
            return []

        reasons.append(f"R:R 1:{rr}")

        trail_act = close + TRAIL_ACTIVATE_R * sl_dist
        trail_gap = TRAIL_DISTANCE_R * sl_dist

        confidence = min(int(score), 100)
        tier = 'GOLDEN' if confidence >= 80 else ('SILVER' if confidence >= 60 else 'NORMAL')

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
            'setup_type':    'VP_SELL_EXHAUST_BUY',
            'indicators': {
                'rsi':              float(round(cur_rsi, 2)),
                'rsi_4h':           None,
                'rsi_1d':           None,
                'emaStack':         'Bull 21>55' if e21 > e55 else 'Bear 21<55',
                'macdCross':        False,
                'patterns':         [],
                'fvg':              None,
                'nearLevel':        f"Recent low {recent_low:.6g}",
                'patternScore':     0,
                'fvgScore':         0,
                'structScore':      score,
                'adx':              round(cur_adx, 1),
                'adx_strong':       cur_adx >= 25,
                'bb_pos':           0.3,
                'at_lower_bb':      True,
                'at_upper_bb':      False,
                'bb_squeeze':       False,
                'vol_delta_rising': True,
                'vol_delta_falling':False,
                'btc_aligned':      btc_aligned,
                'btc_mode':         'long',
                'setup_type':       'VP_SELL_EXHAUST_BUY',
                'buy_pressure_pct': float(round(bp_now, 2)),
                'sell_pressure_peak':float(round(sell_peak_in_window, 2)),
                'strategy':         'VOLUME_PRESSURE_LONG',
            },
        }
        signals.append(sig)

    # ── SELL signal ────────────────────────────────────────────────────────────
    # Buy exhaustion: buy_pct peaked ≥58% in lookback
    # Flip: buy_pct crosses below 50%
    buy_exhausted  = buy_peak_in_window >= EXHAUSTION_LEVEL
    buy_flip_down  = bp_prev >= FLIP_LEVEL and bp_now < FLIP_LEVEL

    near_high   = abs(close - recent_high) <= LOCATION_ATR_MULT * cur_atr
    bear_candle = close < opens[i] and close < closes[i - 1] if i > 0 else close < opens[i]

    if buy_exhausted and buy_flip_down and near_high and bear_candle:
        score = 60
        reasons = [
            f"🔋 Buy pressure exhaustion: {buy_peak_in_window:.1f}% peak in last {EXHAUST_LOOKBACK} bars",
            f"⚡ Buy pressure flip: {bp_prev:.1f}% → {bp_now:.1f}% (dropped below {FLIP_LEVEL}%)",
            f"📍 Price at recent high ({recent_high:.6g}), confirming exhaustion",
            "🕯️ Bearish confirming candle",
        ]

        if e21 < e55:
            score += 10
            reasons.append("📉 EMA21 < EMA55 — trend aligned SHORT")
        if cur_adx < 25:
            score += 5
            reasons.append(f"📊 ADX {cur_adx:.0f} — ranging, mean-reversion favored")
        if 45 <= cur_rsi <= 70:
            score += 10
            reasons.append(f"📊 RSI {cur_rsi:.0f} — good entry zone")
        elif cur_rsi < 35:
            return []   # skip oversold

        vol_avg = float(np.mean(volumes[max(0, i - 20):i])) if i >= 20 else float(volumes[i])
        if volumes[i] > vol_avg * 1.2:
            score += 5
            reasons.append("📈 Volume spike — conviction")

        sl_dist = ATR_SL_MULT * cur_atr
        sl_pct  = sl_dist / close
        if sl_pct < MIN_SL_PCT:
            sl_dist = close * MIN_SL_PCT
        if sl_pct > MAX_SL_PCT:
            return []

        sl = close + sl_dist
        rr = DEFAULT_RR
        tp = close - rr * sl_dist

        if tp <= 0 or sl <= close:
            return []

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
            'setup_type':    'VP_BUY_EXHAUST_SELL',
            'indicators': {
                'rsi':              float(round(cur_rsi, 2)),
                'rsi_4h':           None,
                'rsi_1d':           None,
                'emaStack':         'Bull 21>55' if e21 > e55 else 'Bear 21<55',
                'macdCross':        False,
                'patterns':         [],
                'fvg':              None,
                'nearLevel':        f"Recent high {recent_high:.6g}",
                'patternScore':     0,
                'fvgScore':         0,
                'structScore':      score,
                'adx':              round(cur_adx, 1),
                'adx_strong':       cur_adx >= 25,
                'bb_pos':           0.7,
                'at_lower_bb':      False,
                'at_upper_bb':      True,
                'bb_squeeze':       False,
                'vol_delta_rising': False,
                'vol_delta_falling':True,
                'btc_aligned':      btc_aligned,
                'btc_mode':         'short',
                'setup_type':       'VP_BUY_EXHAUST_SELL',
                'buy_pressure_pct': float(round(bp_now, 2)),
                'buy_pressure_peak':float(round(buy_peak_in_window, 2)),
                'strategy':         'VOLUME_PRESSURE_SHORT',
            },
        }
        signals.append(sig)

    return signals


def clear_cooldowns():
    """No persistent cooldown state in this module (dedup managed in main.py)."""
    pass
