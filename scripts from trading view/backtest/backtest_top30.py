#!/usr/bin/env python3
import argparse
import json
import math
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

COINGEcko_URL = "https://api.coingecko.com/api/v3/coins/markets"
BINANCE_BASE = "https://data-api.binance.vision"


def http_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as response:
        return json.load(response)


def fetch_top30():
    params = urllib.parse.urlencode({
        "vs_currency": "usd",
        "order": "market_cap_desc",
        "per_page": 30,
        "page": 1,
        "sparkline": "false",
        "price_change_percentage": "24h",
    })
    return http_json(COINGEcko_URL + "?" + params)


def fetch_spot_symbols():
    data = http_json(BINANCE_BASE + "/api/v3/exchangeInfo")
    return {
        item["symbol"]
        for item in data["symbols"]
        if item["status"] == "TRADING" and item["isSpotTradingAllowed"]
    }


def pair_for_coin(symbol, available, quote="USDT"):
    aliases = {
        "FIGR_HELOC": "FIGR",
        "BTC": "BTC",
        "XAUT": "PAXG",
    }
    base = aliases.get(symbol.upper(), symbol.upper())

    # Stablecoins cannot be treated as directionally tradeable crypto pairs.
    stablecoins = {"USDT", "USDC", "USDS", "USDE", "DAI", "RLUSD", "USDG"}
    if base in stablecoins:
        return None

    candidate = base + quote
    return candidate if candidate in available else None


def fetch_klines(symbol, interval, start_ms, end_ms):
    frames = []
    cursor = start_ms
    while cursor < end_ms:
        params = urllib.parse.urlencode({
            "symbol": symbol,
            "interval": interval,
            "startTime": cursor,
            "endTime": end_ms,
            "limit": 1000,
        })
        data = http_json(BINANCE_BASE + "/api/v3/klines?" + params)
        if not data:
            break
        frames.extend(data)
        next_cursor = int(data[-1][0]) + 1
        if next_cursor <= cursor:
            break
        cursor = next_cursor
        time.sleep(0.05)

    if not frames:
        return pd.DataFrame()

    frame = pd.DataFrame(frames, columns=[
        "open_time", "open", "high", "low", "close", "volume",
        "close_time", "quote_volume", "trades", "taker_buy_volume",
        "taker_buy_quote_volume", "ignore",
    ])
    frame["open_time"] = pd.to_datetime(frame["open_time"], unit="ms", utc=True)
    for col in ("open", "high", "low", "close", "volume"):
        frame[col] = frame[col].astype(float)
    frame = frame.set_index("open_time")
    return frame[["open", "high", "low", "close", "volume"]].drop_duplicates()


def rsi(series, length=14):
    delta = series.diff()
    gain = delta.where(delta > 0, 0.0)
    loss = -delta.where(delta < 0, 0.0)
    avg_gain = gain.ewm(alpha=1 / length, adjust=False, min_periods=length).mean()
    avg_loss = loss.ewm(alpha=1 / length, adjust=False, min_periods=length).mean()
    return 100 - (100 / (1 + avg_gain / avg_loss.replace(0, float("nan"))))


def adx(high, low, close, length=14):
    up_move = high.diff()
    down_move = -low.diff()
    plus_dm = up_move.where((up_move > down_move) & (up_move > 0), 0.0)
    minus_dm = down_move.where((down_move > up_move) & (down_move > 0), 0.0)
    tr = pd.concat([
        high - low,
        (high - close.shift()).abs(),
        (low - close.shift()).abs(),
    ], axis=1).max(axis=1)
    atr = tr.ewm(alpha=1 / length, adjust=False, min_periods=length).mean()
    plus_di = 100 * plus_dm.ewm(alpha=1 / length, adjust=False, min_periods=length).mean() / atr
    minus_di = 100 * minus_dm.ewm(alpha=1 / length, adjust=False, min_periods=length).mean() / atr
    dx = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, float("nan"))
    return dx.ewm(alpha=1 / length, adjust=False, min_periods=length).mean()


