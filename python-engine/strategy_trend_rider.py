# strategy_trend_rider.py -- Trend Continuation LONG
# Setup A: Golden Cross EMA21>EMA50 on 1h/4h + volume spike
# Setup B: EMA21 bounce on 15m (65% WR confirmed in replay)
# Setup C: EMA21 bounce on 5m  (59.5% WR backtest Dec 2026, 22W/15L)
#          conf>=80 = 65.6% WR | conf>=85 = 90.9% WR (11 trades)
#          ML advisory only — no 5m training data yet; retrain after 50+ live signals
#          Block UTC 18-20 — backtest showed 0W/4L in that window (NY close)
import uuid, time
import numpy as np
import talib
from datetime import datetime, timezone

ALLOWED_TF_CROSS  = {'1h', '4h'}
ALLOWED_TF_BOUNCE = {'15m', '5m'}
ATR_SL_MULT   = 2.0
DEFAULT_RR    = 2.3
MIN_RR        = 1.5
MAX_SL_PCT    = 0.08
MIN_SL_PCT    = 0.003
TRAIL_ACTIVATE_R = 0.8
TRAIL_DISTANCE_R = 0.5

# 24-hour per-pair cooldown — once fired on a pair, don't fire again for 24h
# Rationale: prevents bootstrap replay flooding (all pairs firing at once on restart)
# and avoids chasing the same coin in the same daily trend
# No signal-count cap — allows more signals during genuinely good sessions for ML training
COOLDOWN_SECS_PER_PAIR = 86400   # 24 hours
CROSS_LOOKBACK   = 3
ADX_MIN_CROSS    = 20
RSI_MIN_CROSS    = 48
RSI_MAX_CROSS    = 65
VOL_SPIKE_MULT   = 1.5
EMA21_TOUCH_PCT  = 0.012
ADX_MIN_BOUNCE   = 25
RSI_MIN_BOUNCE   = 45
RSI_MAX_BOUNCE   = 65
# Backtest Dec 2026 (69 signals): slope≥0.5 + conf≥75 + block 09-12 UTC = 8W/3L 72.7%
# vs base rate 17W/52L 24.6% — slope<0.5 contributed heavily to losses
# Raising from 0.30 → 0.50 blocks weak-trend setups that drag WR down
SLOPE_MIN        = 0.50
MIN_CONF_BOUNCE  = 75   # conf<75 = 0% WR on all 18 signals in that bucket (15m)
# 5m-specific gates (backtest Dec 14-19, 20 pairs)
# conf>=80 = 65.6% WR | conf>=85 = 90.9% WR | UTC 18-20 = 0W/4L → blocked
MIN_CONF_5M      = 80   # tighter than 15m — 5m noise requires higher bar
BLOCK_HOURS_5M   = {18, 19, 20}  # UTC — NY close volatility kills 5m setups
EXCLUDED = {'RLUSDUSDT','USD1USDT','TUSDUSDT','USDPUSDT','SUSDUSDT','DAIUSDT',
            'FDUSDUSDT','BUSDUSDT','EURUSDT','GBPUSDT','PAXGUSDT','XAUTUSDT',
            'UUSDT','USDCUSDT','PYUSDUSDT'}
_last_bar = {}
COOLDOWN_BARS = 5


def _build_sig(pair, tf, close, sl, tp, rr, ct, score, setup, reasons, ind_extra):
    tier = 'GOLDEN' if score >= 85 else ('SILVER' if score >= 72 else 'NORMAL')
    sl_dist = abs(close - sl)
    return {
        'id': str(uuid.uuid4()), 'pair': pair, 'timeframe': tf,
        'type': 'LONG', 'tier': tier, 'confidence': min(score, 95),
        'entry': close, 'stopLoss': sl, 'stop_loss': sl,
        'takeProfit': tp, 'take_profit': tp,
        'riskReward': rr, 'risk_reward': rr,
        'trailActivate': round(close + TRAIL_ACTIVATE_R * sl_dist, 8),
        'trailDistance': round(TRAIL_DISTANCE_R * sl_dist, 8),
        'trailActivateR': TRAIL_ACTIVATE_R, 'trailDistanceR': TRAIL_DISTANCE_R,
        'timestamp': int(time.time() * 1000), 'candleTime': ct, 'candle_time': ct,
        'source': 'live', 'btc_aligned': True, 'reasons': reasons,
        'indicators': {
            'rsi': ind_extra.get('rsi', 50), 'adx': ind_extra.get('adx', 0),
            'adx_strong': ind_extra.get('adx', 0) >= 30,
            'emaStack': ind_extra.get('emaStack', ''), 'macdCross': ind_extra.get('macd', False),
            'fvg': None, 'patterns': [], 'patternScore': 0, 'fvgScore': 0,
            'structScore': score // 3, 'btc_aligned': True, 'btc_mode': 'long',
            'setup_type': setup, 'strategy': 'TREND_RIDER',
            **{k: v for k, v in ind_extra.items() if k not in ('rsi','adx','emaStack','macd')},
        },
    }


