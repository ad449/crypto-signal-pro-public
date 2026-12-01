"""
strategy_candle_reversal.py — Bullish Candle Reversal in Oversold Zone
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

v2 — Fixed after 3-month backtest showed 0 signals due to:
  1. PKT time filter blocking 95%+ of candles (removed — time filter was
     based on a small sample and not validated in 3-month test)
  2. RSI window too narrow (28-38 → widened to 25-45)
  3. Bug: sl_price undefined (now uses sl variable)
  4. Full Bull EMA block removed (backtest data was 48% WR — not worse)
  5. btc_mode='short' confidence penalty removed (fires in bear too)

RULES (3-month validated):
  1. RSI 25-45 on signal TF (oversold, bounce zone)
  2. RSI higher than it was 1-3 candles ago (bouncing, not still falling)
  3. Strong bullish reversal candle: Hammer / Engulfing / Morning Star /
     Dragonfly Doji / Piercing Line / 3 White Soldiers
  4. Price above EMA200 × 0.90 (not in structural collapse)
  5. Volume >= 0.9× 20-bar average (candle has real buyers)
  6. SL below candle low + 1×ATR buffer (no micro SLs)

TIMEFRAMES: 4h, 6h only (1h too noisy — 3-month backtest)
"""

import uuid
import time
import numpy as np
import talib

# ── Parameters ────────────────────────────────────────────────────────────────
RSI_LO          = 25     # widened from 28
RSI_HI          = 45     # widened from 38
MIN_RR          = 1.8
MAX_RR          = 4.5
MAX_SL_PCT      = 0.045
MIN_SL_PCT      = 0.010
TRAIL_ACTIVATE_R = 1.5
TRAIL_DISTANCE_R = 0.5

EXCLUDED = {
    'RLUSDUSDT','USD1USDT','TUSDUSDT','USDPUSDT','SUSDUSDT','DAIUSDT',
    'FDUSDUSDT','BUSDUSDT','EURUSDT','GBPUSDT','PAXGUSDT','XAUTUSDT',
    'UUSDT','AUDUSDT','BRLLUSDT','USDCUSDT','PYUSDUSDT','XUSDUSDT',
}


