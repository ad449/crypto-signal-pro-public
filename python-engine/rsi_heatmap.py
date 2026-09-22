"""
rsi_heatmap.py — Live RSI Heatmap for all monitored pairs
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Shows a color-coded RSI heatmap across all pairs and timeframes.
Useful for spotting clusters of oversold pairs (potential signal burst).

Usage:
    python3 rsi_heatmap.py              # one-shot snapshot
    python3 rsi_heatmap.py --watch      # refresh every 60s
    python3 rsi_heatmap.py --tf 15m     # single timeframe
"""

import asyncio
import sys
import time
from datetime import datetime, timezone, timedelta

import aiohttp
import numpy as np
import talib

# ── Pairs to scan ─────────────────────────────────────────────────────────────
PAIRS = [
    'BTCUSDT','ETHUSDT','SOLUSDT','BNBUSDT','XRPUSDT','AVAXUSDT','DOGEUSDT',
    'MATICUSDT','LINKUSDT','NEARUSDT','ARBUSDT','OPUSDT','AAVEUSDT','UNIUSDT',
    'LTCUSDT','TRXUSDT','XLMUSDT','HBARUSDT','RAYUSDT','CAKEUSDT','ZECUSDT',
    'DASHUSDT','RUNEUSDT','PEPEUSDT','WLFIUSDT','JSTUSDT','TONUSDT',
    'INJUSDT','SEIUSDT','STXUSDT','MINAUSDT','ILVUSDT','GRTUSDT','AXSUSDT',
    'SNXUSDT','SUSHIUSDT','BALUSDT','1INCHUSDT','ARPAUSDT','GALUSDT',
    'MANAUSDT','PENDLEUSDT','ORDIUSDT','FLUXUSDT','ARKMUSDT','ZILUSDT',
    'HIVEUSDT','XECUSDT','DODOUSDT','IOTAUSDT','KAVAUSDT','OMUSDT',
    'CHZUSDT','FIDAUSDT','GMTUSDT','ZENUSDT','LSKUSDT','COTIUSDT',
    'REZUSDT','BERAUSDT','MEMEUSDT','BLURUSDT','PIXELUSDT','SCUSDT',
    'GHSTUSDT','MOVRUSDT','YGGUSDT','HEIUSDT','ACHUSDT','ALTUSDT',
    'FRONTUSDT','THETAUSDT','UMAUSDT','ADXUSDT','STOUSDT','GLMUSDT',
    'AUDIOUSDT','API3USDT','POWRUSDT','CVCUSDT','COWUSDT','CHRUSDT',
    'CELOUSDT','GASUSDT','AGLDUSDT','SUNUSDT','CTSIUSDT','ONEUSDT',
]

TIMEFRAMES = ['15m', '30m', '4h', '6h']
TF_LIMITS  = {'15m': 50, '30m': 50, '4h': 50, '6h': 50}

# ── Color codes ────────────────────────────────────────────────────────────────
def rsi_color(rsi: float) -> str:
    """ANSI color based on RSI value."""
    if rsi <= 25:  return '\033[91m'   # bright red   — extreme oversold
    if rsi <= 30:  return '\033[31m'   # red          — oversold
    if rsi <= 35:  return '\033[33m'   # yellow       — near oversold
    if rsi <= 45:  return '\033[93m'   # bright yellow — mild
    if rsi <= 55:  return '\033[37m'   # white        — neutral
    if rsi <= 65:  return '\033[36m'   # cyan         — mild overbought
    if rsi <= 75:  return '\033[34m'   # blue         — overbought
    return '\033[35m'                   # magenta      — extreme overbought

RESET = '\033[0m'
BOLD  = '\033[1m'


async def fetch_rsi(session: aiohttp.ClientSession, pair: str, tf: str) -> tuple:
    limit = TF_LIMITS.get(tf, 50)
    url   = f'https://api.binance.com/api/v3/klines?symbol={pair}&interval={tf}&limit={limit}'
    try:
        async with session.get(url, timeout=aiohttp.ClientTimeout(total=8)) as r:
            if r.status != 200:
                return pair, tf, None
            raw    = await r.json()
            closes = np.array([float(c[4]) for c in raw], dtype=np.float64)
            rsi    = talib.RSI(closes, 14)
            val    = float(rsi[-1]) if not np.isnan(rsi[-1]) else None
            price  = float(closes[-1])
            return pair, tf, val, price
    except Exception:
        return pair, tf, None, None


async def scan(timeframes=None) -> dict:
    """Scan all pairs and return RSI values keyed by pair+tf."""
    tfs     = timeframes or TIMEFRAMES
    results = {}

    async with aiohttp.ClientSession() as session:
        tasks = [(p, tf) for p in PAIRS for tf in tfs]
        for i in range(0, len(tasks), 40):
            batch = tasks[i:i+40]
            out   = await asyncio.gather(*[fetch_rsi(session, p, tf) for p, tf in batch])
            for item in out:
                if len(item) == 4:
                    pair, tf, rsi_val, price = item
                    if rsi_val is not None:
                        results[f"{pair}_{tf}"] = {'rsi': rsi_val, 'price': price}
            if i + 40 < len(tasks):
                await asyncio.sleep(0.15)

    return results