def add_indicators(data):
    data = data.copy()
    data["ema7"] = data["close"].ewm(span=7, adjust=False).mean()
    data["ema20"] = data["close"].ewm(span=20, adjust=False).mean()
    data["ema21"] = data["close"].ewm(span=21, adjust=False).mean()
    data["ema50"] = data["close"].ewm(span=50, adjust=False).mean()
    data["ema200"] = data["close"].ewm(span=200, adjust=False).mean()
    data["rsi"] = rsi(data["close"])
    data["atr"] = (pd.concat([
        data["high"] - data["low"],
        (data["high"] - data["close"].shift()).abs(),
        (data["low"] - data["close"].shift()).abs(),
    ], axis=1).max(axis=1).ewm(span=14, adjust=False).mean())
    data["adx"] = adx(data["high"], data["low"], data["close"])

    ema_fast = data["close"].ewm(span=12, adjust=False).mean()
    ema_slow = data["close"].ewm(span=26, adjust=False).mean()
    macd = ema_fast - ema_slow
    signal = macd.ewm(span=9, adjust=False).mean()
    data["macd_hist"] = macd - signal
    data["ema20_slope"] = 100 * (data["ema20"] - data["ema20"].shift(5)) / data["ema20"].shift(5)
    data["avg_volume"] = data["volume"].rolling(20).mean()
    return data


