"""
strategy_ema_pullback.py — EMA Pullback Strategy for Bull Markets
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

WHAT THIS SOLVES:
  The RSI reversal strategy waits for RSI <= 28 which never happens in a strong
  bull run. In a bull trend RSI bounces between 45-65 and keeps going up.
  This strategy catches those bull-market dips that the RSI strategy misses.

HOW IT WORKS (3 setups):

  Setup 1 — EMA21 Pullback (most common bull dip)
    • Price is above EMA50 (uptrend confirmed)
    • Price dips to touch / bounce off EMA21
    • RSI pulled back to 40-55 (not oversold — just a pause)
    • Bullish reversal candle (hammer, engulf, harami) confirms
    • Enter at close, SL below EMA21 (tight), TP at previous high

  Setup 2 — EMA50 Pullback (deeper dip, higher quality)
    • Price is above EMA200 (macro uptrend)
    • Price dips to touch / bounce off EMA50
    • RSI between 35-50
    • Volume confirms (vol on bounce > avg)
    • Enter at close, SL below EMA50, TP = 2× SL distance (minimum)

  Setup 3 — RSI 40-55 Dip in Bull Trend (relaxed RSI)
    • BTC mode = long (macro bullish)
    • EMA stack: at least Bull 7>21>50 (confirmed uptrend)
    • RSI pulled back to 40-50 range from overbought (was >60, now 40-50)
    • MACD histogram turning positive (momentum resuming)
    • Enter at close, SL below recent swing low

ONLY fires LONG signals. Never fires in SHORT/bear mode.
"""

import uuid
import time
import numpy as np
try:
    import talib
except ImportError:
    import talib_shim as talib
from typing import List, Optional

# ── Parameters ────────────────────────────────────────────────────────────────
MIN_RR           = 2.2   # raised from 2.0 — only take better R:R setups
MAX_RR           = 4.0
MAX_SL_PCT       = 0.030  # 3% max SL
MIN_SL_PCT       = 0.015  # raised from 0.003 → 1.5% minimum SL
                           # DATA: SL<1% = 9.6% WR (47 losses!), SL 1.5-2% = 50% WR

TRAIL_ACTIVATE_R = 1.5   # trail activates earlier in bull trends
TRAIL_DISTANCE_R = 0.5

# RSI range for bull pullback (NOT oversold — just pulled back)
# TIGHTENED: upper bound 58→52 (data: RSI 52-58 entries mostly still declining)
RSI_BULL_ENTRY_LO  = 35  # minimum RSI (not too oversold = bad sign)
RSI_BULL_ENTRY_HI  = 52  # lowered from 58 — entries above 52 usually just pausing, not dipping
RSI_PREV_HIGH_MIN  = 58  # RSI must have been above this recently (raised from 55)

# EMA proximity: how close price must be to EMA (within this % = "touching")
EMA21_TOUCH_PCT  = 0.012  # tightened from 1.5% → 1.2% (must actually be near EMA, not just close)
EMA50_TOUCH_PCT  = 0.020  # tightened from 2.5% → 2.0%

# Timeframe quality gates — live data results:
# 4h=66.7% WR ✅  6h=50% ✅  1h=16.7% ⚠️  15m/30m BLOCKED
# CHANGED: 15m and 30m fully blocked (live 15m EMA LONG = 14% WR, 30m = 13.6% WR)
TF_ALLOWED       = {'1h', '4h', '6h'}   # only these TFs allowed (15m/30m blocked entirely)
TF_REQUIRE_REVERSAL = {'1h'}             # 1h must have reversal candle (was 15m/30m)
TF_BOOST_CONF       = {'4h', '6h'}      # higher TFs get +10 confidence boost

EXCLUDED = {
    'RLUSDUSDT','USD1USDT','TUSDUSDT','USDPUSDT','SUSDUSDT','DAIUSDT',
    'FDUSDUSDT','BUSDUSDT','EURUSDT','GBPUSDT','PAXGUSDT','XAUTUSDT',
    'UUSDT','AUDUSDT','BRLLUSDT','USDCUSDT','PYUSDUSDT','XUSDUSDT',
}


