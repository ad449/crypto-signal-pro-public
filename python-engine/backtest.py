#!/usr/bin/env python3
"""
backtest.py — APEX Strategy Comprehensive Backtest
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Tests all available Binance USDT pairs across 4h, 1h, 15m timeframes.
Uses asyncio + aiohttp for fast parallel data fetching.
Outputs full statistics: win rate, expectancy, profit factor, equity curve,
breakdown by pair/timeframe/tier/direction.
Saves results to backtest_results.json + backtest_report.txt
"""

import asyncio
import aiohttp
import json
import sys
import time
import os
from collections import defaultdict
from typing import List, Dict, Optional, Tuple
from datetime import datetime, timezone
import numpy as np

sys.path.insert(0, os.path.dirname(__file__))
from strategy import compute_signals

# ── Configuration ──────────────────────────────────────────────────────────────

# All three timeframes — event-based strategy won't over-generate
TIMEFRAMES = ['4h', '1h', '15m']

# Candles to fetch per timeframe
TF_CONFIG = {
    '4h':  {'limit': 700,  'expiry_candles': 30,  'label': '~116 days'},
    '1h':  {'limit': 1000, 'expiry_candles': 96,  'label': '~41 days'},
    '15m': {'limit': 1000, 'expiry_candles': 288, 'label': '~10 days'},
}

BINANCE_REST  = 'https://api.binance.com/api/v3'
MIN_WARMUP    = 220          # candles needed before first signal scan
BATCH_SIZE    = 8            # parallel fetches at a time
REQUEST_DELAY = 0.15         # seconds between batches (rate limit)
MIN_SIGNALS   = 1            # skip pair/tf if fewer signals than this
TOP_N_PAIRS   = 60           # test top 60 pairs by volume

# Exclude stablecoins/pegged/rebasing — they pollute statistics
EXCLUDED_PAIRS = {
    'RLUSDUSDT','USD1USDT','TUSDUSDT','USDPUSDT','SUSDUSDT',
    'DAIUSDT','FDUSDUSDT','BUSDUSDT','EURUSDT','GBPUSDT',
    'PAXGUSDT','XAUTUSDT','UUSDT','AUDUSDT','BRLLUSDT',
}

# ── Fetch all active USDT pairs sorted by 24h quote volume ────────────────────

async def fetch_top_pairs(session: aiohttp.ClientSession, top_n: int) -> List[str]:
    """Get top N USDT trading pairs by 24h volume, excluding stablecoins."""
    STABLE = {'USDT','USDC','BUSD','TUSD','FDUSD','DAI','USDP','SUSD',
              'EUR','GBP','AUD','BRL','TRY','RUB'}
    try:
        async with session.get(f'{BINANCE_REST}/ticker/24hr',
                               timeout=aiohttp.ClientTimeout(total=15)) as r:
            data = await r.json()
        usdt = [
            d for d in data
            if d['symbol'].endswith('USDT')
            and d['symbol'].replace('USDT','') not in STABLE
            and d['symbol'] not in EXCLUDED_PAIRS
            and float(d.get('quoteVolume', 0)) > 0
        ]
        usdt.sort(key=lambda x: float(x['quoteVolume']), reverse=True)
        symbols = [d['symbol'] for d in usdt[:top_n]]
        return symbols
    except Exception as e:
        print(f'  ⚠ Could not fetch pair list: {e}')
        # Fallback to a known-good list
        return [
            'BTCUSDT','ETHUSDT','SOLUSDT','BNBUSDT','XRPUSDT',
            'ADAUSDT','AVAXUSDT','DOTUSDT','MATICUSDT','LINKUSDT',
            'LTCUSDT','UNIUSDT','ATOMUSDT','NEARUSDT','ARBUSDT',
            'INJUSDT','OPUSDT','APTUSDT','SUIUSDT','TIAUSDT',
            'DOGEUSDT','SHIBUSDT','PEPEUSDT','WIFUSDT','JUPUSDT',
            'FETUSDT','WLDUSDT','STRKUSDT','EIGENUSDT','ENAUSDT',
        ]

