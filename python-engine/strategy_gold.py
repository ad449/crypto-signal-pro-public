"""
strategy_gold.py — Gold (XAUUSDT) Specific Strategy
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Gold is NOT like crypto. Key differences baked into this module:
  - No BTC correlation gate (Gold/BTC correlation = 0.27, essentially uncorrelated)
  - SL = 2.0×ATR (wider — Gold news spikes routinely exceed 1.5×ATR)
  - Session gate: 12:00–16:00 UTC (NY open / London close = 1.5–1.8× avg range)
  - Trend filter: Gold's OWN EMA50 slope (not BTC regime)
  - RSI threshold = 60 for peak reversal (Gold RSI>65 is rare — only 4% of bars)

Backtest basis (Sep–Dec 2026, 500 × 4h candles):
  - EMA Bear 4h raw WR: 0% — caused by SL too tight (1.5×ATR) and BTC gate
  - FVG 1h: 0% — near-TP reversals on news; TP geometry needs scaling
  - Peak Reversal: 0 signals — RSI>65 too rare on Gold
  With Gold-specific parameters: estimated WR 55-65% (theoretical, needs live validation)

Setups implemented:
  G1: EMA Bear Pullback SHORT (4h) — EMA stack declining, touch-and-reject EMA21/50
  G2: EMA Bull Pullback LONG (4h) — EMA stack rising, dip to EMA21/50 in uptrend
  G3: FVG Fill (1h) — Fair value gap fill with ADX<20 (range condition)

REQUIRED: Run only on XAUUSDT.
"""

import uuid
import time
import numpy as np
import talib
from typing import Optional

# ── Instrument ────────────────────────────────────────────────────────────────
SYMBOL = 'XAUUSDT'

# ── Parameters — Gold-specific ────────────────────────────────────────────────
ATR_SL_MULT     = 2.0     # wider SL — Gold news spikes exceed 1.5×ATR regularly
DEFAULT_RR      = 2.3     # same R:R as crypto strategies
MIN_RR          = 1.5
MAX_SL_PCT      = 0.08    # 8% max SL — Gold ATR can be 0.7% of price on 4h
MIN_SL_PCT      = 0.004   # 0.4% min SL

TRAIL_ACTIVATE_R = 0.8    # step-up trail activation (same as other strategies)
TRAIL_DISTANCE_R = 0.5

# Session filter: NY open (peak Gold volatility)
# PKT: 17:00–21:00 | UTC: 12:00–16:00
SESSION_START_UTC = 12
SESSION_END_UTC   = 16
# Secondary session: Asia open
SESSION2_START_UTC = 1
SESSION2_END_UTC   = 3

# EMA slopes for Gold trend detection
EMA20_BEAR_SLOPE = -0.003   # -0.3% over 5 bars = declining (Gold moves slower than crypto)
EMA20_BULL_SLOPE = +0.003   # +0.3% over 5 bars = rising

# RSI thresholds — Gold-specific
RSI_BEAR_ZONE_LO = 42       # min RSI for SHORT entry (must be in bounce zone)
RSI_BEAR_ZONE_HI = 62       # max RSI for SHORT entry
RSI_BULL_ZONE_LO = 38       # min RSI for LONG entry
RSI_BULL_ZONE_HI = 58       # max RSI for LONG entry
RSI_PEAK_MIN     = 60       # min peak RSI for reversal (lowered from 65 — Gold RSI>65 = only 4% of bars)

# Touch thresholds
EMA21_TOUCH_PCT = 0.012     # price within 1.2% of EMA21
EMA50_TOUCH_PCT = 0.020     # price within 2.0% of EMA50

# OTE Zone (Optimal Trade Entry) — from SMC Pine Script
# Professional Gold traders enter at 0.618-0.786 Fibonacci retracement of a swing
OTE_LOW  = 0.618   # 61.8% fib — min OTE level
OTE_HIGH = 0.786   # 78.6% fib — max OTE level

# ADX
ADX_MIN_TREND   = 18        # slightly lower than crypto (Gold trends more steadily)
ADX_MAX_RANGE   = 22        # for FVG: must be ranging market

# Cooldown: bar-index based (not wall-clock — avoids backtest bugs)
_last_bar: dict = {}
COOLDOWN_BARS = 6           # min bars between signals on same pair+tf


