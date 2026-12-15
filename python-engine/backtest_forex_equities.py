"""
Backtest all 10 Crypto Signal Pro strategies against Forex pairs and Stock index ETFs.
Writes full results to /media/adveeha/ad2/extention/.agents/tasks/backtest_results_raw.txt
"""

import sys
import os
import time
import traceback
from datetime import datetime, timedelta
from collections import defaultdict

import numpy as np
import pandas as pd
import yfinance as yf
import talib

RESULTS_PATH = "/media/adveeha/ad2/extention/.agents/tasks/backtest_results_raw.txt"

FOREX_PAIRS = [
    "EURUSD=X", "GBPUSD=X", "USDJPY=X", "AUDUSD=X", "USDCAD=X",
    "USDCHF=X", "NZDUSD=X", "EURJPY=X", "GBPJPY=X", "EURGBP=X",
]

EQUITY_INSTRUMENTS = [
    "SPY", "QQQ", "DIA", "IWM", "GLD", "SLV", "USO", "EEM", "VXX",
]

TIMEFRAMES = ["1h", "4h", "1d"]

# yfinance interval mapping
YF_INTERVAL = {
    "1h": "1h",
    "4h": "1h",   # fetch 1h, then resample to 4h
    "1d": "1d",
}

DEPLOY_WR = 0.60
DEPLOY_EV = 0.10
DEPLOY_N  = 30

output_lines = []

def log(msg):
    print(msg, flush=True)
    output_lines.append(msg)


# ---------------------------------------------------------------------------
# Data fetching
# ---------------------------------------------------------------------------

def fetch_data(ticker: str, tf: str) -> pd.DataFrame | None:
    """Fetch OHLCV data for a ticker at the given timeframe."""
    end = datetime.utcnow()
    if tf in ("1h", "4h"):
        start = end - timedelta(days=729)
        interval = "1h"
    else:  # 1d
        start = end - timedelta(days=730)
        interval = "1d"

    try:
        df = yf.download(
            ticker,
            start=start.strftime("%Y-%m-%d"),
            end=end.strftime("%Y-%m-%d"),
            interval=interval,
            auto_adjust=True,
            progress=False,
        )
        if df is None or df.empty:
            return None

        # Flatten MultiIndex columns if present
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = [col[0] for col in df.columns]

        df.columns = [c.capitalize() for c in df.columns]
        required = ["Open", "High", "Low", "Close", "Volume"]
        for col in required:
            if col not in df.columns:
                return None

        df = df[required].dropna()
        if len(df) < 50:
            return None

        # Resample to 4h if needed
        if tf == "4h":
            df = df.resample("4h").agg({
                "Open": "first",
                "High": "max",
                "Low": "min",
                "Close": "last",
                "Volume": "sum",
            }).dropna()

        df.index = pd.to_datetime(df.index)
        return df

    except Exception as exc:
        log(f"  [WARN] fetch_data({ticker}, {tf}): {exc}")
        return None


# ---------------------------------------------------------------------------
# Indicators
# ---------------------------------------------------------------------------