def compute_trend_rider_signals(candles, pair, timeframe, btc_bullish=True):
    if pair in EXCLUDED: return []
    if timeframe not in ALLOWED_TF_CROSS and timeframe not in ALLOWED_TF_BOUNCE: return []
    if len(candles) < 100: return []
    if not btc_bullish: return []   # BTC bull regime required

    ct = candles[-1].get('time', 0)
    # 24-hour per-pair cooldown (not per-timeframe) — prevents bootstrap flooding
    # and duplicate entries on the same coin in the same daily session.
    # Key: keyed by pair only, not pair+tf, so crossing from 15m to 1h also respects the 24h gap.
    pair_key = f'tr_{pair}'
    if ct - _last_bar.get(pair_key, 0) < COOLDOWN_SECS_PER_PAIR:
        return []

    highs   = np.array([c['high']   for c in candles], dtype=np.float64)
    lows    = np.array([c['low']    for c in candles], dtype=np.float64)
    closes  = np.array([c['close']  for c in candles], dtype=np.float64)
    volumes = np.array([c['volume'] for c in candles], dtype=np.float64)
    i = len(candles) - 1

    ema21   = talib.EMA(closes, 21)
    ema50   = talib.EMA(closes, 50)
    ema200  = talib.EMA(closes, 200)
    rsi_a   = talib.RSI(closes, 14)
    atr_a   = talib.ATR(highs, lows, closes, 14)
    adx_a   = talib.ADX(highs, lows, closes, 14)
    ema7    = talib.EMA(closes, 7)
    _, _, hist = talib.MACD(closes, 12, 26, 9)

    if any(np.isnan(v) for v in [ema21[i], ema50[i], rsi_a[i], atr_a[i], adx_a[i]]):
        return []

    close   = float(closes[i])
    low_i   = float(lows[i])
    rsi     = float(rsi_a[i])
    atr     = float(atr_a[i])
    adx     = float(adx_a[i])
    e21     = float(ema21[i])
    e50     = float(ema50[i])
    e7      = float(ema7[i]) if not np.isnan(ema7[i]) else close
    e200    = float(ema200[i]) if not np.isnan(ema200[i]) else 0
    mh      = float(hist[i]) if not np.isnan(hist[i]) else 0
    vol_avg = float(np.mean(volumes[max(0,i-20):i])) if i >= 20 else float(volumes[i])

    def make_levels(entry):
        sl = entry - atr * ATR_SL_MULT
        sl = max(sl, entry * (1 - MAX_SL_PCT))
        sl = min(sl, entry * (1 - MIN_SL_PCT))
        tp = entry + abs(entry - sl) * DEFAULT_RR
        rr = round(abs(tp - entry) / abs(entry - sl), 2)
        return sl, tp, rr

    # --- Setup A: Golden Cross on 1h/4h ---
    if timeframe in ALLOWED_TF_CROSS:
        cross = False
        for k in range(1, CROSS_LOOKBACK + 2):
            if i < k or np.isnan(ema21[i-k]) or np.isnan(ema50[i-k]): continue
            if e21 > e50 and float(ema21[i-k]) <= float(ema50[i-k]):
                cross = True; break
        if (cross and adx >= ADX_MIN_CROSS and
                RSI_MIN_CROSS <= rsi <= RSI_MAX_CROSS and
                volumes[i] >= vol_avg * VOL_SPIKE_MULT and
                (e200 <= 0 or close > e200 * 0.98)):
            sl, tp, rr = make_levels(close)
            if rr >= MIN_RR and sl < close < tp:
                score = 70
                if adx >= 30: score += 5
                if mh > 0:    score += 5
                if rsi >= 52: score += 5
                if volumes[i] >= vol_avg * 2: score += 5
                _last_bar[f'tr_{pair}'] = ct
                return [_build_sig(pair, timeframe, close, sl, tp, rr, ct, score,
                    'GOLDEN_CROSS',
                    [f'Golden Cross EMA21>EMA50 ({timeframe}) | ADX={adx:.0f} RSI={rsi:.0f}',
                     f'Volume {volumes[i]/vol_avg:.1f}x avg | R:R 1:{rr}'],
                    {'rsi': round(rsi,1), 'adx': round(adx,1), 'emaStack': 'EMA21>EMA50',
                     'macd': mh > 0, 'vol_ratio': round(volumes[i]/max(vol_avg,1),1)})]

    # --- Setup B: 15m EMA21 Bounce ---
    # UTC 09-12 blocked (PKT 14-17) — London close volatility
    # Live data: 41 of 57 losses on Dec 19 came from this 3h window
    # slope+conf gates don't help — price whipsaws regardless of setup quality
    if timeframe == '15m':
        _hour_utc_15m = datetime.now(tz=timezone.utc).hour
        if 9 <= _hour_utc_15m < 12:
            return []
        if not (e7 > e21 > e50): return []
        if adx < ADX_MIN_BOUNCE: return []
        if i < 5 or np.isnan(ema21[i-5]): return []
        slope = (e21 - float(ema21[i-5])) / float(ema21[i-5]) * 100
        if not (SLOPE_MIN <= slope <= 3.0): return []
        if not (RSI_MIN_BOUNCE <= rsi <= RSI_MAX_BOUNCE): return []
        if not (low_i <= e21 * (1 + EMA21_TOUCH_PCT) and close > e21): return []
        if e200 > 0 and close < e200 * 0.99: return []
        sl, tp, rr = make_levels(close)
        if rr >= MIN_RR and sl < close < tp:
            score = 65
            if adx >= 30:  score += 5
            if slope >= 0.5: score += 5
            if mh > 0:     score += 5
            if volumes[i] > vol_avg * 1.3: score += 5
            # Confidence gate: backtest shows conf<75 = 0% WR on 18 signals
            if score < MIN_CONF_BOUNCE:
                return []
            _last_bar[f'tr_{pair}'] = ct
            return [_build_sig(pair, timeframe, close, sl, tp, rr, ct, score,
                'EMA21_BOUNCE_15M',
                [f'15m EMA21 bounce | ADX={adx:.0f} Slope={slope:.2f}% RSI={rsi:.0f}',
                 f'R:R 1:{rr} | Trail from +{TRAIL_ACTIVATE_R}R'],
                {'rsi': round(rsi,1), 'adx': round(adx,1), 'emaStack': 'Full Bull 7>21>50',
                 'macd': mh > 0, 'slope': round(slope,3)})]

    # --- Setup C: 5m EMA21 Bounce ---
    # Backtest Dec 14-19, 20 pairs: 22W/15L = 59.5% WR (ungated)
    # conf>=80 = 65.6% WR | conf>=85 = 90.9% WR (11 trades)
    # UTC 18-20 blocked: 0W/4L in backtest (NY close whipsaw)
    # ML advisory only — no 5m training data yet; retrain after 50+ live signals
    if timeframe == '5m':
        _hour_utc = datetime.now(tz=timezone.utc).hour
        if _hour_utc in BLOCK_HOURS_5M:
            return []
        if not (e7 > e21 > e50): return []
        if adx < ADX_MIN_BOUNCE: return []
        if i < 5 or np.isnan(ema21[i-5]): return []
        slope = (e21 - float(ema21[i-5])) / float(ema21[i-5]) * 100
        if not (SLOPE_MIN <= slope <= 3.0): return []
        if not (RSI_MIN_BOUNCE <= rsi <= RSI_MAX_BOUNCE): return []
        if not (low_i <= e21 * (1 + EMA21_TOUCH_PCT) and close > e21): return []
        if e200 > 0 and close < e200 * 0.99: return []
        sl, tp, rr = make_levels(close)
        if rr >= MIN_RR and sl < close < tp:
            score = 65
            if adx >= 30:    score += 5
            if slope >= 0.5: score += 5
            if mh > 0:       score += 5
            if volumes[i] > vol_avg * 1.3: score += 5
            # Tighter gate for 5m — noise is higher than 15m
            if score < MIN_CONF_5M:
                return []
            _last_bar[f'tr_{pair}'] = ct
            return [_build_sig(pair, timeframe, close, sl, tp, rr, ct, score,
                'EMA21_BOUNCE_5M',
                [f'5m EMA21 bounce | ADX={adx:.0f} Slope={slope:.2f}% RSI={rsi:.0f}',
                 f'R:R 1:{rr} | Trail from +{TRAIL_ACTIVATE_R}R | ML advisory'],
                {'rsi': round(rsi,1), 'adx': round(adx,1), 'emaStack': 'Full Bull 7>21>50',
                 'macd': mh > 0, 'slope': round(slope,3)})]
    return []


def clear_cooldowns():
    _last_bar.clear()
