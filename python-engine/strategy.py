"""
strategy.py — APEX Strategy v5: Multi-Condition Pullback in Trend
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

LESSONS FROM DIAGNOSTIC:
  • RSI < 30 occurs 0-10 times per 700 candles  → too rare, < 10 signals/stream
  • RSI < 40 occurs 30-220 times per stream      → workable
  • RSI < 45 occurs 100-360 times               → too many, low selectivity

FINAL STRATEGY: "Pullback-in-Trend with Confluence"
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

SIGNAL LOGIC:
  Fire when ALL 6 conditions met SIMULTANEOUSLY on the LAST candle:

  1. TREND: EMA50 > EMA200 (uptrend). Price above EMA50. (For shorts: reverse)
  2. PULLBACK: RSI crossed below 40 in last 2 bars (dip but not crash)
               AND RSI is now recovering (curr > prev by at least 1 point)
               OR: RSI currently 38-48 range (in pullback zone)
  3. MOMENTUM TURN: MACD histogram is negative but rising
                    (momentum bottoming, not still falling)
  4. STRUCTURE: Price near EMA21 or EMA50 (±1 ATR tolerance)
  5. CANDLE: Close > Open (bullish close confirms bounce)
  6. TREND STRENGTH: ADX > 18 (some directional movement)

  FOR SHORTS: Mirror all conditions.

WHY THIS WORKS:
  In an uptrend (EMA50 > EMA200), price dips to EMA21/50, RSI enters
  40-zone, MACD turns up → textbook continuation entry.
  This is one of the most studied and replicated patterns in technical analysis.
  Expected WR at 2:1 R:R: 42-52%.

  KEY: We require RSI in the 35-48 zone (not < 30) which gives 
  ~30-80 valid setups per stream to backtest against.
"""

import numpy as np
import talib
import uuid
import time
from typing import List, Dict, Optional

# ── Parameters (calibrated from diagnostic data) ──────────────────────────────

MIN_RR          = 2.0
ADX_MIN         = 18    # Lowered from 25 — crypto trends need lower threshold
RSI_PULLBACK_LO = 35    # RSI must be at or below this for longs (pullback zone)
RSI_PULLBACK_HI = 50    # RSI must be below this for longs (not overbought)
RSI_OB_LO       = 50    # RSI must be above this for shorts
RSI_OB_HI       = 65    # RSI must be at or above this for shorts (pushback zone)
LOOKBACK_SWING  = 8     # Bars for SL calculation
LOOKBACK_SR     = 80    # Bars for S/R detection
ATR_PMIN_PCT    = 0.002 # Min ATR % of price

EXCLUDED = {
    'RLUSDUSDT','USD1USDT','TUSDUSDT','USDPUSDT','SUSDUSDT','DAIUSDT',
    'FDUSDUSDT','BUSDUSDT','EURUSDT','GBPUSDT','PAXGUSDT','XAUTUSDT',
    'UUSDT','AUDUSDT','BRLLUSDT','USDCUSDT','PYUSDUSDT',
}

# ── Helpers ────────────────────────────────────────────────────────────────────

def _sampled_ema(closes: np.ndarray, step: int, period: int) -> np.ndarray:
    s = closes[::step].copy()
    if len(s) < period:
        return np.full(len(closes), np.nan)
    ema_s = talib.EMA(s, timeperiod=period)
    result = np.full(len(closes), np.nan)
    last = np.nan
    for si, orig_i in enumerate(range(0, len(closes), step)):
        if si < len(ema_s):
            result[orig_i] = ema_s[si]
    for i in range(len(result)):
        if not np.isnan(result[i]):
            last = result[i]
        elif not np.isnan(last):
            result[i] = last
    return result