def compute_indicators(df: pd.DataFrame) -> dict:
    close  = df["Close"].values.astype(float)
    high   = df["High"].values.astype(float)
    low    = df["Low"].values.astype(float)
    volume = df["Volume"].values.astype(float)

    rsi   = talib.RSI(close, timeperiod=14)
    macd, macd_signal, macd_hist = talib.MACD(close, fastperiod=12, slowperiod=26, signalperiod=9)
    atr   = talib.ATR(high, low, close, timeperiod=14)
    adx   = talib.ADX(high, low, close, timeperiod=14)
    ema21 = talib.EMA(close, timeperiod=21)
    ema50 = talib.EMA(close, timeperiod=50)
    upper, middle, lower = talib.BBANDS(close, timeperiod=20, nbdevup=2, nbdevdn=2)

    # VWAP approximation: rolling 24-bar typical-price * volume / sum(volume)
    typical = (high + low + close) / 3.0
    vol_sum   = np.convolve(volume,   np.ones(24), mode="full")[:len(close)]
    tvol_sum  = np.convolve(typical * volume, np.ones(24), mode="full")[:len(close)]
    with np.errstate(divide="ignore", invalid="ignore"):
        vwap = np.where(vol_sum > 0, tvol_sum / vol_sum, np.nan)

    # 20-bar rolling avg volume
    vol_avg20 = pd.Series(volume).rolling(20).mean().values

    # Bandwidth
    with np.errstate(divide="ignore", invalid="ignore"):
        bw = np.where(middle > 0, (upper - lower) / middle, np.nan)

    return {
        "close": close, "high": high, "low": low, "volume": volume,
        "rsi": rsi, "macd": macd, "macd_hist": macd_hist,
        "atr": atr, "adx": adx,
        "ema21": ema21, "ema50": ema50,
        "bb_upper": upper, "bb_middle": middle, "bb_lower": lower, "bb_bw": bw,
        "vwap": vwap,
        "vol_avg20": vol_avg20,
    }


# ---------------------------------------------------------------------------
# Strategy signal generators — return list of (bar_index, direction)
# ---------------------------------------------------------------------------

def sig_support_bounce(df, ind):
    signals = []
    close, low, volume = ind["close"], ind["low"], ind["volume"]
    rsi, vol_avg = ind["rsi"], ind["vol_avg20"]
    n = len(close)
    for i in range(20, n):
        sw_low = np.min(low[i-20:i])
        if np.isnan(rsi[i]) or np.isnan(vol_avg[i]):
            continue
        if close[i] <= sw_low * 1.003 and 35 <= rsi[i] <= 55 and volume[i] > vol_avg[i]:
            signals.append((i, "LONG"))
    return signals


def sig_resistance_reject(df, ind):
    signals = []
    close, high, open_ = ind["close"], ind["high"], df["Open"].values.astype(float)
    rsi = ind["rsi"]
    n = len(close)
    for i in range(20, n):
        sw_high = np.max(high[i-20:i])
        if np.isnan(rsi[i]):
            continue
        if close[i] >= sw_high * 0.997 and 55 <= rsi[i] <= 75 and close[i] < open_[i]:
            signals.append((i, "SHORT"))
    return signals


def sig_engulfing_reversal(df, ind):
    signals = []
    close, low, high = ind["close"], ind["low"], ind["high"]
    open_ = df["Open"].values.astype(float)
    rsi = ind["rsi"]
    n = len(close)
    for i in range(21, n):
        if np.isnan(rsi[i]):
            continue
        prev_body_lo = min(open_[i-1], close[i-1])
        prev_body_hi = max(open_[i-1], close[i-1])
        cur_body_lo  = min(open_[i], close[i])
        cur_body_hi  = max(open_[i], close[i])
        engulfs = cur_body_lo < prev_body_lo and cur_body_hi > prev_body_hi
        if not engulfs:
            continue
        sw_low  = np.min(low[i-20:i])
        sw_high = np.max(high[i-20:i])
        if rsi[i] < 35 and close[i] <= sw_low * 1.005:
            signals.append((i, "LONG"))
        elif rsi[i] > 65 and close[i] >= sw_high * 0.995:
            signals.append((i, "SHORT"))
    return signals


def sig_macd_crossover(df, ind):
    signals = []
    close = ind["close"]
    macd_hist, adx, ema50 = ind["macd_hist"], ind["adx"], ind["ema50"]
    n = len(close)
    for i in range(1, n):
        if np.isnan(macd_hist[i]) or np.isnan(macd_hist[i-1]) or np.isnan(adx[i]) or np.isnan(ema50[i]):
            continue
        if adx[i] <= 25:
            continue
        flips = (macd_hist[i-1] < 0 < macd_hist[i]) or (macd_hist[i-1] > 0 > macd_hist[i])
        if not flips:
            continue
        if macd_hist[i] > 0 and close[i] > ema50[i]:
            signals.append((i, "LONG"))
        elif macd_hist[i] < 0 and close[i] < ema50[i]:
            signals.append((i, "SHORT"))
    return signals