# ── Candle Fetching ────────────────────────────────────────────────────────────

async def fetch_candles(session: aiohttp.ClientSession,
                        pair: str, tf: str, limit: int) -> List[dict]:
    url = f'{BINANCE_REST}/klines?symbol={pair}&interval={tf}&limit={limit}'
    try:
        async with session.get(url, timeout=aiohttp.ClientTimeout(total=12)) as r:
            if r.status == 400:
                return []   # pair/tf combo doesn't exist — silently skip
            if r.status != 200:
                return []
            data = await r.json()
            return [{
                'time':   int(c[0]) // 1000,
                'open':   float(c[1]),
                'high':   float(c[2]),
                'low':    float(c[3]),
                'close':  float(c[4]),
                'volume': float(c[5]),
            } for c in data]
    except Exception:
        return []

# ── Outcome Checking ───────────────────────────────────────────────────────────

def check_outcome(signal: dict, future: List[dict], expiry: int) -> dict:
    """
    Walk forward through future candles and determine WIN / LOSS / EXPIRED.
    Handles same-candle ambiguity via open price comparison.
    """
    entry   = signal['entry']
    tp      = signal['takeProfit']
    sl      = signal['stopLoss']
    is_long = signal['type'] == 'LONG'
    sl_dist = abs(entry - sl)

    if sl_dist == 0:
        return {'status': 'INVALID', 'rr': 0.0, 'bars': 0}

    for idx, c in enumerate(future[:expiry]):
        tp_hit = c['high'] >= tp if is_long else c['low']  <= tp
        sl_hit = c['low']  <= sl if is_long else c['high'] >= sl

        if tp_hit and sl_hit:
            # Same candle — use open to decide which hit first
            if is_long:
                tp_first = c['open'] >= tp   # gapped above TP → win
            else:
                tp_first = c['open'] <= tp   # gapped below TP → win
            if tp_first:
                return {'status': 'WIN',  'rr': round( abs(tp-entry)/sl_dist, 2), 'bars': idx+1}
            else:
                return {'status': 'LOSS', 'rr': round(-abs(sl-entry)/sl_dist, 2), 'bars': idx+1}

        if tp_hit:
            return {'status': 'WIN',  'rr': round( abs(tp-entry)/sl_dist, 2), 'bars': idx+1}
        if sl_hit:
            return {'status': 'LOSS', 'rr': round(-abs(sl-entry)/sl_dist, 2), 'bars': idx+1}

    return {'status': 'EXPIRED', 'rr': 0.0, 'bars': expiry}

# ── Statistics ─────────────────────────────────────────────────────────────────