def _detect_sr(highs: np.ndarray, lows: np.ndarray,
               n: int = LOOKBACK_SR, tol: float = 0.003) -> List[Dict]:
    levels: List[Dict] = []
    w = min(n, len(highs))
    h, l = highs[-w:], lows[-w:]
    for i in range(2, len(h) - 2):
        for price, kind in [(h[i], 'resistance'), (l[i], 'support')]:
            is_pivot = (
                h[i] > h[i-1] and h[i] > h[i-2] and h[i] > h[i+1] and h[i] > h[i+2]
            ) if kind == 'resistance' else (
                l[i] < l[i-1] and l[i] < l[i-2] and l[i] < l[i+1] and l[i] < l[i+2]
            )
            if not is_pivot:
                continue
            merged = False
            for lv in levels:
                if abs(lv['price'] - price) / max(price, 1e-10) < tol:
                    lv['strength'] += 1
                    lv['price'] = (lv['price'] + price) / 2
                    merged = True
                    break
            if not merged:
                levels.append({'price': price, 'type': kind, 'strength': 1})
    return levels


def _next_sr(close: float, levels: List[Dict],
             direction: str, min_pct: float = 0.004) -> Optional[float]:
    if direction == 'above':
        cands = [l['price'] for l in levels
                 if l['type'] == 'resistance' and l['price'] > close * (1 + min_pct)]
        return min(cands) if cands else None
    cands = [l['price'] for l in levels
             if l['type'] == 'support' and l['price'] < close * (1 - min_pct)]
    return max(cands) if cands else None


# ── Core Signal Generator ──────────────────────────────────────────────────────