def compute_ema_pullback_signals(candles: list, pair: str, timeframe: str,
                                  btc_bullish: bool = True) -> list:
    """
    EMA Pullback strategy — LONGs only, fires in confirmed bull markets.

    Args:
        candles:     list of OHLCV dicts (needs ≥ 100 candles)
        pair:        symbol e.g. 'BTCUSDT'
        timeframe:   '1h', '4h', '6h'  (15m/30m BLOCKED — live data shows 13-14% WR)
        btc_bullish: True = BTC trend is up (gate — only fires if True)

    Returns:
        list of signal dicts (same format as compute_signals)
    """
    if pair in EXCLUDED:
        return []
    if not btc_bullish:
        return []   # only fire in confirmed bull mode
    if timeframe not in TF_ALLOWED:
        return []   # 15m and 30m blocked — live data: 15m=14% WR, 30m=14% WR (disaster)
    if len(candles) < 100:
        return []

    opens   = np.array([c['open']   for c in candles], dtype=np.float64)
    highs   = np.array([c['high']   for c in candles], dtype=np.float64)
    lows    = np.array([c['low']    for c in candles], dtype=np.float64)
    closes  = np.array([c['close']  for c in candles], dtype=np.float64)
    volumes = np.array([c['volume'] for c in candles], dtype=np.float64)

    # ── Indicators ─────────────────────────────────────────────────────────────
    rsi    = talib.RSI(closes, timeperiod=14)
    ema21  = talib.EMA(closes, timeperiod=21)
    ema50  = talib.EMA(closes, timeperiod=50)
    ema200 = talib.EMA(closes, timeperiod=200)
    atr    = talib.ATR(highs, lows, closes, timeperiod=14)
    _, _, macd_hist = talib.MACD(closes, fastperiod=12, slowperiod=26, signalperiod=9)

    # Candle patterns for reversal confirmation
    pat_hammer  = talib.CDLHAMMER(opens, highs, lows, closes)
    pat_engulf  = talib.CDLENGULFING(opens, highs, lows, closes)
    pat_harami  = talib.CDLHARAMI(opens, highs, lows, closes)
    pat_piercing= talib.CDLPIERCING(opens, highs, lows, closes)
    pat_morning = talib.CDLMORNINGSTAR(opens, highs, lows, closes, penetration=0)
    pat_dragon  = talib.CDLDRAGONFLYDOJI(opens, highs, lows, closes)

    i = len(candles) - 1   # latest candle

    # Basic validity checks
    req = [rsi[i], atr[i], ema21[i], ema50[i], ema200[i]]
    if any(np.isnan(v) for v in req):
        return []

    close  = closes[i]
    cur_rsi = rsi[i]
    cur_atr = atr[i]
    e21    = ema21[i]
    e50    = ema50[i]
    e200   = ema200[i]

    # Dead market guard
    if close <= 0 or cur_atr / close < 0.001:
        return []

    signals = []

    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    # GATE: Price must be above EMA50 (uptrend) and EMA200 must be rising
    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    if close < e50 * 0.97:   # price too far below EMA50 — not a dip, a breakdown
        return []
    if close < e200 * 0.95:  # too far below EMA200 — structural downtrend
        return []

    # EMA200 slope must be flat or rising (bull macro)
    e200_slope = 0.0
    if i >= 10 and not np.isnan(ema200[i-10]):
        e200_slope = (e200 - ema200[i-10]) / ema200[i-10]
    if e200_slope < -0.005:   # EMA200 declining >0.5% over 10 bars = macro bear
        return []

    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    # RSI must be in bull pullback range (35-52) AND was higher recently
    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    if not (RSI_BULL_ENTRY_LO <= cur_rsi <= RSI_BULL_ENTRY_HI):
        return []

    # RSI must have been strong recently (confirms this IS a pullback, not a crash)
    rsi_lookback = min(10, i)
    rsi_recent_max = max(
        rsi[i-j] for j in range(1, rsi_lookback+1)
        if not np.isnan(rsi[i-j])
    ) if rsi_lookback > 0 else cur_rsi

    if rsi_recent_max < RSI_PREV_HIGH_MIN:
        return []   # RSI never got strong — this isn't a bull pullback

    # RSI must be declining or flat (confirms pullback in progress)
    # Tightened: was +3 tolerance, now +1 — don't enter if RSI bouncing already
    if i >= 2 and not np.isnan(rsi[i-1]):
        if cur_rsi > rsi[i-1] + 1:   # RSI rising more than 1pt — wait for dip bottom
            return []

    # NEW: RSI must have declined from its recent high by at least 8pts
    # Prevents entering on shallow "dips" that are just normal noise
    rsi_decline = rsi_recent_max - cur_rsi
    if rsi_decline < 8:
        return []   # not a real pullback — RSI barely moved

    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    # SETUP DETECTION
    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

    setup_type   = None
    tier         = None
    score        = 0
    reasons      = []
    sl           = None

    # ── EMA21 proximity ──────────────────────────────────────────────────────
    near_ema21 = abs(close - e21) / e21 <= EMA21_TOUCH_PCT or lows[i] <= e21 * 1.005

    # ── EMA50 proximity ──────────────────────────────────────────────────────
    near_ema50 = abs(close - e50) / e50 <= EMA50_TOUCH_PCT or lows[i] <= e50 * 1.005

    # ── EMA stack ────────────────────────────────────────────────────────────
    e7 = talib.EMA(closes, timeperiod=7)[i]
    bull_stack_3 = not np.isnan(e7) and e7 > e21 > e50  # minimum: 7>21>50

    # ── Candle patterns ──────────────────────────────────────────────────────
    has_reversal = any([
        pat_hammer[i]   != 0,
        pat_engulf[i]   > 0,
        pat_harami[i]   > 0,
        pat_piercing[i] != 0,
        pat_morning[i]  != 0,
        pat_dragon[i]   != 0,
    ])

    reversal_patterns = []
    if pat_hammer[i]   != 0: reversal_patterns.append("🔨 Hammer")
    if pat_engulf[i]   > 0:  reversal_patterns.append("🟢 Bullish Engulfing")
    if pat_harami[i]   > 0:  reversal_patterns.append("Bullish Harami")
    if pat_piercing[i] != 0: reversal_patterns.append("Piercing Line")
    if pat_morning[i]  != 0: reversal_patterns.append("Morning Star")
    if pat_dragon[i]   != 0: reversal_patterns.append("Dragonfly Doji")

    # ── MACD ─────────────────────────────────────────────────────────────────
    macd_flip = False
    if i >= 1 and not np.isnan(macd_hist[i]) and not np.isnan(macd_hist[i-1]):
        macd_flip = macd_hist[i] > 0 and macd_hist[i-1] <= 0   # histogram flipped positive

    # MACD histogram at least rising (even if not flipped positive yet)
    macd_rising = False
    if i >= 2 and not np.isnan(macd_hist[i]) and not np.isnan(macd_hist[i-1]):
        macd_rising = macd_hist[i] > macd_hist[i-1]   # momentum improving

    # ── Volume ───────────────────────────────────────────────────────────────
    vol20 = float(np.mean(volumes[max(0,i-20):i])) if i >= 20 else float(np.mean(volumes[:i+1]))
    vol_spike = volumes[i] > vol20 * 1.2   # 1.2× = modest volume on bounce

    # ━━ SETUP 1: EMA21 Pullback ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    if near_ema21 and bull_stack_3:
        # 1h: reversal candle is MANDATORY — too noisy without it (live 1h WR=16.7%)
        if timeframe in TF_REQUIRE_REVERSAL and not has_reversal:
            return []

        # MACD must at least be rising — momentum confirming bounce
        # DATA: 71 EMA PB losses — nearly all had MACD still declining at entry
        if not macd_rising:
            return []

        setup_type = 'EMA21_PULLBACK'
        score = 58   # base score — lower than before, real signal strength comes from confirmations
        tier  = 'SILVER'
        reasons.append(f"📉 Bull pullback to EMA21 (RSI {cur_rsi:.0f}, decline={rsi_decline:.0f}pts)")

        # GOLDEN requires BOTH reversal candle AND MACD flip (not just reversal)
        # DATA: GOLDEN was 19.5% WR because reversal candle alone isn't reliable
        if has_reversal and macd_flip:
            score += 15
            reasons.extend(reversal_patterns[:2])
            reasons.append("📊 MACD momentum flip confirmed")
            tier = 'GOLDEN'
        elif has_reversal:
            score += 8
            reasons.extend(reversal_patterns[:2])
            tier = 'SILVER'   # reversal without MACD flip = SILVER only
        elif macd_flip:
            score += 7
            reasons.append("📊 MACD momentum resuming")
            tier = 'SILVER'

        if vol_spike:
            score += 5
            reasons.append("📈 Volume confirms bounce")
        reasons.append(f"🐂 BTC bull trend — EMA stack {('7>21>50' if bull_stack_3 else 'mixed')}")
        sl = min(e21 * 0.992, close - 1.5 * cur_atr)   # SL just below EMA21 (ATR buffer raised)

    # ━━ SETUP 2: EMA50 Pullback ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    # EMA50 pullback: deeper dip → requires STRONGER confirmation than EMA21
    elif near_ema50 and close > e200 * 0.98 and bull_stack_3:
        # EMA50 pullback: ALWAYS require reversal candle — this is a deep dip
        if not has_reversal:
            return []
        # MACD must be at least rising
        if not macd_rising:
            return []

        setup_type = 'EMA50_PULLBACK'
        score = 60
        tier  = 'SILVER'
        reasons.append(f"📉 Deep bull pullback to EMA50 (RSI {cur_rsi:.0f}, decline={rsi_decline:.0f}pts)")

        # GOLDEN: reversal + MACD flip + volume
        if has_reversal and macd_flip and vol_spike:
            score += 18
            reasons.extend(reversal_patterns[:2])
            reasons.append("📊 MACD flip + volume confirmed")
            tier = 'GOLDEN'
        elif has_reversal and macd_flip:
            score += 12
            reasons.extend(reversal_patterns[:2])
            reasons.append("📊 MACD momentum resuming")
            tier = 'SILVER'
        elif has_reversal:
            score += 8
            reasons.extend(reversal_patterns[:2])
            tier = 'SILVER'

        if vol_spike:
            score += 7
            reasons.append("📈 Volume spike confirms EMA50 support")
        if e200_slope > 0.001:
            score += 5
            reasons.append("🏦 EMA200 rising (macro bull confirmed)")
        reasons.append("🐂 BTC bull trend — EMA50 = structural support")
        sl = min(e50 * 0.986, close - 2.0 * cur_atr)   # wider ATR buffer for deep dip

    # ━━ SETUP 3: RSI Dip + MACD flip in bull trend ━━━━━━━━━━━━━━━━━━━━━━━━━
    # Highest confirmation bar — requires MACD flip + volume + reversal candle
    elif bull_stack_3 and macd_flip and cur_rsi >= 38 and cur_rsi <= 50:
        # Setup 3: require ALL THREE: reversal + volume + MACD flip — no exceptions
        if not (has_reversal and vol_spike):
            return []

        setup_type = 'RSI_DIP_BULL'
        score = 60
        tier  = 'SILVER'
        reasons.append(f"📉 RSI dip ({cur_rsi:.0f}) in bull trend + MACD flip")
        reasons.extend(reversal_patterns[:2])
        reasons.append("📈 Volume confirms momentum")

        # GOLDEN only if RSI well below 45 (real dip, not noise)
        if cur_rsi <= 45:
            score += 12
            tier = 'GOLDEN'
            reasons.append("✅ Deep RSI dip — strong bounce probability")
        else:
            score += 6

        if close > e21:
            score += 5
            reasons.append("✅ Price held above EMA21")
        reasons.append("🐂 Full bull EMA stack — pullback entry")
        # SL below recent swing low (last 6 bars — tighter than before)
        swing_low = float(np.min(lows[max(0,i-6):i+1]))
        sl = swing_low * 0.993

    if setup_type is None:
        return []

    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    # RISK MANAGEMENT
    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    sl = float(sl)
    sl_dist = close - sl
    if sl_dist <= 0:
        return []

    sl_pct = sl_dist / close

    # Enforce minimum 1.5% SL — data shows SL<1% gives 9.6% WR (47 losses), 1.5%+ gives 50% WR
    # Also enforce ATR floor: SL must be at least 1.5× ATR away to survive normal volatility
    atr_min_sl = close - 1.5 * cur_atr
    pct_min_sl = close * (1 - MIN_SL_PCT)
    sl = min(sl, min(atr_min_sl, pct_min_sl))   # use the lowest (widest) SL
    sl_dist = close - sl
    sl_pct  = sl_dist / close

    # Final bounds check
    if sl_pct < MIN_SL_PCT:
        sl = close * (1 - MIN_SL_PCT)
        sl_dist = close - sl
        sl_pct  = MIN_SL_PCT
    if sl_pct > MAX_SL_PCT:
        return []   # SL too wide — skip

    # TP: aim for recent swing high or fixed RR
    recent_high = float(np.max(highs[max(0,i-20):i+1]))
    if recent_high > close * 1.01:
        tp_sr   = recent_high * 0.998
        rr_sr   = (tp_sr - close) / sl_dist
        if rr_sr >= MIN_RR:
            tp = tp_sr
            rr = round(min(rr_sr, MAX_RR), 2)
            reasons.append(f"🎯 TP at swing high ${tp:,.4f}")
        else:
            rr = min(MAX_RR, max(MIN_RR, round((close * 0.03) / sl_dist, 2)))
            tp = close + rr * sl_dist
    else:
        rr = min(MAX_RR, max(MIN_RR, round((close * 0.025) / sl_dist, 2)))
        tp = close + rr * sl_dist

    # RR check
    if rr < MIN_RR:
        return []

    if rr >= 4.0:   score += 8;  reasons.append(f"🔥 Exceptional R:R 1:{rr}")
    elif rr >= 3.0: score += 5;  reasons.append(f"💎 Strong R:R 1:{rr}")
    elif rr >= 2.5: score += 3;  reasons.append(f"✅ Good R:R 1:{rr}")
    else:                        reasons.append(f"R:R 1:{rr}")

    # BTC alignment boost (always aligned since we only fire in bull mode)
    score += 8
    reasons.append("✅ BTC trend aligned")

    # Higher TF quality boost — 4h/6h have 57-74% WR vs 47% on 15m
    if timeframe in TF_BOOST_CONF:
        score += 10
        reasons.append(f"⏰ Higher TF ({timeframe}) — stronger signal quality")

    confidence = min(int(score), 100)

    # EMA stack label
    e100 = talib.EMA(closes, timeperiod=100)[i]
    def stack_lbl(a,b,c,d,e):
        if any(np.isnan(v) for v in [a,b,c,d,e]): return "N/A"
        if a>b>c>d>e: return "Full Bull 7>21>50>100>200"
        if a<b<c<d<e: return "Full Bear 7<21<50<100<200"
        if a>b>c: return "Bull 7>21>50"
        if a<b<c: return "Bear 7<21<50"
        return "Mixed"

    # ── Dynamic trailing stop ────────────────────────────────────────────────
    from trail_engine import compute_dynamic_trail
    _trail    = compute_dynamic_trail(candles, close, sl, is_long=True,
                                      strategy='EMA_PULLBACK')
    trail_act = _trail['trailActivate']
    trail_gap = _trail['trailDistance']

    sig = {
        'id':            str(uuid.uuid4()),
        'pair':          pair,
        'timeframe':     timeframe,
        'type':          'LONG',
        'tier':          tier,
        'confidence':    confidence,
        'btc_aligned':   True,
        'reasons':       reasons,
        'entry':         float(round(close,    8)),
        'stopLoss':      float(round(sl,       8)),
        'takeProfit':    float(round(tp,       8)),
        'riskReward':    rr,
        'trailActivate': float(round(trail_act,8)),
        'trailDistance': float(round(trail_gap,8)),
        'trailActivateR':_trail['trailActivateR'],
        'trailDistanceR':_trail['trailDistanceR'],
        'timestamp':     int(time.time() * 1000),
        'candleTime':    candles[-1]['time'],
        'source':        'live',
        'setup_type':    setup_type,
        'indicators': {
            'rsi':              float(round(cur_rsi,  2)),
            'rsi_4h':           None,
            'rsi_1d':           None,
            'emaStack':         stack_lbl(e7, e21, e50, e100, e200),
            'macdCross':        bool(macd_flip),
            'patterns':         reversal_patterns,
            'fvg':              None,
            'nearLevel':        None,
            'patternScore':     len(reversal_patterns) * 6,
            'fvgScore':         0,
            'structScore':      score // 3,
            'adx':              20.0,
            'adx_strong':       False,
            'bb_pos':           0.4,
            'at_lower_bb':      False,
            'at_upper_bb':      False,
            'bb_squeeze':       False,
            'vol_delta_rising': bool(vol_spike),
            'vol_delta_falling':False,
            'btc_aligned':      True,
            'btc_mode':         'long',
            'setup_type':       setup_type,
            'near_ema21':       bool(near_ema21),
            'near_ema50':       bool(near_ema50),
        },
    }
    signals.append(sig)
    return signals