def sig_vwap_deviation(df, ind):
    signals = []
    close, rsi, vwap = ind["close"], ind["rsi"], ind["vwap"]
    n = len(close)
    for i in range(24, n):
        if np.isnan(rsi[i]) or np.isnan(vwap[i]) or vwap[i] == 0:
            continue
        dev = (close[i] - vwap[i]) / vwap[i]
        if dev < -0.025 and rsi[i] < 35:
            signals.append((i, "LONG"))
        elif dev > 0.025 and rsi[i] > 65:
            signals.append((i, "SHORT"))
    return signals


def sig_rsi_extreme(df, ind):
    signals = []
    close, low, high = ind["close"], ind["low"], ind["high"]
    rsi = ind["rsi"]
    n = len(close)
    for i in range(21, n):
        if np.isnan(rsi[i]) or np.isnan(rsi[i-1]):
            continue
        sw_low  = np.min(low[i-20:i])
        sw_high = np.max(high[i-20:i])
        if rsi[i] < 30 and rsi[i] > rsi[i-1] and close[i] <= sw_low * 1.005:
            signals.append((i, "LONG"))
        elif rsi[i] > 70 and rsi[i] < rsi[i-1] and close[i] >= sw_high * 0.995:
            signals.append((i, "SHORT"))
    return signals


def sig_bb_range(df, ind):
    signals = []
    close = ind["close"]
    bb_bw, bb_upper, bb_lower, adx = ind["bb_bw"], ind["bb_upper"], ind["bb_lower"], ind["adx"]
    n = len(close)
    for i in range(100, n):
        bw_window = bb_bw[i-100:i]
        valid_bw = bw_window[~np.isnan(bw_window)]
        if len(valid_bw) < 20:
            continue
        pct20 = np.percentile(valid_bw, 20)
        if np.isnan(bb_bw[i]) or np.isnan(adx[i]):
            continue
        if bb_bw[i] < pct20 and adx[i] < 20:
            if np.isnan(bb_lower[i]):
                continue
            if close[i] <= bb_lower[i] * 1.003:
                signals.append((i, "LONG"))
            elif close[i] >= bb_upper[i] * 0.997:
                signals.append((i, "SHORT"))
    return signals


def sig_higher_high_breakout(df, ind):
    signals = []
    close, low, high = ind["close"], ind["low"], ind["high"]
    volume, vol_avg = ind["volume"], ind["vol_avg20"]
    n = len(close)
    for i in range(20, n):
        if np.isnan(vol_avg[i]):
            continue
        sw_high = np.max(high[i-20:i])
        candle_range = high[i] - low[i]
        if candle_range == 0:
            continue
        in_top75 = close[i] >= low[i] + 0.75 * candle_range
        if close[i] > sw_high and volume[i] >= 2 * vol_avg[i] and in_top75:
            signals.append((i, "LONG"))
    return signals


def sig_lower_low_breakdown(df, ind):
    signals = []
    close, low, high = ind["close"], ind["low"], ind["high"]
    volume, vol_avg = ind["volume"], ind["vol_avg20"]
    n = len(close)
    for i in range(20, n):
        if np.isnan(vol_avg[i]):
            continue
        sw_low = np.min(low[i-20:i])
        candle_range = high[i] - low[i]
        if candle_range == 0:
            continue
        in_bot25 = close[i] <= low[i] + 0.25 * candle_range
        if close[i] < sw_low and volume[i] >= 2 * vol_avg[i] and in_bot25:
            signals.append((i, "SHORT"))
    return signals