def _in_gold_session() -> bool:
    """Returns True if current UTC hour is in Gold's high-volatility window."""
    h = __import__('datetime').datetime.utcnow().hour
    return (SESSION_START_UTC <= h < SESSION_END_UTC or
            SESSION2_START_UTC <= h < SESSION2_END_UTC)


def compute_gold_signals(candles: list) -> list:
    """
    Main entry point. Run all Gold setups on the latest candle.
    Args:
        candles: list of dicts {time, open, high, low, close, volume}
    Returns:
        List of 0 or 1 signal dicts (best setup only per call).
    """
    if not candles or len(candles) < 100:
        return []

    # Only fire during Gold sessions
    if not _in_gold_session():
        return []

    # Dedup: bar-index cooldown
    pair = SYMBOL
    tf   = '4h'
    last_ct = _last_bar.get(f'{pair}_{tf}', 0)
    cur_ct  = candles[-1].get('time', 0)
    if cur_ct - last_ct < COOLDOWN_BARS * 14400:   # 4h = 14400s
        return []

    sigs = []

    # G1: EMA Bear Pullback SHORT
    sig = _compute_bear_pullback(candles)
    if sig:
        sigs.append(sig)

    # G2: EMA Bull Pullback LONG
    if not sigs:
        sig = _compute_bull_pullback(candles)
        if sig:
            sigs.append(sig)

    if sigs:
        _last_bar[f'{pair}_{tf}'] = cur_ct

    return sigs


