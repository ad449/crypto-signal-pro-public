#!/usr/bin/env python3
"""
rsi_heatmap.py — Live Multi-Timeframe RSI Heatmap Scanner
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Fetches top Binance USDT pairs, computes RSI across 4 timeframes
simultaneously, and displays a colour-coded live terminal heatmap.

Colour coding:
  🔴 RED    RSI < 30  → Extremely oversold   (strong buy zone)
  🟠 ORANGE RSI 30-40 → Oversold             (buy zone)
  ⚪ WHITE  RSI 40-60 → Neutral
  🟡 YELLOW RSI 60-70 → Overbought           (sell zone)
  🟢 GREEN  RSI > 70  → Extremely overbought (strong sell zone)

Multi-TF Confluence signals:
  STRONG BUY  → RSI < 35 on 3+ timeframes simultaneously
  BUY         → RSI < 40 on 2+ timeframes
  STRONG SELL → RSI > 65 on 3+ timeframes
  SELL        → RSI > 60 on 2+ timeframes

Usage:
  python3 rsi_heatmap.py              # scan top 50 pairs, refresh every 60s
  python3 rsi_heatmap.py --pairs 100  # scan top 100 pairs
  python3 rsi_heatmap.py --once       # single scan, no loop
"""

import asyncio
import aiohttp
import sys
import os
import time
import argparse
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple
import numpy as np
import talib

# ── Config ─────────────────────────────────────────────────────────────────────

TIMEFRAMES      = ['15m', '1h', '4h', '1d']
TF_CANDLES      = {'15m': 200, '1h': 200, '4h': 200, '1d': 200}
REFRESH_SECS    = 60       # how often to refresh the heatmap
BATCH_SIZE      = 10       # parallel fetches per batch
REQUEST_DELAY   = 0.1      # seconds between batches
RSI_PERIOD      = 14
BINANCE_REST    = 'https://api.binance.com/api/v3'

# Stablecoins / pegged assets to exclude
EXCLUDED = {
    'USDCUSDT','TUSDUSDT','BUSDUSDT','USDPUSDT','SUSDUSDT','DAIUSDT',
    'FDUSDUSDT','EURUSDT','GBPUSDT','PAXGUSDT','XAUTUSDT','PYUSDUSDT',
    'RLUSDUSDT','USD1USDT','UUSDT','XUSDUSDT','EURIUSDT',
}

# ── ANSI colour codes ──────────────────────────────────────────────────────────

class C:
    RESET   = '\033[0m'
    BOLD    = '\033[1m'
    RED     = '\033[91m'
    ORANGE  = '\033[38;5;214m'
    YELLOW  = '\033[93m'
    GREEN   = '\033[92m'
    CYAN    = '\033[96m'
    WHITE   = '\033[97m'
    GREY    = '\033[90m'
    MAGENTA = '\033[95m'
    BG_RED  = '\033[41m'
    BG_GRN  = '\033[42m'
    BG_DARK = '\033[40m'

def rsi_colour(rsi: Optional[float]) -> str:
    if rsi is None or np.isnan(rsi): return C.GREY
    if rsi < 25:  return C.RED + C.BOLD
    if rsi < 35:  return C.RED
    if rsi < 40:  return C.ORANGE
    if rsi < 60:  return C.WHITE
    if rsi < 65:  return C.YELLOW
    if rsi < 75:  return C.GREEN
    return C.GREEN + C.BOLD

def rsi_bar(rsi: Optional[float], width: int = 10) -> str:
    """Mini visual bar showing RSI position 0-100."""
    if rsi is None or np.isnan(rsi):
        return C.GREY + '─' * width + C.RESET
    pos = int(rsi / 100 * width)
    pos = max(0, min(width - 1, pos))
    bar = '─' * pos + '█' + '─' * (width - pos - 1)
    return rsi_colour(rsi) + bar + C.RESET