def print_heatmap(data: dict, timeframes=None):
    """Print color-coded RSI heatmap."""
    tfs      = timeframes or TIMEFRAMES
    now_pkt  = (datetime.now(timezone.utc) + timedelta(hours=5)).strftime('%H:%M PKT')

    print(f"\n{BOLD}RSI Heatmap — {now_pkt}{RESET}")
    print(f"{'Pair':<14}", end='')
    for tf in tfs:
        print(f"  {tf:>6}", end='')
    print(f"  {'Price':>12}  Signal")
    print('─' * (14 + len(tfs)*8 + 22))

    # Sort by lowest avg RSI first
    pair_avgs = []
    for pair in PAIRS:
        vals = [data.get(f"{pair}_{tf}", {}).get('rsi') for tf in tfs]
        vals = [v for v in vals if v is not None]
        if vals:
            pair_avgs.append((pair, sum(vals)/len(vals), vals))

    pair_avgs.sort(key=lambda x: x[1])

    oversold_pairs = []
    for pair, avg_rsi, _ in pair_avgs:
        print(f"{pair:<14}", end='')
        sig_parts = []
        for tf in tfs:
            entry = data.get(f"{pair}_{tf}", {})
            rsi   = entry.get('rsi')
            if rsi is not None:
                col = rsi_color(rsi)
                print(f"  {col}{rsi:>6.1f}{RESET}", end='')
                if rsi <= 33:
                    sig_parts.append(f"{tf}:{rsi:.0f}")
            else:
                print(f"  {'---':>6}", end='')

        price = data.get(f"{pair}_15m", {}).get('price', 0)
        price_str = f"${price:>11.6g}" if price < 1 else f"${price:>11.4f}"
        print(f"  {price_str}", end='')

        if sig_parts:
            print(f"  🔴 OS: {', '.join(sig_parts)}", end='')
            oversold_pairs.append((pair, avg_rsi, sig_parts))
        elif avg_rsi <= 40:
            print(f"  ⚡ Watching", end='')

        print()

    # Summary
    print('─' * (14 + len(tfs)*8 + 22))

    all_rsis = [v for pair in PAIRS for tf in tfs
                if (v := data.get(f"{pair}_{tf}", {}).get('rsi')) is not None]
    avg_rsi  = round(sum(all_rsis)/len(all_rsis), 1) if all_rsis else 0
    os_count = sum(1 for r in all_rsis if r <= 33)
    ob_count = sum(1 for r in all_rsis if r >= 65)

    print(f"\n{'Avg RSI:':<20} {rsi_color(avg_rsi)}{BOLD}{avg_rsi}{RESET}")
    print(f"{'Oversold (≤33):':<20} {BOLD}{os_count}{RESET} timeframe-pair combos")
    print(f"{'Overbought (≥65):':<20} {BOLD}{ob_count}{RESET} timeframe-pair combos")

    if oversold_pairs:
        print(f"\n{BOLD}🔥 OVERSOLD RIGHT NOW ({len(oversold_pairs)} pairs):{RESET}")
        for pair, avg, tfs_os in oversold_pairs[:10]:
            print(f"  {pair:<14} avg RSI={avg:.1f}  timeframes: {', '.join(tfs_os)}")
        print(f"\n  Strategy fires when RSI < 33 + reversal pattern on SAME candle.")
        print(f"  Check extension popup for live signals.")
    else:
        print(f"\n  No pairs oversold right now. Market avg RSI={avg_rsi}")
        if avg_rsi > 60:
            print(f"  Market is overbought — wait for pullback before signals fire.")

    # Color legend
    print(f"\n  Legend: "
          f"{rsi_color(20)}■ Extreme OS{RESET}  "
          f"{rsi_color(28)}■ Oversold{RESET}  "
          f"{rsi_color(34)}■ Near OS{RESET}  "
          f"{rsi_color(50)}■ Neutral{RESET}  "
          f"{rsi_color(70)}■ Overbought{RESET}  "
          f"{rsi_color(80)}■ Extreme OB{RESET}")


async def main():
    watch_mode = '--watch' in sys.argv
    single_tf  = None
    if '--tf' in sys.argv:
        idx = sys.argv.index('--tf')
        if idx + 1 < len(sys.argv):
            single_tf = [sys.argv[idx + 1]]

    tfs = single_tf or TIMEFRAMES

    print(f"Scanning {len(PAIRS)} pairs × {len(tfs)} timeframes...")
    if watch_mode:
        print("Watch mode: refreshing every 60s. Press Ctrl+C to stop.\n")

    while True:
        t0   = time.time()
        data = await scan(tfs)
        print_heatmap(data, tfs)
        elapsed = round(time.time() - t0, 1)
        print(f"\n  Scan time: {elapsed}s")

        if not watch_mode:
            break

        print(f"\n  Next refresh in 60s... (Ctrl+C to stop)")
        await asyncio.sleep(60)


if __name__ == '__main__':
    asyncio.run(main())
