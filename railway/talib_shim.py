"""
talib_shim.py — Drop-in shim for talib using pandas-ta + numpy
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

On Railway where TA-Lib C compilation fails, this shim provides
identical function signatures using pandas-ta (pure Python).
Import order in main_railway.py: import talib_shim as talib
"""
import numpy as np
import pandas as pd

def _s(arr):
    """Convert array to pandas Series."""
    return pd.Series(arr.astype(np.float64))

def RSI(close, timeperiod=14):
    s = _s(close)
    delta = s.diff()
    gain  = delta.clip(lower=0)
    loss  = -delta.clip(upper=0)
    avg_g = gain.ewm(com=timeperiod-1, min_periods=timeperiod).mean()
    avg_l = loss.ewm(com=timeperiod-1, min_periods=timeperiod).mean()
    rs    = avg_g / avg_l.replace(0, np.nan)
    rsi   = 100 - (100 / (1 + rs))
    out   = rsi.to_numpy(dtype=np.float64)
    out[:timeperiod] = np.nan
    return out

def EMA(close, timeperiod=20):
    s   = _s(close)
    out = s.ewm(span=timeperiod, adjust=False, min_periods=timeperiod).mean()
    return out.to_numpy(dtype=np.float64)

def SMA(close, timeperiod=20):
    s   = _s(close)
    out = s.rolling(window=timeperiod).mean()
    return out.to_numpy(dtype=np.float64)

def ATR(high, low, close, timeperiod=14):
    h = _s(high); l = _s(low); c = _s(close)
    hl  = h - l
    hpc = (h - c.shift(1)).abs()
    lpc = (l - c.shift(1)).abs()
    tr  = pd.concat([hl, hpc, lpc], axis=1).max(axis=1)
    atr = tr.ewm(com=timeperiod-1, min_periods=timeperiod).mean()
    return atr.to_numpy(dtype=np.float64)

def BBANDS(close, timeperiod=20, nbdevup=2, nbdevdn=2, matype=0):
    s    = _s(close)
    mid  = s.rolling(timeperiod).mean()
    std  = s.rolling(timeperiod).std(ddof=0)
    up   = (mid + nbdevup * std).to_numpy(dtype=np.float64)
    mid  = mid.to_numpy(dtype=np.float64)
    dn   = (mid - nbdevdn * std)
    return up, mid, dn

def MACD(close, fastperiod=12, slowperiod=26, signalperiod=9):
    s     = _s(close)
    fast  = s.ewm(span=fastperiod,  adjust=False, min_periods=fastperiod).mean()
    slow  = s.ewm(span=slowperiod,  adjust=False, min_periods=slowperiod).mean()
    macd  = fast - slow
    sig   = macd.ewm(span=signalperiod, adjust=False, min_periods=signalperiod).mean()
    hist  = macd - sig
    return (macd.to_numpy(dtype=np.float64),
            sig.to_numpy(dtype=np.float64),
            hist.to_numpy(dtype=np.float64))

def STOCH(high, low, close, fastk_period=5, slowk_period=3, slowd_period=3, **kw):
    h = _s(high); l = _s(low); c = _s(close)
    low_min  = l.rolling(fastk_period).min()
    high_max = h.rolling(fastk_period).max()
    fastk = 100 * (c - low_min) / (high_max - low_min).replace(0, np.nan)
    slowk = fastk.rolling(slowk_period).mean()
    slowd = slowk.rolling(slowd_period).mean()
    return slowk.to_numpy(dtype=np.float64), slowd.to_numpy(dtype=np.float64)

def ADX(high, low, close, timeperiod=14):
    h = _s(high); l = _s(low); c = _s(close)
    atr_v = ATR(high, low, close, timeperiod)
    atr_s = pd.Series(atr_v)
    up   = h.diff()
    down = -l.diff()
    pdm  = up.where((up > down) & (up > 0), 0.0)
    ndm  = down.where((down > up) & (down > 0), 0.0)
    pdi  = 100 * pdm.ewm(com=timeperiod-1, min_periods=timeperiod).mean() / atr_s.replace(0, np.nan)
    ndi  = 100 * ndm.ewm(com=timeperiod-1, min_periods=timeperiod).mean() / atr_s.replace(0, np.nan)
    dx   = 100 * (pdi - ndi).abs() / (pdi + ndi).replace(0, np.nan)
    adx  = dx.ewm(com=timeperiod-1, min_periods=timeperiod).mean()
    return adx.to_numpy(dtype=np.float64)