def fmt_rsi(rsi: Optional[float]) -> str:
    if rsi is None or np.isnan(rsi):
        return C.GREY + '  -- ' + C.RESET
    col = rsi_colour(rsi)
    return f"{col}{rsi:5.1f}{C.RESET}"

def confluence_label(rsis: Dict[str, float]) -> Tuple[str, str]:
    """
    Returns (label, colour) for the multi-TF confluence signal.
    rsis: {'15m': 42.1, '1h': 38.5, '4h': 45.2, '1d': 52.1}
    """
    vals = [v for v in rsis.values() if not np.isnan(v)]
    if not vals:
        return '       ', C.GREY

    os_extreme = sum(1 for v in vals if v < 25)   # < 25
    os_strong  = sum(1 for v in vals if v < 30)   # < 30
    os_zone    = sum(1 for v in vals if v < 40)   # < 40
    ob_extreme = sum(1 for v in vals if v > 75)   # > 75
    ob_strong  = sum(1 for v in vals if v > 70)   # > 70
    ob_zone    = sum(1 for v in vals if v > 60)   # > 60

    if os_extreme >= 2:   return '🔴 EXTREME BUY ', C.RED + C.BOLD
    if os_strong >= 3:    return '🔴 STRONG BUY  ', C.RED + C.BOLD
    if os_strong >= 2:    return '🟠 STRONG BUY  ', C.RED
    if os_zone >= 3:      return '🟠 BUY         ', C.ORANGE
    if os_zone >= 2:      return '🟠 MILD BUY    ', C.ORANGE
    if ob_extreme >= 2:   return '🟢 EXTREME SELL', C.GREEN + C.BOLD
    if ob_strong >= 3:    return '🟢 STRONG SELL ', C.GREEN + C.BOLD
    if ob_strong >= 2:    return '🟢 STRONG SELL ', C.GREEN
    if ob_zone >= 3:      return '🟡 SELL        ', C.YELLOW
    if ob_zone >= 2:      return '🟡 MILD SELL   ', C.YELLOW
    return '       NEUTRAL ', C.GREY

# ── Data Fetching ──────────────────────────────────────────────────────────────

async def get_top_pairs(session: aiohttp.ClientSession, top_n: int) -> List[str]:
    """Fetch top N USDT pairs sorted by 24h volume, exclude stables."""
    try:
        async with session.get(
            f'{BINANCE_REST}/ticker/24hr',
            timeout=aiohttp.ClientTimeout(total=15)
        ) as r:
            data = await r.json()

        usdt = [
            d for d in data
            if d['symbol'].endswith('USDT')
            and d['symbol'] not in EXCLUDED
            and float(d.get('quoteVolume', 0)) > 1_000_000  # min $1M daily vol
        ]
        usdt.sort(key=lambda x: float(x['quoteVolume']), reverse=True)
        return [d['symbol'] for d in usdt[:top_n]]
    except Exception as e:
        print(f"  ⚠ Pair fetch failed: {e}")
        return [
            'BTCUSDT','ETHUSDT','SOLUSDT','BNBUSDT','XRPUSDT',
            'ADAUSDT','DOGEUSDT','AVAXUSDT','LINKUSDT','DOTUSDT',
        ]


async def fetch_rsi(
    session: aiohttp.ClientSession,
    pair: str,
    tf: str,
    limit: int
) -> Optional[float]:
    """Fetch candles and compute RSI for a single pair+timeframe."""
    url = f'{BINANCE_REST}/klines?symbol={pair}&interval={tf}&limit={limit}'
    try:
        async with session.get(url, timeout=aiohttp.ClientTimeout(total=8)) as r:
            if r.status != 200:
                return None
            data = await r.json()
        closes = np.array([float(c[4]) for c in data], dtype=np.float64)
        if len(closes) < RSI_PERIOD + 2:
            return None
        rsi = talib.RSI(closes, timeperiod=RSI_PERIOD)
        val = rsi[-1]
        return float(val) if not np.isnan(val) else None
    except Exception:
        return None