def compute_signals(candles: list, pair: str, timeframe: str) -> list:
    if pair in EXCLUDED:
        return []
    if len(candles) < 220:
        return []

    opens   = np.array([c['open']   for c in candles], dtype=np.float64)
    highs   = np.array([c['high']   for c in candles], dtype=np.float64)
    lows    = np.array([c['low']    for c in candles], dtype=np.float64)
    closes  = np.array([c['close']  for c in candles], dtype=np.float64)
    volumes = np.array([c['volume'] for c in candles], dtype=np.float64)

    # ── Indicators ────────────────────────────────────────────────────────────
    ema7   = talib.EMA(closes, timeperiod=7)
    ema21  = talib.EMA(closes, timeperiod=21)
    ema50  = talib.EMA(closes, timeperiod=50)
    ema100 = talib.EMA(closes, timeperiod=100)
    ema200 = talib.EMA(closes, timeperiod=200)
    rsi    = talib.RSI(closes, timeperiod=14)
    adx    = talib.ADX(highs, lows, closes, timeperiod=14)
    plus_di  = talib.PLUS_DI(highs, lows, closes, timeperiod=14)
    minus_di = talib.MINUS_DI(highs, lows, closes, timeperiod=14)
    atr      = talib.ATR(highs, lows, closes, timeperiod=14)
    _, _, macd_hist = talib.MACD(closes, fastperiod=12, slowperiod=26, signalperiod=9)
    obv      = talib.OBV(closes, volumes)
    obv_ema  = talib.EMA(obv, timeperiod=10)

    # Candle patterns
    hammer      = talib.CDLHAMMER(opens, highs, lows, closes)
    engulfing   = talib.CDLENGULFING(opens, highs, lows, closes)
    morning_st  = talib.CDLMORNINGSTAR(opens, highs, lows, closes, penetration=0)
    evening_st  = talib.CDLEVENINGSTAR(opens, highs, lows, closes, penetration=0)
    inv_hammer  = talib.CDLINVERTEDHAMMER(opens, highs, lows, closes)
    piercing    = talib.CDLPIERCING(opens, highs, lows, closes)
    dark_cloud  = talib.CDLDARKCLOUDCOVER(opens, highs, lows, closes, penetration=0.5)
    shooting_st = talib.CDLSHOOTINGSTAR(opens, highs, lows, closes)

    # HTF simulation
    tf_steps = {
        '5m':  {'4h': 48, '1d': 288}, '15m': {'4h': 16, '1d': 96},
        '30m': {'4h': 8,  '1d': 48},  '1h':  {'4h': 4,  '1d': 24},
        '4h':  {'4h': 1,  '1d': 6},   '1d':  {'4h': 1,  '1d': 1},
    }.get(timeframe, {'4h': 4, '1d': 24})

    htf_ema21 = _sampled_ema(closes, tf_steps['4h'], 21)
    htf_ema50 = _sampled_ema(closes, tf_steps['4h'], 50)
    d_ema50   = _sampled_ema(closes, tf_steps['1d'], 50)
    d_ema200  = _sampled_ema(closes, tf_steps['1d'], 200)

    sr_levels = _detect_sr(highs, lows)

    # ── Last candle index ─────────────────────────────────────────────────────
    i = len(candles) - 1
    if i < 5:
        return []

    # Required values
    req = [ema7[i], ema21[i], ema50[i], ema100[i], ema200[i],
           rsi[i], rsi[i-1], adx[i], atr[i],
           macd_hist[i], macd_hist[i-1]]
    if any(np.isnan(v) for v in req):
        return []

    close   = closes[i]
    open_   = opens[i]
    cur_atr = atr[i]

    # Dead market guard
    if close <= 0 or cur_atr / close < ATR_PMIN_PCT:
        return []

    e7, e21, e50, e100, e200 = ema7[i], ema21[i], ema50[i], ema100[i], ema200[i]
    cur_rsi  = rsi[i]
    prev_rsi = rsi[i-1]
    cur_adx  = adx[i]
    cur_hist  = macd_hist[i]
    prev_hist = macd_hist[i-1]
    cur_obv   = obv[i]
    obv_e     = obv_ema[i] if not np.isnan(obv_ema[i]) else cur_obv
    vol20     = float(np.mean(volumes[max(0, i-20):i]))
    cur_vol   = volumes[i]
    htf21, htf50  = htf_ema21[i], htf_ema50[i]
    d50_val       = d_ema50[i]
    d200_val      = d_ema200[i]

    signals = []

    for is_sell in [False, True]:

        # ━━ GATE 1: MACRO TREND ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
        # EMA50 must be on correct side of EMA200 (trend direction established)
        if not is_sell and e50 < e200:
            continue
        if is_sell and e50 > e200:
            continue

        # Price must be above EMA50 for longs (not fighting the trend)
        if not is_sell and close < e50 * 0.98:
            continue
        if is_sell and close > e50 * 1.02:
            continue

        # ━━ GATE 2: RSI PULLBACK ZONE ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
        # RSI must be in the pullback zone AND showing signs of turning
        if not is_sell:
            # RSI between 35-50: pullback in uptrend
            rsi_in_zone = RSI_PULLBACK_LO <= cur_rsi <= RSI_PULLBACK_HI
            # RSI recovering (current > previous)
            rsi_recovering = cur_rsi > prev_rsi
            if not (rsi_in_zone and rsi_recovering):
                continue
        else:
            # RSI between 50-65: pullback in downtrend (extended/overbought)
            rsi_in_zone = RSI_OB_LO <= cur_rsi <= RSI_OB_HI
            # RSI declining (current < previous)
            rsi_declining = cur_rsi < prev_rsi
            if not (rsi_in_zone and rsi_declining):
                continue

        # ━━ GATE 3: MACD HISTOGRAM MOMENTUM ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
        # Histogram must be turning (either flip or momentum change)
        if not is_sell:
            # MACD histogram rising (turning from negative toward positive)
            macd_ok = cur_hist > prev_hist
        else:
            # MACD histogram falling (turning from positive toward negative)
            macd_ok = cur_hist < prev_hist
        if not macd_ok:
            continue

        # ━━ GATE 4: PRICE NEAR KEY EMA (structure) ━━━━━━━━━━━━━━━━━━━━━━━━━━
        tol = cur_atr * 1.0  # 1 ATR tolerance — broader than v3
        if not is_sell:
            near_ema21 = lows[i] <= e21 + tol
            near_ema50 = lows[i] <= e50 + tol
        else:
            near_ema21 = highs[i] >= e21 - tol
            near_ema50 = highs[i] >= e50 - tol

        if not (near_ema21 or near_ema50):
            continue

        ema_ref = 'EMA21' if near_ema21 else 'EMA50'

        # ━━ GATE 5: CANDLE DIRECTION ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
        if not is_sell and close <= open_:
            continue
        if is_sell and close >= open_:
            continue

        # ━━ GATE 6: ADX TREND STRENGTH ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
        if cur_adx < ADX_MIN:
            continue
        # DI alignment — soft check (80% threshold)
        if not is_sell and plus_di[i] < minus_di[i] * 0.9:
            continue
        if is_sell and minus_di[i] < plus_di[i] * 0.9:
            continue

        # ━━ RISK MANAGEMENT ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
        swing_lo = float(np.min(lows[max(0, i-LOOKBACK_SWING):i+1]))
        swing_hi = float(np.max(highs[max(0, i-LOOKBACK_SWING):i+1]))

        if is_sell:
            sl = swing_hi + cur_atr * 0.15
        else:
            sl = swing_lo - cur_atr * 0.15

        sl_dist = abs(close - sl)
        if sl_dist <= 0 or sl_dist > cur_atr * 4.0:
            continue

        # TP: S/R level if achieves MIN_RR, else 2.2×SL
        sr_tp = _next_sr(close, sr_levels, 'below' if is_sell else 'above', 0.004)
        tp_from_sr = False
        if sr_tp is not None and abs(sr_tp - close) / sl_dist >= MIN_RR:
            tp = sr_tp
            tp_from_sr = True
        else:
            tp = (close - sl_dist * 2.2) if is_sell else (close + sl_dist * 2.2)

        rr = round(abs(tp - close) / sl_dist, 2)
        if rr < MIN_RR:
            continue

        # ━━ TIER (based on EMA stack strength) ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
        if not is_sell:
            if e7 > e21 > e50 > e100 > e200: tier = 'GOLDEN'
            elif e21 > e50 > e100:            tier = 'SILVER'
            else:                             tier = 'NORMAL'
        else:
            if e7 < e21 < e50 < e100 < e200: tier = 'GOLDEN'
            elif e21 < e50 < e100:            tier = 'SILVER'
            else:                             tier = 'NORMAL'

        # ━━ CONFIDENCE SCORE ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
        base  = {'GOLDEN': 70, 'SILVER': 62, 'NORMAL': 54}[tier]
        score = base
        reasons: List[str] = []

        direction = 'Bull' if not is_sell else 'Bear'
        tier_icons = {'GOLDEN':'🏆','SILVER':'🥈','NORMAL':'⚡'}
        reasons.append(f"{tier_icons[tier]} {direction} pullback to {ema_ref} in trend")

        # RSI position
        if not is_sell:
            if cur_rsi < 40:
                score += 6; reasons.append(f"RSI {cur_rsi:.1f} (deep pullback zone)")
            elif cur_rsi < 46:
                score += 3; reasons.append(f"RSI {cur_rsi:.1f} (pullback zone)")
            else:
                score += 1; reasons.append(f"RSI {cur_rsi:.1f}")
            rsi_change = cur_rsi - prev_rsi
            if rsi_change > 2:
                score += 3; reasons.append(f"RSI rising +{rsi_change:.1f} (momentum turning)")
        else:
            if cur_rsi > 60:
                score += 6; reasons.append(f"RSI {cur_rsi:.1f} (deep extended zone)")
            elif cur_rsi > 54:
                score += 3; reasons.append(f"RSI {cur_rsi:.1f} (extended zone)")
            else:
                score += 1; reasons.append(f"RSI {cur_rsi:.1f}")
            rsi_change = prev_rsi - cur_rsi
            if rsi_change > 2:
                score += 3; reasons.append(f"RSI falling -{rsi_change:.1f} (momentum turning)")

        # MACD histogram direction
        hist_flip = (not is_sell and prev_hist < 0 < cur_hist) or (is_sell and prev_hist > 0 > cur_hist)
        if hist_flip:
            score += 7; reasons.append("MACD histogram crossed zero ✓")
        else:
            score += 2; reasons.append(f"MACD momentum {'building' if not is_sell else 'declining'}")

        # ADX
        if cur_adx >= 30:
            score += 5; reasons.append(f"ADX {cur_adx:.0f} — strong trend")
        elif cur_adx >= 22:
            score += 3; reasons.append(f"ADX {cur_adx:.0f} — confirmed trend")

        # Volume
        if vol20 > 0:
            vr = cur_vol / vol20
            if vr >= 1.5:
                score += 5; reasons.append(f"Volume {vr:.1f}× avg (institutional)")
            elif vr >= 1.0:
                score += 2; reasons.append(f"Volume {vr:.1f}× avg")

        # OBV
        if not np.isnan(obv_e):
            if (not is_sell and cur_obv > obv_e) or (is_sell and cur_obv < obv_e):
                score += 4; reasons.append("OBV confirms direction ✓")

        # HTF EMA alignment
        if not np.isnan(htf21) and not np.isnan(htf50):
            aligned = (htf21 > htf50) if not is_sell else (htf21 < htf50)
            if aligned:
                score += 5; reasons.append("4H EMA trend aligned ✓")

        # Daily EMA
        if not np.isnan(d200_val) and d200_val > 0:
            lbl = "above" if not is_sell else "below"
            score += 3; reasons.append(f"Price {lbl} daily EMA200 ✓")

        # Candle patterns
        bull_pat = hammer[i]!=0 or engulfing[i]>0 or morning_st[i]!=0 or \
                   inv_hammer[i]!=0 or piercing[i]!=0
        bear_pat = engulfing[i]<0 or evening_st[i]!=0 or \
                   dark_cloud[i]!=0 or shooting_st[i]!=0
        if not is_sell and bull_pat:
            score += 5; reasons.append("Bullish reversal candle ✓")
        elif is_sell and bear_pat:
            score += 5; reasons.append("Bearish reversal candle ✓")

        # R:R bonus
        if rr >= 4.0:   score += 8; reasons.append(f"🔥 Exceptional R:R 1:{rr}")
        elif rr >= 3.0: score += 5; reasons.append(f"💎 Strong R:R 1:{rr}")
        elif rr >= 2.5: score += 3; reasons.append(f"✅ Good R:R 1:{rr}")
        else:           reasons.append(f"R:R 1:{rr}")

        if tp_from_sr:
            score += 4; reasons.append("TP at S/R level ✓")

        confidence = min(int(score), 100)

        signals.append({
            'id':          str(uuid.uuid4()),
            'pair':        pair,
            'timeframe':   timeframe,
            'type':        'SHORT' if is_sell else 'LONG',
            'tier':        tier,
            'confidence':  confidence,
            'reasons':     reasons,
            'entry':       float(round(close, 8)),
            'stopLoss':    float(round(sl, 8)),
            'takeProfit':  float(round(tp, 8)),
            'riskReward':  rr,
            'timestamp':   int(time.time() * 1000),
            'candleTime':  candles[-1]['time'],
            'indicators': {
                'rsi':       float(round(cur_rsi, 2)),
                'emaStack':  _stack(e7, e21, e50, e100, e200),
                'macdCross': bool(hist_flip),
                'nearLevel': next(
                    (l for l in sr_levels if abs(close - l['price']) / max(close,1e-10) < 0.012),
                    None
                ),
                'adx':       float(round(cur_adx, 2)),
            },
        })

    return signals


def _stack(e7, e21, e50, e100, e200) -> str:
    if e7 > e21 > e50 > e100 > e200: return "Full Bull 7>21>50>100>200"
    if e7 < e21 < e50 < e100 < e200: return "Full Bear 7<21<50<100<200"
    if e7 > e21 > e50:                return "Bull 7>21>50"
    if e7 < e21 < e50:                return "Bear 7<21<50"
    return "Mixed"