def sig_ema_trend_follow(df, ind):
    signals = []
    close = ind["close"]
    adx, ema21, ema50, macd_hist = ind["adx"], ind["ema21"], ind["ema50"], ind["macd_hist"]
    n = len(close)
    for i in range(50, n):
        if np.isnan(adx[i]) or np.isnan(ema21[i]) or np.isnan(ema50[i]) or np.isnan(macd_hist[i]):
            continue
        if adx[i] <= 25:
            continue
        pct_from_ema21 = abs(close[i] - ema21[i]) / ema21[i] if ema21[i] > 0 else 1
        if pct_from_ema21 > 0.005:
            continue
        if ema21[i] > ema50[i] and macd_hist[i] > 0:
            signals.append((i, "LONG"))
        elif ema21[i] < ema50[i] and macd_hist[i] < 0:
            signals.append((i, "SHORT"))
    return signals


STRATEGIES = {
    "SUPPORT_BOUNCE":       sig_support_bounce,
    "RESISTANCE_REJECT":    sig_resistance_reject,
    "ENGULFING_REVERSAL":   sig_engulfing_reversal,
    "MACD_CROSSOVER":       sig_macd_crossover,
    "VWAP_DEVIATION":       sig_vwap_deviation,
    "RSI_EXTREME":          sig_rsi_extreme,
    "BB_RANGE":             sig_bb_range,
    "HIGHER_HIGH_BREAKOUT": sig_higher_high_breakout,
    "LOWER_LOW_BREAKDOWN":  sig_lower_low_breakdown,
    "EMA_TREND_FOLLOW":     sig_ema_trend_follow,
}


# ---------------------------------------------------------------------------
# Walk-forward simulation
# ---------------------------------------------------------------------------

def simulate(signals, ind, rr_tp=2.0):
    """Walk forward 12 bars per signal. Returns list of R values."""
    close, high, low, atr = ind["close"], ind["high"], ind["low"], ind["atr"]
    n = len(close)
    results = []
    for (i, direction) in signals:
        if np.isnan(atr[i]) or atr[i] == 0:
            continue
        entry = close[i]
        sl_dist = 1.5 * atr[i]
        tp_dist = rr_tp * sl_dist
        if direction == "LONG":
            sl = entry - sl_dist
            tp = entry + tp_dist
        else:
            sl = entry + sl_dist
            tp = entry - tp_dist

        outcome = "TIMEOUT"
        for j in range(i + 1, min(i + 13, n)):
            if direction == "LONG":
                if low[j] <= sl:
                    outcome = "LOSS"
                    break
                if high[j] >= tp:
                    outcome = "WIN"
                    break
            else:
                if high[j] >= sl:
                    outcome = "LOSS"
                    break
                if low[j] <= tp:
                    outcome = "WIN"
                    break

        if outcome == "WIN":
            results.append(rr_tp)
        elif outcome == "LOSS":
            results.append(-1.0)
        else:
            results.append(0.0)
    return results


# ---------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------

def calc_metrics(r_list):
    n = len(r_list)
    if n == 0:
        return {"n": 0, "wr": 0, "timeout_pct": 0, "avg_win": 0, "avg_loss": 0, "ev": 0}
    wins    = [r for r in r_list if r > 0]
    losses  = [r for r in r_list if r < 0]
    timeouts = [r for r in r_list if r == 0]
    wr  = len(wins) / n
    tp  = len(timeouts) / n
    avg_win  = float(np.mean(wins))  if wins  else 0.0
    avg_loss = float(np.mean(losses)) if losses else 0.0
    lr  = len(losses) / n
    ev  = wr * avg_win + lr * avg_loss
    return {"n": n, "wr": wr, "timeout_pct": tp, "avg_win": avg_win, "avg_loss": avg_loss, "ev": ev}


# ---------------------------------------------------------------------------
# Main loop
# ---------------------------------------------------------------------------