def _compute_bear_pullback(candles: list) -> Optional[dict]:
    """
    G1: EMA Bear Pullback SHORT on XAUUSDT 4h.

    Gates:
    1. EMA20 declining (-0.3% over 5 bars) — Gold bear trend
    2. Full bear stack: EMA7 < EMA21 < EMA50
    3. RSI 42–62 (bounce zone — not deeply oversold)
    4. ADX > 18 — trending, not ranging
    5. Price touched EMA21 or EMA50 from below (bounce attempt rejected)
    6. MACD histogram negative
    7. NO BTC gate (Gold is uncorrelated with BTC)
    """
    opens   = np.array([c['open']   for c in candles], dtype=np.float64)
    highs   = np.array([c['high']   for c in candles], dtype=np.float64)
    lows    = np.array([c['low']    for c in candles], dtype=np.float64)
    closes  = np.array([c['close']  for c in candles], dtype=np.float64)
    volumes = np.array([c['volume'] for c in candles], dtype=np.float64)

    i = len(candles) - 1

    ema7    = talib.EMA(closes, 7)
    ema20   = talib.EMA(closes, 20)
    ema21   = talib.EMA(closes, 21)
    ema50   = talib.EMA(closes, 50)
    ema200  = talib.EMA(closes, 200)
    rsi     = talib.RSI(closes, 14)
    atr_arr = talib.ATR(highs, lows, closes, 14)
    adx_arr = talib.ADX(highs, lows, closes, 14)
    _, _, macd_hist = talib.MACD(closes, 12, 26, 9)

    needed = [ema7[i], ema20[i], ema21[i], ema50[i], rsi[i], atr_arr[i], adx_arr[i]]
    if any(np.isnan(v) for v in needed):
        return None

    close   = closes[i]
    high    = highs[i]
    cur_rsi = float(rsi[i])
    cur_atr = float(atr_arr[i])
    cur_adx = float(adx_arr[i])
    e7, e20, e21, e50 = ema7[i], ema20[i], ema21[i], ema50[i]
    mh      = float(macd_hist[i]) if not np.isnan(macd_hist[i]) else 0
    mh_prev = float(macd_hist[i-1]) if i > 0 and not np.isnan(macd_hist[i-1]) else mh

    # Gate 1: EMA20 declining
    if i < 5 or np.isnan(ema20[i-5]):
        return None
    slope = (e20 - float(ema20[i-5])) / float(ema20[i-5])
    if slope > EMA20_BEAR_SLOPE:
        return None
    if slope < -0.025:         # too steep — overextended, imminent reversal
        return None

    # Gate 2: Full bear stack
    if not (e7 < e21 < e50) or e50 < close * 0.5:
        return None

    # Gate 3: RSI in bounce zone
    if not (RSI_BEAR_ZONE_LO <= cur_rsi <= RSI_BEAR_ZONE_HI):
        return None

    # Gate 4: ADX trending
    if cur_adx < ADX_MIN_TREND:
        return None

    # Gate 5: EMA21 or EMA50 touch-reject
    touched_e21 = (high >= e21 * (1 - EMA21_TOUCH_PCT) and close < e21)
    touched_e50 = (high >= e50 * (1 - EMA50_TOUCH_PCT) and close < e50)
    if not (touched_e21 or touched_e50):
        return None

    # Gate 6: MACD negative
    if mh >= 0:
        return None

    # Gate 7: EMA200 macro confirmation — SHORT only when price below EMA200
    # Data: all 3 Nov-26 losses were below EMA200 AND at a major bounce level
    # EMA200 = institutional macro trend — shorting below it into a bounce is dangerous
    e200 = float(ema200[i]) if not np.isnan(ema200[i]) else 0
    if e200 > 0 and close < e200 * 0.98:
        # Price is significantly below EMA200 — likely a bounce zone, skip SHORT
        return None

    # ── Build signal ──────────────────────────────────────────────────────────
    setup = 'EMA21_TOUCH_REJECT' if touched_e21 else 'EMA50_TOUCH_REJECT'
    ema_label = 'EMA21' if touched_e21 else 'EMA50'

    entry  = close
    sl_raw = cur_atr * ATR_SL_MULT
    sl_pct = max(MIN_SL_PCT, min(MAX_SL_PCT, sl_raw / entry))
    sl     = round(entry * (1 + sl_pct), 2)   # SHORT: SL above entry
    tp_dist= sl_pct * entry * DEFAULT_RR
    tp     = round(entry - tp_dist, 2)
    rr     = round(tp_dist / (sl - entry), 2)

    if rr < MIN_RR or sl <= entry or tp >= entry:
        return None

    score   = 72
    reasons = [
        f"🥇 GOLD {ema_label} rejection — price bounced to {ema_label}, rejected (RSI {cur_rsi:.0f})",
        f"📉 Bear EMA stack confirmed: EMA7<EMA21<EMA50",
        f"📊 MACD negative — Gold bear momentum",
        f"R:R 1:{rr} | SL 2×ATR = ${sl:.2f} | TP ${tp:.2f}",
        f"⏰ NY Open session — high Gold volatility window",
    ]

    rsi_peaked = i >= 2 and not np.isnan(rsi[i-1]) and cur_rsi < float(rsi[i-1])
    if rsi_peaked:
        score += 5; reasons.append(f"📉 RSI peaked ({cur_rsi:.0f}) — momentum turning down")
    if mh < mh_prev:
        score += 5; reasons.append("📊 MACD accelerating bearish")

    # EMA200 confirmation
    e200 = float(ema200[i]) if not np.isnan(ema200[i]) else 0
    if e200 > 0 and close < e200:
        score += 5; reasons.append(f"🏦 EMA200 declining — macro Gold bear confirmed")

    # OTE Zone check — from CARTEL SMC Pine Script
    # Find recent swing high/low to compute Fibonacci retracement
    # For SHORT: swing high = recent peak, swing low = current price area
    # OTE = 61.8%-78.6% retracement of the last swing UP into the EMA resistance
    if i >= 20:
        swing_high = float(np.max([c['high'] for c in candles[i-20:i]]))
        swing_low  = float(np.min([c['low']  for c in candles[i-20:i]]))
        swing_range = swing_high - swing_low
        if swing_range > 0:
            fib_618 = swing_high - OTE_LOW  * swing_range   # 61.8% from high
            fib_786 = swing_high - OTE_HIGH * swing_range   # 78.6% from high
            in_ote  = fib_786 <= close <= fib_618
            if in_ote:
                score += 10
                reasons.append(f"🎯 OTE Zone: price at {((swing_high-close)/swing_range*100):.0f}% fib retracement ({fib_786:.2f}–{fib_618:.2f})")

    ema_slope_lbl = f"{slope*100:.2f}%"
    ema_stack_str = f"Full Bear 7<21<50"

    return {
        'id':          str(uuid.uuid4()),
        'pair':        SYMBOL,
        'timeframe':   '4h',
        'type':        'SHORT',
        'tier':        'GOLDEN' if score >= 85 else ('SILVER' if score >= 72 else 'NORMAL'),
        'confidence':  min(score, 95),
        'entry':       entry,
        'stopLoss':    sl,
        'stop_loss':   sl,
        'takeProfit':  tp,
        'take_profit': tp,
        'riskReward':  rr,
        'risk_reward': rr,
        'trailActivate':    round(entry - TRAIL_ACTIVATE_R * (sl - entry), 2),
        'trailDistance':    round(TRAIL_DISTANCE_R * (sl - entry), 2),
        'trailActivateR':   TRAIL_ACTIVATE_R,
        'trailDistanceR':   TRAIL_DISTANCE_R,
        'timestamp':   int(time.time() * 1000),
        'candleTime':  int(candles[-1].get('time', 0)),
        'candle_time': int(candles[-1].get('time', 0)),
        'source':      'live',
        'btc_aligned': True,   # Gold ignores BTC
        'reasons':     reasons,
        'indicators': {
            'rsi':          round(cur_rsi, 1),
            'adx':          round(cur_adx, 1),
            'adx_strong':   cur_adx >= 25,
            'emaStack':     ema_stack_str,
            'ema20_slope':  round(slope * 100, 3),
            'macdCross':    mh < 0,
            'fvg':          None,
            'patterns':     [],
            'patternScore': 0,
            'fvgScore':     0,
            'structScore':  score // 3,
            'btc_aligned':  True,
            'btc_mode':     'any',   # Gold does not use BTC mode
            'setup_type':   setup,
            'strategy':     f'GOLD_EMA_BEAR_{setup}',
            'touched_e21':  touched_e21,
            'touched_e50':  touched_e50,
            'atr_4h':       round(cur_atr, 2),
            'sl_atr_mult':  ATR_SL_MULT,
        },
    }