async def scan_all(
    pairs: List[str],
    session: aiohttp.ClientSession
) -> Dict[str, Dict[str, Optional[float]]]:
    """
    Scan all pairs × timeframes concurrently.
    Returns {pair: {tf: rsi_value}}
    """
    results: Dict[str, Dict[str, Optional[float]]] = {
        p: {tf: None for tf in TIMEFRAMES} for p in pairs
    }

    # Build task list: (pair, tf, limit)
    tasks = [
        (pair, tf, TF_CANDLES[tf])
        for pair in pairs
        for tf in TIMEFRAMES
    ]

    for batch_start in range(0, len(tasks), BATCH_SIZE):
        batch = tasks[batch_start:batch_start + BATCH_SIZE]
        coros = [fetch_rsi(session, p, tf, lim) for p, tf, lim in batch]
        vals  = await asyncio.gather(*coros, return_exceptions=True)

        for (pair, tf, _), val in zip(batch, vals):
            if isinstance(val, float):
                results[pair][tf] = val

        # Small delay to respect rate limits
        await asyncio.sleep(REQUEST_DELAY)

    return results

# ── Display ────────────────────────────────────────────────────────────────────

def clear_screen():
    os.system('clear' if os.name == 'posix' else 'cls')


def print_heatmap(
    results: Dict[str, Dict[str, Optional[float]]],
    pairs: List[str],
    elapsed: float,
    refresh: int
):
    clear_screen()

    now = datetime.now(timezone.utc).strftime('%H:%M:%S UTC')
    print(f"\n{C.BOLD}{C.CYAN}{'━'*90}{C.RESET}")
    print(f"{C.BOLD}{C.CYAN}  📊  MULTI-TIMEFRAME RSI HEATMAP  │  {now}  │  {len(pairs)} pairs  │  refresh in {refresh}s{C.RESET}")
    print(f"{C.BOLD}{C.CYAN}{'━'*90}{C.RESET}")

    # Legend
    print(f"  {C.RED+C.BOLD}■{C.RESET} <25 Extreme OS  "
          f"{C.RED}■{C.RESET} 25-35 Oversold  "
          f"{C.ORANGE}■{C.RESET} 35-40 Mild OS  "
          f"{C.WHITE}■{C.RESET} 40-60 Neutral  "
          f"{C.YELLOW}■{C.RESET} 60-65 Mild OB  "
          f"{C.GREEN}■{C.RESET} 65-75 Overbought  "
          f"{C.GREEN+C.BOLD}■{C.RESET} >75 Extreme OB")
    print()

    # Header
    tf_labels = '  '.join(f"{C.BOLD}{tf:>6}{C.RESET}" for tf in TIMEFRAMES)
    print(f"  {C.BOLD}{'Pair':<14}{C.RESET}  {tf_labels}   {'Bar':>12}   {'Confluence Signal':<20}  {'Price':>14}")
    print(f"  {'─'*88}")

    # Sort rows — most extreme confluence first
    def sort_key(pair):
        rsis = results[pair]
        vals = [v for v in rsis.values() if v is not None and not np.isnan(v)]
        if not vals: return 50.0
        avg = sum(vals) / len(vals)
        # Sort: most oversold first, then most overbought, neutral last
        dist_from_50 = abs(avg - 50)
        return -dist_from_50

    sorted_pairs = sorted(pairs, key=sort_key)

    # Separate into buy zone, neutral, sell zone
    buy_zone     = []
    neutral_zone = []
    sell_zone    = []

    for pair in sorted_pairs:
        rsis = results[pair]
        vals = [v for v in rsis.values() if v is not None and not np.isnan(v)]
        if not vals:
            neutral_zone.append(pair)
            continue
        avg = sum(vals) / len(vals)
        if avg < 45:
            buy_zone.append(pair)
        elif avg > 55:
            sell_zone.append(pair)
        else:
            neutral_zone.append(pair)

    def print_section(section_pairs, label, colour):
        if not section_pairs:
            return
        print(f"\n  {colour}{C.BOLD}  {label} ({len(section_pairs)} pairs){C.RESET}")
        print(f"  {'─'*88}")
        for pair in section_pairs:
            rsis = results[pair]
            rsi_vals = '  '.join(fmt_rsi(rsis[tf]) for tf in TIMEFRAMES)
            vals = [rsis[tf] for tf in TIMEFRAMES if rsis[tf] is not None]
            avg_rsi = sum(vals) / len(vals) if vals else 50.0
            mini_bar = rsi_bar(avg_rsi, 12)
            conf_label, conf_col = confluence_label(
                {tf: rsis[tf] for tf in TIMEFRAMES if rsis[tf] is not None}
            )
            # Get price from last 1h candle close (approximated from RSI fetch)
            sym = pair.replace('USDT', '')
            print(f"  {C.BOLD}{sym:<14}{C.RESET}  {rsi_vals}   {mini_bar}   {conf_col}{conf_label}{C.RESET}")

    print_section(buy_zone,     '🟠 OVERSOLD — Potential BUY Zone',  C.ORANGE)
    print_section(sell_zone,    '🟡 OVERBOUGHT — Potential SELL Zone', C.YELLOW)
    print_section(neutral_zone, '⚪ NEUTRAL',                          C.GREY)

    # ── Summary stats ──────────────────────────────────────────────────────────
    all_vals = [
        results[p][tf]
        for p in pairs
        for tf in TIMEFRAMES
        if results[p][tf] is not None
    ]
    if all_vals:
        avg_market = sum(all_vals) / len(all_vals)
        pct_oversold  = sum(1 for v in all_vals if v < 40) / len(all_vals) * 100
        pct_neutral   = sum(1 for v in all_vals if 40 <= v <= 60) / len(all_vals) * 100
        pct_overbought= sum(1 for v in all_vals if v > 60) / len(all_vals) * 100

        print(f"\n  {'─'*88}")
        print(f"  {C.BOLD}Market Summary:{C.RESET}  "
              f"Avg RSI: {C.BOLD}{avg_market:.1f}{C.RESET}  │  "
              f"{C.ORANGE}Oversold: {pct_oversold:.0f}%{C.RESET}  │  "
              f"{C.WHITE}Neutral: {pct_neutral:.0f}%{C.RESET}  │  "
              f"{C.YELLOW}Overbought: {pct_overbought:.0f}%{C.RESET}  │  "
              f"Scan time: {elapsed:.1f}s")

        # Market sentiment
        if avg_market < 35:
            sentiment = f"{C.RED+C.BOLD}🔴 MARKET EXTREMELY OVERSOLD — High probability bounce zone{C.RESET}"
        elif avg_market < 42:
            sentiment = f"{C.ORANGE+C.BOLD}🟠 MARKET OVERSOLD — Accumulation zone{C.RESET}"
        elif avg_market < 55:
            sentiment = f"{C.WHITE}⚪ MARKET NEUTRAL{C.RESET}"
        elif avg_market < 62:
            sentiment = f"{C.YELLOW}🟡 MARKET EXTENDED — Watch for pullbacks{C.RESET}"
        else:
            sentiment = f"{C.GREEN+C.BOLD}🟢 MARKET OVERBOUGHT — Distribution zone{C.RESET}"
        print(f"  {sentiment}")

    # ── Top signals ────────────────────────────────────────────────────────────
    strong_buys  = []
    strong_sells = []

    for pair in pairs:
        rsis = results[pair]
        vals = {tf: rsis[tf] for tf in TIMEFRAMES if rsis[tf] is not None}
        if not vals:
            continue
        os_count = sum(1 for v in vals.values() if v < 35)
        ob_count = sum(1 for v in vals.values() if v > 65)
        avg = sum(vals.values()) / len(vals)

        if os_count >= 2 or (os_count >= 1 and avg < 40):
            strong_buys.append((pair, vals, avg, os_count))
        if ob_count >= 2 or (ob_count >= 1 and avg > 60):
            strong_sells.append((pair, vals, avg, ob_count))

    strong_buys.sort(key=lambda x: x[2])   # lowest RSI first
    strong_sells.sort(key=lambda x: -x[2]) # highest RSI first

    if strong_buys or strong_sells:
        print(f"\n  {'─'*88}")
        print(f"  {C.BOLD}🎯 TOP SIGNALS:{C.RESET}")

    if strong_buys:
        print(f"\n  {C.RED+C.BOLD}  ▼ OVERSOLD — Potential BUY setups:{C.RESET}")
        for pair, vals, avg, count in strong_buys[:8]:
            tfs_info = '  '.join(
                f"{tf}:{fmt_rsi(vals.get(tf))}"
                for tf in TIMEFRAMES if tf in vals
            )
            sym = pair.replace('USDT','')
            print(f"    {C.BOLD}{sym:<12}{C.RESET}  avg RSI {C.RED}{avg:.1f}{C.RESET}  │  {tfs_info}")

    if strong_sells:
        print(f"\n  {C.GREEN+C.BOLD}  ▲ OVERBOUGHT — Potential SELL setups:{C.RESET}")
        for pair, vals, avg, count in strong_sells[:8]:
            tfs_info = '  '.join(
                f"{tf}:{fmt_rsi(vals.get(tf))}"
                for tf in TIMEFRAMES if tf in vals
            )
            sym = pair.replace('USDT','')
            print(f"    {C.BOLD}{sym:<12}{C.RESET}  avg RSI {C.GREEN}{avg:.1f}{C.RESET}  │  {tfs_info}")

    print(f"\n  {C.GREY}Press Ctrl+C to exit  │  Next refresh in {refresh}s{C.RESET}")
    print(f"  {C.BOLD}{C.CYAN}{'━'*90}{C.RESET}\n")