def run():
    log("=" * 70)
    log("FOREX & EQUITIES STRATEGY BACKTEST — Crypto Signal Pro Engine")
    log(f"Started: {datetime.utcnow().strftime('%Y-%m-%d %H:%M UTC')}")
    log("=" * 70)

    # results[strategy][timeframe][asset_class] = list of R values (1:2 RR)
    agg = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
    # 1:1.5 RR parallel aggregation
    agg15 = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
    # per-instrument: results[strategy][timeframe][ticker] = list of R values
    per_inst = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
    per_inst15 = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))

    all_tickers = [("Forex", t) for t in FOREX_PAIRS] + [("Equities", t) for t in EQUITY_INSTRUMENTS]

    for asset_class, ticker in all_tickers:
        for tf in TIMEFRAMES:
            log(f"\n--- {ticker} [{tf}] ({asset_class}) ---")
            df = fetch_data(ticker, tf)
            time.sleep(0.5)
            if df is None:
                log(f"  [SKIP] No usable data")
                continue
            log(f"  Rows: {len(df)}")

            try:
                ind = compute_indicators(df)
            except Exception as exc:
                log(f"  [SKIP] Indicator error: {exc}")
                continue

            for strat_name, strat_fn in STRATEGIES.items():
                try:
                    sigs = strat_fn(df, ind)
                    if not sigs:
                        continue
                    r_vals = simulate(sigs, ind, rr_tp=2.0)
                    r_vals15 = simulate(sigs, ind, rr_tp=1.5)
                    if not r_vals:
                        continue
                    agg[strat_name][tf][asset_class].extend(r_vals)
                    agg15[strat_name][tf][asset_class].extend(r_vals15)
                    per_inst[strat_name][tf][ticker].extend(r_vals)
                    per_inst15[strat_name][tf][ticker].extend(r_vals15)
                except Exception as exc:
                    log(f"  [WARN] {strat_name}: {exc}")
                    traceback.print_exc(file=sys.stdout)

    # -------------------------------------------------------------------
    # Print summary
    # -------------------------------------------------------------------
    log("\n\n" + "=" * 70)
    log("RESULTS SUMMARY")
    log("=" * 70)

    deploy_candidates = []

    for strat_name in sorted(STRATEGIES.keys()):
        log(f"\n{'=' * 60}")
        log(f"STRATEGY: {strat_name}")
        log(f"{'=' * 60}")
        for tf in TIMEFRAMES:
            for ac in ["Forex", "Equities"]:
                r_vals = agg[strat_name][tf][ac]
                m = calc_metrics(r_vals)
                r_vals15 = agg15[strat_name][tf][ac]
                m15 = calc_metrics(r_vals15)
                if m["n"] == 0:
                    log(f"  {tf:4s} | {ac:9s} | No signals")
                    continue

                deploy = (
                    m["wr"] >= DEPLOY_WR and
                    m["ev"] >= DEPLOY_EV and
                    m["n"] >= DEPLOY_N
                )
                deploy15 = (
                    m15["wr"] >= DEPLOY_WR and
                    m15["ev"] >= DEPLOY_EV and
                    m15["n"] >= DEPLOY_N
                )
                deploy_str = " *** DEPLOY ***" if (deploy or deploy15) else ""

                log(
                    f"  {tf:4s} | {ac:9s} | "
                    f"n={m['n']:4d} | WR={m['wr']*100:5.1f}% | "
                    f"AvgWin={m['avg_win']:+.2f}R | AvgLoss={m['avg_loss']:+.2f}R | "
                    f"EV(1:2)={m['ev']:+.3f}R | EV(1:1.5)={m15['ev']:+.3f}R | "
                    f"Timeout={m['timeout_pct']*100:4.1f}%"
                    f"{deploy_str}"
                )

                if deploy or deploy15:
                    deploy_candidates.append({
                        "strategy": strat_name,
                        "timeframe": tf,
                        "asset_class": ac,
                        "n": m["n"],
                        "wr": m["wr"],
                        "ev": m["ev"],
                        "ev15": m15["ev"],
                        "timeout_pct": m["timeout_pct"],
                        "rr": "1:2" if deploy else "1:1.5",
                    })

                # Top 3 instruments by WR (n >= 10)
                inst_metrics = []
                for ticker, rv in per_inst[strat_name][tf].items():
                    ac_check = "Forex" if ticker in FOREX_PAIRS else "Equities"
                    if ac_check != ac:
                        continue
                    im = calc_metrics(rv)
                    im15 = calc_metrics(per_inst15[strat_name][tf].get(ticker, []))
                    if im["n"] >= 10:
                        inst_metrics.append((ticker, im, im15))
                inst_metrics.sort(key=lambda x: x[1]["wr"], reverse=True)
                for ticker, im, im15 in inst_metrics[:3]:
                    log(
                        f"      -> {ticker:12s} n={im['n']:3d} WR={im['wr']*100:5.1f}% "
                        f"EV(1:2)={im['ev']:+.3f}R EV(1:1.5)={im15['ev']:+.3f}R"
                    )

    # -------------------------------------------------------------------
    # Deploy candidates
    # -------------------------------------------------------------------
    log("\n\n" + "=" * 70)
    log("DEPLOY-THRESHOLD CANDIDATES (WR>=60%, EV>+0.10R, n>=30)")
    log("=" * 70)
    if deploy_candidates:
        for dc in sorted(deploy_candidates, key=lambda x: x["ev"], reverse=True):
            log(
                f"  DEPLOY: {dc['strategy']:25s} | {dc['timeframe']:4s} | {dc['asset_class']:9s} | "
                f"n={dc['n']:4d} | WR={dc['wr']*100:5.1f}% | EV(1:2)={dc['ev']:+.3f}R | "
                f"EV(1:1.5)={dc['ev15']:+.3f}R | best_rr={dc['rr']}"
            )
    else:
        log("  No strategy passes all three thresholds.")

    # Top 3 by EV across all strat/tf/ac combos
    log("\n\n" + "=" * 70)
    log("TOP 3 COMBINATIONS BY EV")
    log("=" * 70)
    all_combos = []
    for strat_name in STRATEGIES:
        for tf in TIMEFRAMES:
            for ac in ["Forex", "Equities"]:
                r_vals = agg[strat_name][tf][ac]
                m = calc_metrics(r_vals)
                m15 = calc_metrics(agg15[strat_name][tf][ac])
                if m["n"] >= 10:
                    all_combos.append((strat_name, tf, ac, m, m15))
    all_combos.sort(key=lambda x: x[3]["ev"], reverse=True)
    for strat_name, tf, ac, m, m15 in all_combos[:3]:
        deploy = (m["wr"] >= DEPLOY_WR and m["ev"] >= DEPLOY_EV and m["n"] >= DEPLOY_N)
        deploy15 = (m15["wr"] >= DEPLOY_WR and m15["ev"] >= DEPLOY_EV and m15["n"] >= DEPLOY_N)
        log(
            f"  {strat_name:25s} | {tf:4s} | {ac:9s} | "
            f"n={m['n']:4d} | WR={m['wr']*100:5.1f}% | "
            f"EV(1:2)={m['ev']:+.3f}R | EV(1:1.5)={m15['ev']:+.3f}R"
            + (" *** DEPLOY ***" if (deploy or deploy15) else "")
        )

    log("\n" + "=" * 70)
    log(f"Finished: {datetime.utcnow().strftime('%Y-%m-%d %H:%M UTC')}")
    log("=" * 70)

    # Write results file
    os.makedirs(os.path.dirname(RESULTS_PATH), exist_ok=True)
    with open(RESULTS_PATH, "w") as fh:
        fh.write("\n".join(output_lines) + "\n")

    log(f"\nResults written to: {RESULTS_PATH}")
    return deploy_candidates, all_combos


if __name__ == "__main__":
    run()