def backtest(data, volume_multiplier=1.0, fee_rate=0.001, sl_mult=1.5, rr=2.0, variant="ema_pullback"):
    trades = []
    equity = 0.0
    equity_curve = []
    active = None
    last_entry = -100

    data["ema_fast"] = data["close"].ewm(span=21, adjust=False).mean()
    data["ema_slow"] = data["close"].ewm(span=55, adjust=False).mean()

    for i in range(200, len(data)):
        row = data.iloc[i]

        if active is not None:
            direction = active["direction"]
            hit_stop = row["low"] <= active["sl"] if direction == 1 else row["high"] >= active["sl"]
            hit_target = row["high"] >= active["tp"] if direction == 1 else row["low"] <= active["tp"]
            if hit_stop:
                gross_r = -1.0
                exit_reason = "SL"
            elif hit_target:
                gross_r = rr
                exit_reason = "TP"
            else:
                equity_curve.append((data.index[i], equity))
                continue

            exit_price = active["sl"] if exit_reason == "SL" else active["tp"]
            cost_r = fee_rate * (active["entry"] + exit_price) / active["risk"]
            net_r = gross_r - cost_r
            equity += net_r
            trades.append({
                "entry_time": active["entry_time"],
                "exit_time": data.index[i],
                "direction": "LONG" if direction == 1 else "SHORT",
                "entry": active["entry"],
                "exit": exit_price,
                "sl": active["sl"],
                "tp": active["tp"],
                "gross_r": gross_r,
                "net_r": net_r,
                "reason": exit_reason,
            })
            active = None

        if i - last_entry < 3:
            equity_curve.append((data.index[i], equity))
            continue

        touch21 = row["low"] <= row["ema21"] * 1.012
        touch50 = row["low"] <= row["ema50"] * 1.020
        volume_ok = row["volume"] >= row["avg_volume"] * volume_multiplier

        long_signal = False
        short_signal = False
        if variant == "ema_crossover_volume":
            bull_cross = row["ema_fast"] > row["ema_slow"] and data.iloc[i - 1]["ema_fast"] <= data.iloc[i - 1]["ema_slow"]
            bear_cross = row["ema_fast"] < row["ema_slow"] and data.iloc[i - 1]["ema_fast"] >= data.iloc[i - 1]["ema_slow"]
            long_signal = bull_cross and volume_ok
            short_signal = bear_cross and volume_ok
        else:
            long_signal = (
                row["ema7"] > row["ema21"] > row["ema50"] and
                row["adx"] >= 18 and
                38 <= row["rsi"] <= 58 and
                row["ema20_slope"] >= 0.3 and
                (touch21 or touch50) and
                row["macd_hist"] > 0 and
                row["close"] > row["open"] and
                volume_ok
            )

        direction = 1 if long_signal else -1 if short_signal else 0
        if direction != 0:
            entry = float(row["close"])
            risk = float(row["atr"] * sl_mult)
            if not math.isfinite(risk) or risk <= 0:
                equity_curve.append((data.index[i], equity))
                continue
            active = {
                "entry_time": data.index[i],
                "direction": direction,
                "entry": entry,
                "risk": risk,
                "sl": entry - risk if direction == 1 else entry + risk,
                "tp": entry + risk * rr if direction == 1 else entry - risk * rr,
            }
            last_entry = i

        equity_curve.append((data.index[i], equity))

    if trades:
        trade_frame = pd.DataFrame(trades)
        net = trade_frame["net_r"]
        wins = int((net > 0).sum())
        losses = int((net < 0).sum())
        gross_profit = net.where(net > 0, 0).sum()
        gross_loss = -net.where(net < 0, 0).sum()
    else:
        trade_frame = pd.DataFrame(columns=["entry_time", "exit_time", "direction", "entry", "exit", "sl", "tp", "gross_r", "net_r", "reason"])
        net = pd.Series(dtype=float)
        wins = losses = 0
        gross_profit = gross_loss = 0.0

    running_peak = 0.0
    max_drawdown = 0.0
    for _, value in equity_curve:
        running_peak = max(running_peak, value)
        max_drawdown = min(max_drawdown, value - running_peak)

    return {
        "trades": len(trade_frame),
        "wins": wins,
        "losses": losses,
        "win_rate_pct": 100 * wins / len(trade_frame) if len(trade_frame) else 0.0,
        "net_r": float(net.sum()) if len(net) else 0.0,
        "profit_factor": float(gross_profit / gross_loss) if gross_loss else (float("inf") if gross_profit > 0 else 0.0),
        "expectancy_r": float(net.mean()) if len(net) else 0.0,
        "max_drawdown_r": float(max_drawdown),
    }, trade_frame


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--interval", choices=["15m", "1h", "4h"], default="1h")
    parser.add_argument("--days", type=int, default=180)
    parser.add_argument("--volume", type=float, default=1.0)
    parser.add_argument("--quote", default="USDT", choices=["USDT", "BTC"])
    parser.add_argument("--variant", default="ema_pullback", choices=["ema_pullback", "ema_crossover_volume"])
    args = parser.parse_args()

    output_dir = Path(__file__).resolve().parent
    top30 = fetch_top30()
    available = fetch_spot_symbols()

    universe = []
    for rank, coin in enumerate(top30, 1):
        pair = pair_for_coin(str(coin["symbol"]), available, quote=args.quote)
        if pair:
            universe.append({
                "rank": rank,
                "name": coin["name"],
                "symbol": coin["symbol"].upper(),
                "pair": pair,
            })

    universe_frame = pd.DataFrame(universe)
    universe_frame.to_csv(output_dir / "top30_available_pairs.csv", index=False)

    end_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    start_ms = end_ms - args.days * 24 * 60 * 60 * 1000

    summaries = []
    all_trades = []
    for item in universe:
        print("Fetching", item["pair"])
        try:
            raw = fetch_klines(item["pair"], args.interval, start_ms, end_ms)
            if len(raw) < 300:
                continue
            data = add_indicators(raw)
            stats, trades = backtest(data, volume_multiplier=args.volume, variant=args.variant)
            row = {"rank": item["rank"], "coin": item["name"], "symbol": item["symbol"], "pair": item["pair"]}
            row.update(stats)
            summaries.append(row)
            if not trades.empty:
                trades.insert(0, "rank", item["rank"])
                trades.insert(1, "coin", item["name"])
                trades.insert(2, "pair", item["pair"])
                all_trades.append(trades)
        except Exception as exc:
            print("  skipped:", exc)

    result = pd.DataFrame(summaries)
    variant_tag = "cross_volume" if args.variant == "ema_crossover_volume" else "pullback"
    result_path = output_dir / f"results_{args.quote.lower()}_{args.interval}_{args.days}d_{variant_tag}.csv"
    result.to_csv(result_path, index=False)

    trade_path = output_dir / f"trades_{args.quote.lower()}_{args.interval}_{args.days}d_{variant_tag}.csv"
    if all_trades:
        pd.concat(all_trades, ignore_index=True).to_csv(trade_path, index=False)
    else:
        pd.DataFrame().to_csv(trade_path, index=False)

    print("\nUniverse:")
    print(universe_frame.to_string(index=False))
    print("\nBacktest:")
    if not result.empty:
        print(result.sort_values("net_r", ascending=False).to_string(index=False))
    print("\nSaved:")
    print(result_path)
    print(trade_path)


if __name__ == "__main__":
    main()