def calc_stats(results: List[dict]) -> dict:
    if not results:
        return {}

    resolved = [r for r in results if r['outcome']['status'] in ('WIN','LOSS')]
    wins     = [r for r in resolved if r['outcome']['status'] == 'WIN']
    losses   = [r for r in resolved if r['outcome']['status'] == 'LOSS']
    expired  = [r for r in results  if r['outcome']['status'] == 'EXPIRED']

    n_res  = len(resolved)
    n_win  = len(wins)
    n_loss = len(losses)
    wr     = round(n_win / n_res * 100, 1) if n_res else 0.0

    r_won  = sum(r['outcome']['rr'] for r in wins)
    r_lost = abs(sum(r['outcome']['rr'] for r in losses))

    pf          = round(r_won / r_lost, 2) if r_lost > 0 else (99.0 if r_won > 0 else 0.0)
    expectancy  = round((r_won - r_lost) / n_res, 3) if n_res else 0.0
    total_r     = round(r_won - r_lost, 2)
    avg_rr_win  = round(r_won  / n_win,  2) if n_win  else 0.0
    avg_rr_loss = round(-r_lost / n_loss, 2) if n_loss else 0.0
    avg_bars    = round(sum(r['outcome']['bars'] for r in resolved) / n_res, 1) if n_res else 0.0
    avg_conf    = round(sum(r['signal']['confidence'] for r in results) / len(results), 1)

    # Equity curve + drawdown
    equity   = []
    cum_r    = 0.0
    peak     = 0.0
    max_dd   = 0.0
    cons_win = cons_loss = cur_streak = streak_type = 0
    max_cons_win = max_cons_loss = 0

    for r in sorted(results, key=lambda x: x['signal']['candleTime']):
        st = r['outcome']['status']
        if st == 'WIN':
            cum_r += r['outcome']['rr']
            equity.append(round(cum_r, 2))
            if streak_type == 'W':
                cur_streak += 1
            else:
                cur_streak = 1; streak_type = 'W'
            max_cons_win = max(max_cons_win, cur_streak)
        elif st == 'LOSS':
            cum_r += r['outcome']['rr']
            equity.append(round(cum_r, 2))
            if streak_type == 'L':
                cur_streak += 1
            else:
                cur_streak = 1; streak_type = 'L'
            max_cons_loss = max(max_cons_loss, cur_streak)

        if equity:
            if equity[-1] > peak:
                peak = equity[-1]
            dd = peak - equity[-1]
            if dd > max_dd:
                max_dd = dd

    def group(key_fn):
        g = defaultdict(lambda: {'w': 0, 'l': 0, 'r': 0.0})
        for r in resolved:
            k = key_fn(r)
            if r['outcome']['status'] == 'WIN':
                g[k]['w'] += 1
                g[k]['r'] += r['outcome']['rr']
            else:
                g[k]['l'] += 1
                g[k]['r'] += r['outcome']['rr']
        out = {}
        for k, v in g.items():
            t  = v['w'] + v['l']
            wr = round(v['w'] / t * 100, 1) if t else 0.0
            out[k] = {
                'wins': v['w'], 'losses': v['l'],
                'win_rate': wr, 'total_r': round(v['r'], 2),
                'pf': round(v['w'] * avg_rr_win / max(v['l'] * abs(avg_rr_loss), 0.01), 2)
            }
        return dict(sorted(out.items(), key=lambda x: -x[1]['win_rate']))

    return {
        'total':           len(results),
        'resolved':        n_res,
        'wins':            n_win,
        'losses':          n_loss,
        'expired':         len(expired),
        'win_rate':        wr,
        'avg_rr_win':      avg_rr_win,
        'avg_rr_loss':     avg_rr_loss,
        'profit_factor':   pf,
        'expectancy':      expectancy,
        'total_r':         total_r,
        'max_drawdown_r':  round(max_dd, 2),
        'avg_bars':        avg_bars,
        'avg_confidence':  avg_conf,
        'max_cons_wins':   max_cons_win,
        'max_cons_losses': max_cons_loss,
        'equity_curve':    equity,
        'by_pair':         group(lambda r: r['signal']['pair']),
        'by_tf':           group(lambda r: r['signal']['timeframe']),
        'by_type':         group(lambda r: r['signal']['type']),
        'by_tier':         group(lambda r: r['signal']['tier']),
    }

# ── Reporting ──────────────────────────────────────────────────────────────────

def sep(c='─', w=70):
    return c * w

def verdict(expectancy: float, wr: float, pf: float) -> str:
    if expectancy >= 0.5 and wr >= 50 and pf >= 1.5:
        return '🏆 HIGHLY PROFITABLE — Strong edge detected'
    if expectancy >= 0.3 and wr >= 42 and pf >= 1.2:
        return '✅ PROFITABLE — Positive expectancy confirmed'
    if expectancy >= 0.1:
        return '🟡 MARGINAL EDGE — Profitable but needs more data'
    if expectancy >= 0.0:
        return '⚠️  BREAKEVEN — No meaningful edge'
    return '❌ UNPROFITABLE — Strategy needs revision'

def bar(pct: float, width: int = 20) -> str:
    filled = int(round(pct / 100 * width))
    return '█' * filled + '░' * (width - filled)