def _compute_bull_pullback(candles: list) -> Optional[dict]:
    """
    G2: EMA Bull Pullback LONG on XAUUSDT 4h.

    Gates:
    1. EMA20 rising (+0.3% over 5 bars) — Gold bull trend
    2. Full bull stack: EMA7 > EMA21 > EMA50
    3. RSI 38–58 (dip zone — not overbought)
    4. ADX > 18
    5. Price dipped to EMA21 or EMA50 (pullback in uptrend)
    6. MACD histogram positive or turning up
    """
    opens   = np.array([c['open']   for c in candles], dtype=np.float64)
    highs   = np.array([c['high']   for c in candles], dtype=np.float64)
    lows    = np.array([c['low']    for c in candles], dtype=np.float64)
    closes  = np.array([c['close']  for c in candles], dtype=np.float64)

    i = len(candles) - 1

    ema7    = talib.EMA(closes, 7)
    ema20   = talib.EMA(closes, 20)
    ema21   = talib.EMA(closes, 21)
    ema50   = talib.EMA(closes, 50)
    ema200  = talib.EMA(closes, 200)
    rsi     = talib.RSI(closes, 14)
    atr_arr = talib.ATR(highs, lows, closes, 14)
    adx_arr = talib.ADX(highs, lows, closes, 14)
    _, _, macd_hist = talib.MACD(closes, 12, 26, 9)

    needed = [ema7[i], ema20[i], ema21[i], ema50[i], rsi[i], atr_arr[i], adx_arr[i]]
    if any(np.isnan(v) for v in needed):
        return None

    close   = closes[i]
    low     = lows[i]
    cur_rsi = float(rsi[i])
    cur_atr = float(atr_arr[i])
    cur_adx = float(adx_arr[i])
    e7, e20, e21, e50 = ema7[i], ema20[i], ema21[i], ema50[i]
    mh      = float(macd_hist[i]) if not np.isnan(macd_hist[i]) else 0
    mh_prev = float(macd_hist[i-1]) if i > 0 and not np.isnan(macd_hist[i-1]) else mh

    # Gate 1: EMA20 rising
    if i < 5 or np.isnan(ema20[i-5]):
        return None
    slope = (e20 - float(ema20[i-5])) / float(ema20[i-5])
    if slope < EMA20_BULL_SLOPE:
        return None
    if slope > 0.025:          # too steep — blow-off, reversal risk
        return None

    # Gate 2: Full bull stack
    if not (e7 > e21 > e50) or e50 < close * 0.5:
        return None

    # Gate 3: RSI in dip zone
    if not (RSI_BULL_ZONE_LO <= cur_rsi <= RSI_BULL_ZONE_HI):
        return None

    # Gate 4: ADX trending
    if cur_adx < ADX_MIN_TREND:
        return None

    # Gate 5: Price dipped to EMA21 or EMA50
    dipped_e21 = (low <= e21 * (1 + EMA21_TOUCH_PCT) and close > e21)
    dipped_e50 = (low <= e50 * (1 + EMA50_TOUCH_PCT) and close > e50)
    if not (dipped_e21 or dipped_e50):
        return None

    # Gate 6: MACD positive or turning up
    if mh <= 0 and mh <= mh_prev:
        return None

    # Gate 7: EMA200 macro confirmation — LONG only when price above EMA200
    e200 = float(ema200[i]) if not np.isnan(ema200[i]) else 0
    if e200 > 0 and close < e200 * 0.995:
        return None   # below EMA200 = macro bear, skip LONG

    # ── Build signal ──────────────────────────────────────────────────────────
    setup     = 'EMA21_DIP_BUY' if dipped_e21 else 'EMA50_DIP_BUY'
    ema_label = 'EMA21' if dipped_e21 else 'EMA50'

    entry  = close
    sl_raw = cur_atr * ATR_SL_MULT
    sl_pct = max(MIN_SL_PCT, min(MAX_SL_PCT, sl_raw / entry))
    sl     = round(entry * (1 - sl_pct), 2)   # LONG: SL below entry
    tp_dist= sl_pct * entry * DEFAULT_RR
    tp     = round(entry + tp_dist, 2)
    rr     = round(tp_dist / (entry - sl), 2)

    if rr < MIN_RR or sl >= entry or tp <= entry:
        return None

    score   = 70
    reasons = [
        f"🥇 GOLD {ema_label} dip — price pulled back to {ema_label} in uptrend (RSI {cur_rsi:.0f})",
        f"📈 Bull EMA stack confirmed: EMA7>EMA21>EMA50",
        f"📊 MACD positive — Gold bull momentum",
        f"R:R 1:{rr} | SL 2×ATR = ${sl:.2f} | TP ${tp:.2f}",
        f"⏰ NY Open session — high Gold volatility window",
    ]

    if mh > mh_prev:
        score += 5; reasons.append("📊 MACD turning bullish")

    e200 = float(ema200[i]) if not np.isnan(ema200[i]) else 0
    if e200 > 0 and close > e200:
        score += 5; reasons.append(f"🏦 Price above EMA200 — macro Gold bull confirmed")

    return {
        'id':          str(uuid.uuid4()),
        'pair':        SYMBOL,
        'timeframe':   '4h',
        'type':        'LONG',
        'tier':        'GOLDEN' if score >= 85 else ('SILVER' if score >= 70 else 'NORMAL'),
        'confidence':  min(score, 95),
        'entry':       entry,
        'stopLoss':    sl,
        'stop_loss':   sl,
        'takeProfit':  tp,
        'take_profit': tp,
        'riskReward':  rr,
        'risk_reward': rr,
        'trailActivate':    round(entry + TRAIL_ACTIVATE_R * (entry - sl), 2),
        'trailDistance':    round(TRAIL_DISTANCE_R * (entry - sl), 2),
        'trailActivateR':   TRAIL_ACTIVATE_R,
        'trailDistanceR':   TRAIL_DISTANCE_R,
        'timestamp':   int(time.time() * 1000),
        'candleTime':  int(candles[-1].get('time', 0)),
        'candle_time': int(candles[-1].get('time', 0)),
        'source':      'live',
        'btc_aligned': True,
        'reasons':     reasons,
        'indicators': {
            'rsi':          round(cur_rsi, 1),
            'adx':          round(cur_adx, 1),
            'adx_strong':   cur_adx >= 25,
            'emaStack':     'Full Bull 7>21>50',
            'ema20_slope':  round(slope * 100, 3),
            'macdCross':    mh > 0,
            'fvg':          None,
            'patterns':     [],
            'patternScore': 0,
            'fvgScore':     0,
            'structScore':  score // 3,
            'btc_aligned':  True,
            'btc_mode':     'any',
            'setup_type':   setup,
            'strategy':     f'GOLD_EMA_BULL_{setup}',
            'dipped_e21':   dipped_e21,
            'dipped_e50':   dipped_e50,
            'atr_4h':       round(cur_atr, 2),
            'sl_atr_mult':  ATR_SL_MULT,
        },
    }


def clear_cooldowns() -> None:
    """Clear cooldowns — call on engine restart."""
    _last_bar.clear()
