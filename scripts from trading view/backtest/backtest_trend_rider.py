#!/usr/bin/env python3
import argparse
import math
import sys
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from backtest_top30 import fetch_top30, fetch_spot_symbols, pair_for_coin, fetch_klines
import strategy_trend_rider as rider


def frame_to_candles(frame):
    return [
        {"time": int(ts.timestamp() * 1000), "open": r.open, "high": r.high,
         "low": r.low, "close": r.close, "volume": r.volume}
        for ts, r in frame.iterrows()
    ]


def btc_aligned_map(btc_frame, timeframe):
    if btc_frame.empty:
        return {}
    result = {}
    btc_candles = frame_to_candles(btc_frame)
    fast = btc_frame["close"].ewm(span=21, adjust=False).mean()
    slow = btc_frame["close"].ewm(span=50, adjust=False).mean()
    for ts, is_bull in ((ts, fast.loc[ts] > slow.loc[ts]) for ts in btc_frame.index):
        result[int(ts.timestamp() * 1000)] = bool(is_bull)
    return result


def btc_bullish_at(btc_map, candle_time, timeframe):
    if not btc_map:
        return True
    tf_ms = {"15m": 900_000, "1h": 3_600_000, "4h": 14_400_000}[timeframe]
    bucket = candle_time - (candle_time % tf_ms)
    keys = sorted(k for k in btc_map if k <= bucket)
    return btc_map[keys[-1]] if keys else True


def backtest_pair(frame, btc_frame, pair, timeframe, fee_rate=0.001):
    rider.clear_cooldowns()
    candles = frame_to_candles(frame)
    btc_map = btc_aligned_map(btc_frame, timeframe)
    trades = []
    active = None

    for i in range(200, len(candles)):
        candle = candles[i]
        ct = candle["time"]

        if active is not None:
            direction = 1
            original_risk = active["entry"] - active["sl_initial"]
            activation = active["entry"] + 0.8 * original_risk

            if active["high_seen"] >= activation:
                active["trailing"] = max(active["trailing"], candle["close"] - 0.5 * original_risk)

            hit_stop = candle["low"] <= active["sl"]
            hit_trail = active["trailing_active"] and candle["low"] <= active["trailing"]
            hit_target = candle["high"] >= active["tp"]

            if candle["high"] >= activation:
                active["trailing_active"] = True
                active["high_seen"] = max(active["high_seen"], candle["high"])

            if hit_stop or hit_trail:
                gross_r = -1.0
                exit_reason = "TRAIL" if hit_trail and not hit_stop else "SL"
                exit_price = active["trailing"] if exit_reason == "TRAIL" else active["sl_initial"]
            elif hit_target:
                gross_r = active["rr"]
                exit_reason = "TP"
                exit_price = active["tp"]
            else:
                continue

            cost_r = fee_rate * (active["entry"] + exit_price) / original_risk
            net_r = gross_r - cost_r
            trades.append({
                "entry_time": active["entry_time"], "exit_time": ct,
                "setup": active["setup"], "entry": active["entry"],
                "sl": active["sl_initial"], "tp": active["tp"],
                "exit": exit_price, "gross_r": gross_r, "net_r": net_r,
                "reason": exit_reason,
            })
            active = None
            continue

        bull = btc_bullish_at(btc_map, ct, timeframe)
        signals = rider.compute_trend_rider_signals(candles[:i + 1], pair, timeframe, btc_bullish=bull)
        if not signals:
            continue

        sig = signals[0]
        original_risk = sig["entry"] - sig["stop_loss"]
        if not math.isfinite(original_risk) or original_risk <= 0:
            continue
        active = {
            "entry_time": ct, "entry": sig["entry"], "sl_initial": sig["stop_loss"],
            "sl": sig["stop_loss"], "tp": sig["take_profit"], "rr": sig["riskReward"],
            "setup": sig["indicators"]["setup_type"], "trailing": sig["stop_loss"],
            "trailing_active": False, "high_seen": sig["entry"],
        }

    if not trades:
        return {"trades": 0, "wins": 0, "losses": 0, "win_rate_pct": 0,
                "net_r": 0.0, "profit_factor": 0.0, "expectancy_r": 0.0,
                "max_drawdown_r": 0.0}, pd.DataFrame()

    df = pd.DataFrame(trades)
    net = df["net_r"]
    wins = int((net > 0).sum())
    losses = int((net < 0).sum())
    profit = net.where(net > 0, 0).sum()
    loss = -net.where(net < 0, 0).sum()

    equity = 0.0
    peak = 0.0
    dd = 0.0
    for value in net:
        equity += value
        peak = max(peak, equity)
        dd = min(dd, equity - peak)

    return {"trades": len(df), "wins": wins, "losses": losses,
            "win_rate_pct": 100 * wins / len(df), "net_r": float(net.sum()),
            "profit_factor": float(profit / loss) if loss else (float("inf") if profit else 0),
            "expectancy_r": float(net.mean()), "max_drawdown_r": float(dd)}, df


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--interval", choices=["15m", "1h", "4h"], required=True)
    parser.add_argument("--days", type=int, default=180)
    parser.add_argument("--volume", type=float, default=1.5)
    args = parser.parse_args()

    end_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    start_ms = end_ms - args.days * 24 * 60 * 60 * 1000

    top30 = fetch_top30()
    universe = []
    stablecoins = {"USDT", "USDC", "USDS", "USDE", "DAI", "RLUSD", "USDG"}
    aliases = {"FIGR_HELOC": "FIGR", "XAUT": "PAXG"}
    for rank, coin in enumerate(top30, 1):
        symbol = aliases.get(str(coin["symbol"]).upper(), str(coin["symbol"]).upper())
        pair = symbol + "USDT"
        if str(coin["symbol"]).upper() in stablecoins or pair in rider.EXCLUDED:
            continue
        universe.append({"rank": rank, "name": coin["name"], "symbol": symbol, "pair": pair})

    summaries = []
    all_trades = []
    btc_frame = fetch_klines("BTCUSDT", "1h" if args.interval == "15m" else args.interval, start_ms, end_ms)

    for item in universe:
        print("Fetching", item["pair"])
        try:
            frame = fetch_klines(item["pair"], args.interval, start_ms, end_ms)
            if len(frame) < 300:
                continue
            stats, trades = backtest_pair(frame, btc_frame, item["pair"], args.interval)
            row = {k: item[k] for k in ("rank", "pair")}
            row["coin"] = item["name"]
            row["symbol"] = item["symbol"]
            row.update(stats)
            summaries.append(row)
            if not trades.empty:
                trades.insert(0, "rank", item["rank"])
                trades.insert(1, "coin", item["name"])
                trades.insert(2, "pair", item["pair"])
                all_trades.append(trades)
        except Exception as exc:
            print("  skipped:", exc)

    out = Path(__file__).resolve().parent
    result = pd.DataFrame(summaries)
    result_path = out / f"results_trend_rider_usdt_{args.interval}_{args.days}d.csv"
    trade_path = out / f"trades_trend_rider_usdt_{args.interval}_{args.days}d.csv"
    result.to_csv(result_path, index=False)
    pd.concat(all_trades, ignore_index=True).to_csv(trade_path, index=False) if all_trades else pd.DataFrame().to_csv(trade_path, index=False)

    print(result.sort_values("net_r", ascending=False).to_string(index=False))
    print("Saved:", result_path)
    print("Saved:", trade_path)


if __name__ == "__main__":
    main()