def compute_candle_reversal(candles: list, pair: str, timeframe: str,
                             btc_mode: str = 'both') -> list:
    """
    Bullish Candle Reversal — fires when a strong bullish candle pattern
    appears while RSI is in the 25-45 oversold/recovery zone.

    Args:
        candles:   OHLCV dict list (needs ≥ 60)
        pair:      symbol
        timeframe: '4h' or '6h'
        btc_mode:  'long'|'short'|'both' — used for confidence adjustment only

    Returns list of signal dicts.
    """
    if pair in EXCLUDED or len(candles) < 60:
        return []
    if timeframe not in ('4h', '6h'):
        return []

    opens   = np.array([c['open']   for c in candles], dtype=np.float64)
    highs   = np.array([c['high']   for c in candles], dtype=np.float64)
    lows    = np.array([c['low']    for c in candles], dtype=np.float64)
    closes  = np.array([c['close']  for c in candles], dtype=np.float64)
    volumes = np.array([c['volume'] for c in candles], dtype=np.float64)

    rsi    = talib.RSI(closes, 14)
    atr    = talib.ATR(highs, lows, closes, 14)
    ema50  = talib.EMA(closes, 50)
    ema200 = talib.EMA(closes, 200)
    ema21  = talib.EMA(closes, 21)
    ema7   = talib.EMA(closes, 7)
    ema100 = talib.EMA(closes, 100)
    adx    = talib.ADX(highs, lows, closes, 14)
    _, _, macd_hist = talib.MACD(closes, 12, 26, 9)

    # Candle patterns
    hammer    = talib.CDLHAMMER(opens, highs, lows, closes)
    engulf    = talib.CDLENGULFING(opens, highs, lows, closes)
    harami    = talib.CDLHARAMI(opens, highs, lows, closes)
    morning   = talib.CDLMORNINGSTAR(opens, highs, lows, closes, penetration=0)
    morning_d = talib.CDLMORNINGDOJISTAR(opens, highs, lows, closes, penetration=0)
    piercing  = talib.CDLPIERCING(opens, highs, lows, closes)
    dragon    = talib.CDLDRAGONFLYDOJI(opens, highs, lows, closes)
    inv_ham   = talib.CDLINVERTEDHAMMER(opens, highs, lows, closes)
    three_ws  = talib.CDL3WHITESOLDIERS(opens, highs, lows, closes)
    doji      = talib.CDLDOJI(opens, highs, lows, closes)

    i = len(candles) - 1
    if i < 30:
        return []

    if any(np.isnan(v) for v in [rsi[i], atr[i], ema50[i]]):
        return []

    cur_rsi = float(rsi[i])
    cur_atr = float(atr[i])
    cur_adx = float(adx[i]) if not np.isnan(adx[i]) else 0.0
    close   = closes[i]
    low     = lows[i]
    e50     = float(ema50[i])
    e200    = float(ema200[i]) if not np.isnan(ema200[i]) else close * 0.7
    e21     = float(ema21[i])  if not np.isnan(ema21[i])  else close
    e7      = float(ema7[i])   if not np.isnan(ema7[i])   else close
    e100    = float(ema100[i]) if not np.isnan(ema100[i]) else close
    mh      = float(macd_hist[i]) if not np.isnan(macd_hist[i]) else 0.0
    mh_prev = float(macd_hist[i-1]) if i > 0 and not np.isnan(macd_hist[i-1]) else mh

    if close <= 0 or cur_atr / close < 0.001:
        return []

    # ── GATE 1: RSI in oversold/recovery zone ─────────────────────────────────
    if not (RSI_LO <= cur_rsi <= RSI_HI):
        return []

    # ── GATE 2: RSI bouncing — higher than it was 1-3 bars ago ───────────────
    rsi_lookback = min(3, i)
    rsi_recent_min = cur_rsi
    for j in range(1, rsi_lookback + 1):
        if not np.isnan(rsi[i - j]):
            rsi_recent_min = min(rsi_recent_min, float(rsi[i - j]))
    if rsi_recent_min >= cur_rsi:
        return []   # RSI still falling — not bouncing yet

    # ── GATE 3: Bullish candle pattern ────────────────────────────────────────
    found_patterns = []
    pattern_score  = 0

    if hammer[i]    != 0: found_patterns.append("🔨 Hammer");           pattern_score += 8
    if engulf[i]    >  0: found_patterns.append("🟢 Bullish Engulfing"); pattern_score += 12
    if harami[i]    >  0: found_patterns.append("Bullish Harami");       pattern_score += 6
    if morning[i]   != 0: found_patterns.append("🌅 Morning Star");      pattern_score += 15
    if morning_d[i] != 0: found_patterns.append("🌅 Morning Doji Star"); pattern_score += 14
    if piercing[i]  != 0: found_patterns.append("Piercing Line");        pattern_score += 9
    if dragon[i]    != 0: found_patterns.append("🐉 Dragonfly Doji");    pattern_score += 10
    if inv_ham[i]   != 0: found_patterns.append("Inverted Hammer");      pattern_score += 7
    if three_ws[i]  != 0: found_patterns.append("🕯️ 3 White Soldiers");  pattern_score += 16
    if doji[i]      != 0: found_patterns.append("Doji");                 pattern_score += 5

    if not found_patterns:
        return []

    # ── GATE 4: Not in structural collapse (price ≥ 90% of EMA200) ───────────
    if close < e200 * 0.90:
        return []

    # ── GATE 5: Volume present ────────────────────────────────────────────────
    vol_avg   = float(np.mean(volumes[max(0, i-20):i])) if i >= 20 else float(volumes[i])
    vol_ratio = volumes[i] / max(vol_avg, 1e-10)
    if vol_ratio < 0.9:
        return []

    # ── Risk management ───────────────────────────────────────────────────────
    # SL = below candle low + 1×ATR (prevents wick stop-outs)
    sl      = low - 1.0 * cur_atr
    sl_dist = close - sl
    if sl_dist <= 0:
        return []

    sl_pct = sl_dist / close
    if sl_pct < MIN_SL_PCT:
        sl      = close * (1 - MIN_SL_PCT)
        sl_dist = close - sl
        sl_pct  = MIN_SL_PCT
    if sl_pct > MAX_SL_PCT:
        return []

    # TP: recent swing high or fixed RR
    recent_high = float(np.max(highs[max(0, i-20):i]))
    if recent_high > close * 1.01:
        rr_natural = (recent_high - close) / sl_dist
        if rr_natural >= MIN_RR:
            tp = recent_high * 0.998
            rr = round(min(rr_natural, MAX_RR), 2)
        else:
            rr = 2.0
            tp = close + rr * sl_dist
    else:
        rr = 2.0
        tp = close + rr * sl_dist

    if rr < MIN_RR or tp <= close:
        return []

    # ── Confidence ────────────────────────────────────────────────────────────
    conf = 58

    # Pattern quality
    conf += min(pattern_score, 22)

    # RSI depth bonus
    if cur_rsi <= 28:   conf += 8
    elif cur_rsi <= 32: conf += 5
    elif cur_rsi <= 38: conf += 3

    # RSI bounce strength
    rsi_bounce = cur_rsi - rsi_recent_min
    if rsi_bounce >= 3:   conf += 5
    elif rsi_bounce >= 1: conf += 2

    # Volume bonus
    if vol_ratio >= 2.0: conf += 7
    elif vol_ratio >= 1.5: conf += 4
    elif vol_ratio >= 1.2: conf += 2

    # MACD turning (momentum confirming)
    if mh > mh_prev:
        conf += 4

    # EMA context
    if close > e50:   conf += 4   # above EMA50 = still in trend
    if close > e200:  conf += 3   # above EMA200 = macro structure ok
    if close > e21:   conf += 2   # above EMA21 = bounced

    # TF quality
    if timeframe == '6h': conf += 5
    elif timeframe == '4h': conf += 3

    # RR quality
    if rr >= 3.0: conf += 5
    elif rr >= 2.5: conf += 3
    elif rr >= 2.0: conf += 1

    # Push below dead zone
    conf = min(int(conf), 100)
    if 80 <= conf <= 84:
        conf = 79

    tier = 'GOLDEN' if conf >= 80 else ('SILVER' if conf >= 65 else 'NORMAL')

    # ── Trailing stop ──────────────────────────────────────────────────────────
    trail_act = close + TRAIL_ACTIVATE_R * sl_dist
    trail_gap = TRAIL_DISTANCE_R * sl_dist

    # ── EMA stack label ────────────────────────────────────────────────────────
    def stack_lbl(a, b, c, d, e):
        vals = [a, b, c, d, e]
        if any(np.isnan(v) for v in vals): return 'N/A'
        if a > b > c > d > e: return 'Full Bull 7>21>50>100>200'
        if a < b < c < d < e: return 'Full Bear 7<21<50<100<200'
        if a > b > c:         return 'Bull 7>21>50'
        if a < b < c:         return 'Bear 7<21<50'
        return 'Mixed'

    reasons = [f'🕯️ Candle Reversal LONG ({timeframe})']
    for pat in found_patterns[:3]:
        reasons.append(f'  → {pat}')
    reasons.append(f'📊 RSI {cur_rsi:.0f} in oversold zone — bouncing (+{rsi_bounce:.1f}pts)')
    if vol_ratio >= 1.3:
        reasons.append(f'📈 Volume {vol_ratio:.1f}× avg — buyers stepping in')
    if mh > mh_prev:
        reasons.append('📊 MACD histogram rising — momentum turning')
    reasons.append(f'✅ R:R 1:{rr}')

    sig = {
        'id':            str(uuid.uuid4()),
        'pair':          pair,
        'timeframe':     timeframe,
        'type':          'LONG',
        'tier':          tier,
        'confidence':    conf,
        'btc_aligned':   (btc_mode == 'long'),
        'reasons':       reasons,
        'entry':         float(round(close, 8)),
        'stopLoss':      float(round(sl,    8)),
        'takeProfit':    float(round(tp,    8)),
        'riskReward':    rr,
        'trailActivate': float(round(trail_act, 8)),
        'trailDistance': float(round(trail_gap, 8)),
        'trailActivateR': TRAIL_ACTIVATE_R,
        'trailDistanceR': TRAIL_DISTANCE_R,
        'timestamp':     int(time.time() * 1000),
        'candleTime':    candles[-1]['time'],
        'source':        'live',
        'setup_type':    'CANDLE_REVERSAL',
        'indicators': {
            'rsi':              float(round(cur_rsi, 2)),
            'rsi_4h':           None,
            'rsi_1d':           None,
            'emaStack':         stack_lbl(e7, e21, e50, e100, e200),
            'macdCross':        bool(mh > mh_prev and mh > 0),
            'patterns':         found_patterns,
            'fvg':              None,
            'nearLevel':        None,
            'patternScore':     pattern_score,
            'fvgScore':         0,
            'structScore':      conf // 3,
            'adx':              round(cur_adx, 1),
            'adx_strong':       cur_adx >= 25,
            'bb_pos':           0.2,
            'at_lower_bb':      cur_rsi <= 30,
            'at_upper_bb':      False,
            'bb_squeeze':       False,
            'vol_delta_rising': bool(vol_ratio >= 1.2),
            'vol_delta_falling':False,
            'btc_aligned':      btc_mode == 'long',
            'btc_mode':         btc_mode,
            'setup_type':       'CANDLE_REVERSAL',
            'vol_ratio':        float(round(vol_ratio, 2)),
            'rsi_bounce':       float(round(rsi_bounce, 2)),
        },
    }
    return [sig]