# ── Export for strategy use ────────────────────────────────────────────────────

async def get_rsi_heatmap_data(
    pairs: List[str],
    session: aiohttp.ClientSession
) -> Dict[str, Dict[str, Optional[float]]]:
    """
    Public function used by strategy_rsi_confluence.py.
    Returns {pair: {'15m': rsi, '1h': rsi, '4h': rsi, '1d': rsi}}
    """
    return await scan_all(pairs, session)


# ── Main loop ──────────────────────────────────────────────────────────────────

async def main(top_n: int, once: bool, refresh: int):
    print(f"\n{C.CYAN}  Loading top {top_n} pairs...{C.RESET}")

    async with aiohttp.ClientSession() as session:
        pairs = await get_top_pairs(session, top_n)
        print(f"  Got {len(pairs)} pairs. Starting scan...")

        while True:
            t0 = time.time()
            results = await scan_all(pairs, session)
            elapsed = time.time() - t0

            countdown = refresh
            print_heatmap(results, pairs, elapsed, countdown)

            if once:
                break

            # Countdown refresh
            for remaining in range(refresh, 0, -1):
                # Reprint just the last line with updated countdown
                print(f"\r  {C.GREY}Next refresh in {remaining}s ...{C.RESET}    ", end='', flush=True)
                await asyncio.sleep(1)

            # Re-fetch pairs periodically (every 10 refreshes)
            pairs = await get_top_pairs(session, top_n)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='RSI Heatmap Scanner')
    parser.add_argument('--pairs',   type=int, default=50,          help='Number of top pairs to scan (default: 50)')
    parser.add_argument('--refresh', type=int, default=REFRESH_SECS, help='Refresh interval in seconds (default: 60)')
    parser.add_argument('--once',    action='store_true',           help='Single scan, no auto-refresh')
    args = parser.parse_args()

    try:
        asyncio.run(main(args.pairs, args.once, args.refresh))
    except KeyboardInterrupt:
        print(f"\n{C.GREY}  Heatmap stopped.{C.RESET}\n")