def print_report(stats: dict, pairs_tested: int, tfs_tested: List[str],
                 elapsed: float, lines: List[str]):

    def p(s=''):
        print(s)
        lines.append(s)

    p()
    p(sep('═'))
    p('  🔬  APEX STRATEGY — COMPREHENSIVE BACKTEST REPORT')
    p(f'  Generated: {datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")}')
    p(sep('═'))
    p(f'  Pairs tested    : {pairs_tested}')
    p(f'  Timeframes      : {", ".join(tfs_tested)}')
    p(f'  Elapsed time    : {elapsed:.1f}s')
    p()
    p(f'  Total signals   : {stats["total"]}')
    p(f'  Resolved (W+L)  : {stats["resolved"]}')
    p(f'  Wins            : {stats["wins"]}')
    p(f'  Losses          : {stats["losses"]}')
    p(f'  Expired         : {stats["expired"]}')
    p()
    p(f'  Win Rate        : {stats["win_rate"]}%   {bar(stats["win_rate"])}')
    p(f'  Avg R:R (wins)  : 1:{stats["avg_rr_win"]}')
    p(f'  Avg R:R (losses): {stats["avg_rr_loss"]}R')
    p(f'  Profit Factor   : {stats["profit_factor"]}  (need > 1.0)')
    p(f'  Expectancy      : {stats["expectancy"]:+.3f} R / trade')
    p(f'  Total R         : {stats["total_r"]:+.2f} R')
    p(f'  Max Drawdown    : -{stats["max_drawdown_r"]:.2f} R')
    p(f'  Avg bars to res.: {stats["avg_bars"]}')
    p(f'  Avg confidence  : {stats["avg_confidence"]}%')
    p(f'  Max cons. wins  : {stats["max_cons_wins"]}')
    p(f'  Max cons. losses: {stats["max_cons_losses"]}')
    p()
    p(f'  Strategy Verdict: {verdict(stats["expectancy"], stats["win_rate"], stats["profit_factor"])}')

    # ── By Timeframe ────────────────────────────────────────────────────────────
    p()
    p(sep('─'))
    p(f'  {"By Timeframe":<14} {"W":>5} {"L":>5} {"WR%":>7} {"Total R":>9} {"PF":>6}')
    p(sep('─'))
    for k, v in stats['by_tf'].items():
        p(f'  {k:<14} {v["wins"]:>5} {v["losses"]:>5} '
          f'{v["win_rate"]:>6.1f}%  {v["total_r"]:>+8.2f}  {v["pf"]:>5.2f}  '
          f'{bar(v["win_rate"], 15)}')

    # ── By Direction ────────────────────────────────────────────────────────────
    p()
    p(sep('─'))
    p(f'  {"By Direction":<14} {"W":>5} {"L":>5} {"WR%":>7} {"Total R":>9} {"PF":>6}')
    p(sep('─'))
    for k, v in stats['by_type'].items():
        p(f'  {k:<14} {v["wins"]:>5} {v["losses"]:>5} '
          f'{v["win_rate"]:>6.1f}%  {v["total_r"]:>+8.2f}  {v["pf"]:>5.2f}  '
          f'{bar(v["win_rate"], 15)}')

    # ── By Tier ─────────────────────────────────────────────────────────────────
    p()
    p(sep('─'))
    p(f'  {"By Tier":<14} {"W":>5} {"L":>5} {"WR%":>7} {"Total R":>9} {"PF":>6}')
    p(sep('─'))
    for k, v in stats['by_tier'].items():
        p(f'  {k:<14} {v["wins"]:>5} {v["losses"]:>5} '
          f'{v["win_rate"]:>6.1f}%  {v["total_r"]:>+8.2f}  {v["pf"]:>5.2f}  '
          f'{bar(v["win_rate"], 15)}')

    # ── Top 15 pairs by win rate (min 3 resolved) ───────────────────────────────
    top_pairs = {k: v for k, v in stats['by_pair'].items()
                 if v['wins'] + v['losses'] >= 3}
    top_pairs = dict(sorted(top_pairs.items(), key=lambda x: -x[1]['win_rate'])[:15])
    if top_pairs:
        p()
        p(sep('─'))
        p(f'  {"Top Pairs (≥3 signals)":<22} {"W":>4} {"L":>4} {"WR%":>7} {"Total R":>9}')
        p(sep('─'))
        for k, v in top_pairs.items():
            p(f'  {k:<22} {v["wins"]:>4} {v["losses"]:>4} '
              f'{v["win_rate"]:>6.1f}%  {v["total_r"]:>+8.2f}  {bar(v["win_rate"], 12)}')

    # ── Bottom 10 pairs ─────────────────────────────────────────────────────────
    bot_pairs = {k: v for k, v in stats['by_pair'].items()
                 if v['wins'] + v['losses'] >= 3}
    bot_pairs = dict(sorted(bot_pairs.items(), key=lambda x: x[1]['win_rate'])[:10])
    if bot_pairs:
        p()
        p(sep('─'))
        p(f'  {"Worst Pairs (≥3 signals)":<22} {"W":>4} {"L":>4} {"WR%":>7} {"Total R":>9}')
        p(sep('─'))
        for k, v in bot_pairs.items():
            p(f'  {k:<22} {v["wins"]:>4} {v["losses"]:>4} '
              f'{v["win_rate"]:>6.1f}%  {v["total_r"]:>+8.2f}  {bar(v["win_rate"], 12)}')

    # ── Mini equity curve (ASCII) ───────────────────────────────────────────────
    eq = stats.get('equity_curve', [])
    if len(eq) >= 5:
        p()
        p(sep('─'))
        p('  Equity Curve (cumulative R):')
        p()
        chart_h = 8
        chart_w = min(60, len(eq))
        step    = max(1, len(eq) // chart_w)
        sampled = eq[::step][-chart_w:]
        mn, mx  = min(sampled), max(sampled)
        rng     = mx - mn if mx != mn else 1.0
        rows    = []
        for row in range(chart_h, -1, -1):
            threshold = mn + (row / chart_h) * rng
            label = f'{threshold:>+7.1f}R │'
            line  = ''
            for val in sampled:
                line += '█' if val >= threshold else ' '
            rows.append(f'  {label}{line}')
        for row in rows:
            p(row)
        p(f'  {"":>9}└{"─"*chart_w}')
        p(f'  {"":>10}Start{"":>{chart_w//2-5}}End ({len(eq)} trades)')

    p()
    p(sep('═'))
    p('  Backtest complete.')
    p(sep('═'))
    p()


# ── Main ───────────────────────────────────────────────────────────────────────

async def run_backtest():
    start_time = time.time()
    all_results: List[dict] = []
    report_lines: List[str] = []

    print()
    print(sep('═'))
    print('  🔬  APEX STRATEGY — COMPREHENSIVE BACKTEST')
    print('  Fetching top pairs by volume...')
    print(sep('═'))

    async with aiohttp.ClientSession() as session:

        # ── Step 1: Get pair list ────────────────────────────────────────────────
        pairs = await fetch_top_pairs(session, TOP_N_PAIRS)
        print(f'  Testing {len(pairs)} pairs × {len(TIMEFRAMES)} timeframes')
        print(f'  Pairs: {", ".join(pairs[:10])}{"..." if len(pairs)>10 else ""}')
        print()

        # ── Step 2: Fetch & scan all pairs ──────────────────────────────────────
        tasks: List[Tuple[str,str,int]] = [
            (pair, tf, TF_CONFIG[tf]['limit'])
            for pair in pairs
            for tf in TIMEFRAMES
        ]

        total_tasks  = len(tasks)
        done_tasks   = 0
        stream_count = 0
        signal_count = 0

        for batch_start in range(0, total_tasks, BATCH_SIZE):
            batch = tasks[batch_start : batch_start + BATCH_SIZE]

            # Fetch all candles in this batch concurrently
            fetch_coros = [fetch_candles(session, p, t, lim) for p, t, lim in batch]
            candle_sets = await asyncio.gather(*fetch_coros, return_exceptions=True)

            for (pair, tf, _), candles in zip(batch, candle_sets):
                done_tasks += 1
                prog = f'[{done_tasks:>3}/{total_tasks}]'

                if isinstance(candles, Exception) or not candles or len(candles) < MIN_WARMUP + 10:
                    print(f'  {prog} ✗ {pair:>12} {tf:<4}  (insufficient data)')
                    continue

                # Skip excluded pairs (stablecoins etc.)
                if pair in EXCLUDED_PAIRS:
                    print(f'  {prog} - {pair:>12} {tf:<4}  (excluded — pegged/stable)')
                    continue

                expiry = TF_CONFIG[tf]['expiry_candles']
                seen   = set()           # dedup by candleTime+type
                stream_sigs = 0

                # Sliding window scan
                for idx in range(MIN_WARMUP, len(candles) - 5):
                    window = candles[:idx + 1]
                    try:
                        sigs = compute_signals(window, pair, tf)
                    except Exception:
                        continue

                    for sig in sigs:
                        key = f"{sig['candleTime']}_{sig['type']}"
                        if key in seen:
                            continue
                        seen.add(key)

                        future  = candles[idx + 1:]
                        outcome = check_outcome(sig, future, expiry)

                        all_results.append({
                            'signal':  sig,
                            'outcome': outcome,
                        })
                        stream_sigs += 1

                stream_count += 1
                signal_count += stream_sigs
                status = '✓' if stream_sigs > 0 else '·'
                print(f'  {prog} {status} {pair:>12} {tf:<4}  {stream_sigs:>3} signals  '
                      f'({len(candles)} candles)')

            await asyncio.sleep(REQUEST_DELAY)

    elapsed = time.time() - start_time

    print()
    print(sep('─'))
    print(f'  Scan complete: {signal_count} total signals from {stream_count} streams')
    print(sep('─'))

    if not all_results:
        print()
        print('  ⚠  No signals generated across all pairs.')
        print('  Possible reasons:')
        print('  • Strategy filters too strict for current market conditions')
        print('  • Candle data insufficient for warmup')
        print()
        return

    # ── Step 3: Compute stats & print report ───────────────────────────────────
    stats = calc_stats(all_results)
    print_report(stats, len(pairs), TIMEFRAMES, elapsed, report_lines)

    # ── Step 4: Save results ────────────────────────────────────────────────────

    # JSON — full results
    json_path = os.path.join(os.path.dirname(__file__), 'backtest_results.json')
    save_data = {
        'generated':       datetime.now(timezone.utc).isoformat(),
        'pairs_tested':    len(pairs),
        'timeframes':      TIMEFRAMES,
        'elapsed_seconds': round(elapsed, 1),
        'stats':           stats,
        'signals': [
            {
                'pair':       r['signal']['pair'],
                'timeframe':  r['signal']['timeframe'],
                'type':       r['signal']['type'],
                'tier':       r['signal']['tier'],
                'confidence': r['signal']['confidence'],
                'entry':      r['signal']['entry'],
                'sl':         r['signal']['stopLoss'],
                'tp':         r['signal']['takeProfit'],
                'rr':         r['signal']['riskReward'],
                'candle_time':r['signal']['candleTime'],
                'outcome':    r['outcome']['status'],
                'rr_achieved':r['outcome']['rr'],
                'bars_held':  r['outcome']['bars'],
            }
            for r in all_results
        ],
    }
    # Remove non-serialisable items from stats
    save_data['stats'].pop('equity_curve', None)

    with open(json_path, 'w') as f:
        json.dump(save_data, f, indent=2)

    # TXT — human-readable report
    txt_path = os.path.join(os.path.dirname(__file__), 'backtest_report.txt')
    with open(txt_path, 'w') as f:
        f.write('\n'.join(report_lines))

    print(f'  📁 JSON results : {json_path}')
    print(f'  📄 Text report  : {txt_path}')
    print()


if __name__ == '__main__':
    asyncio.run(run_backtest())