# ── Candle patterns — simplified but functional ───────────────────────────────
def _body(o, c): return c - o
def _range(h, l): return h - l

def CDLENGULFING(open_, high, low, close):
    """Bearish engulfing: < 0, Bullish engulfing: > 0"""
    out = np.zeros(len(close), dtype=np.int32)
    for i in range(1, len(close)):
        prev_bull = close[i-1] > open_[i-1]
        curr_bull = close[i]   > open_[i]
        if not curr_bull and prev_bull:
            if open_[i] >= close[i-1] and close[i] <= open_[i-1]:
                out[i] = -100  # bearish engulfing
        elif curr_bull and not prev_bull:
            if open_[i] <= close[i-1] and close[i] >= open_[i-1]:
                out[i] = 100   # bullish engulfing
    return out

def CDLHAMMER(open_, high, low, close):
    out = np.zeros(len(close), dtype=np.int32)
    for i in range(1, len(close)):
        body  = abs(close[i] - open_[i])
        rng   = high[i] - low[i]
        lower = min(open_[i], close[i]) - low[i]
        upper = high[i] - max(open_[i], close[i])
        if rng > 0 and lower > 2*body and upper < 0.1*rng:
            out[i] = 100
    return out

def CDLSHOOTINGSTAR(open_, high, low, close):
    out = np.zeros(len(close), dtype=np.int32)
    for i in range(1, len(close)):
        body  = abs(close[i] - open_[i])
        rng   = high[i] - low[i]
        upper = high[i] - max(open_[i], close[i])
        lower = min(open_[i], close[i]) - low[i]
        if rng > 0 and upper > 2*body and lower < 0.1*rng:
            out[i] = -100
    return out

def CDLHARAMI(open_, high, low, close):
    out = np.zeros(len(close), dtype=np.int32)
    for i in range(1, len(close)):
        p_lo = min(open_[i-1], close[i-1])
        p_hi = max(open_[i-1], close[i-1])
        c_lo = min(open_[i],   close[i])
        c_hi = max(open_[i],   close[i])
        prev_bull = close[i-1] > open_[i-1]
        curr_bull = close[i]   > open_[i]
        if c_lo >= p_lo and c_hi <= p_hi:
            out[i] = 100 if (not prev_bull and curr_bull) else -100
    return out

def CDLDOJI(open_, high, low, close):
    out = np.zeros(len(close), dtype=np.int32)
    for i in range(len(close)):
        rng  = high[i] - low[i]
        body = abs(close[i] - open_[i])
        if rng > 0 and body / rng < 0.05:
            out[i] = 100
    return out

def CDLGRAVESTONEDOJI(open_, high, low, close):
    return CDLSHOOTINGSTAR(open_, high, low, close)

def CDLHANGINGMAN(open_, high, low, close):
    return CDLHAMMER(open_, high, low, close)

def CDLEVENINGSTAR(open_, high, low, close, penetration=0):
    out = np.zeros(len(close), dtype=np.int32)
    for i in range(2, len(close)):
        p2_bull = close[i-2] > open_[i-2]
        p2_body = abs(close[i-2] - open_[i-2])
        p1_body = abs(close[i-1] - open_[i-1])
        p0_bear = close[i] < open_[i]
        p0_body = abs(close[i] - open_[i])
        if p2_bull and p2_body > 0 and p1_body < p2_body*0.3 and p0_bear:
            if close[i] < open_[i-2] + p2_body * penetration:
                out[i] = -100
    return out

def CDL3BLACKCROWS(open_, high, low, close):
    out = np.zeros(len(close), dtype=np.int32)
    for i in range(2, len(close)):
        if all(close[i-j] < open_[i-j] for j in range(3)):
            if close[i] < close[i-1] < close[i-2]:
                out[i] = -100
    return out

def CDLINVERTEDHAMMER(open_, high, low, close):
    return -CDLHAMMER(open_, high, low, close)  # mirror

def CDLMORNINGSTAR(open_, high, low, close, penetration=0):
    out = np.zeros(len(close), dtype=np.int32)
    for i in range(2, len(close)):
        p2_bear = close[i-2] < open_[i-2]
        p2_body = abs(close[i-2] - open_[i-2])
        p1_body = abs(close[i-1] - open_[i-1])
        p0_bull = close[i] > open_[i]
        if p2_bear and p2_body > 0 and p1_body < p2_body*0.3 and p0_bull:
            out[i] = 100
    return out
