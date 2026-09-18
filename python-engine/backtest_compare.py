#!/usr/bin/env python3
"""
backtest_compare.py — Head-to-Head Strategy Comparison
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Tests APEX v5 vs RSI Confluence side-by-side on identical data.
Same pairs, same timeframes, same candles, same outcome checker.
Outputs a full comparison report with winner verdict.
"""

import asyncio
import aiohttp
import json
import sys
import os
import time
from collections import defaultdict
from typing import List, Dict, Optional, Tuple
from datetime import datetime, timezone
import numpy as np

sys.path.insert(0, os.path.dirname(__file__))

# Import both strategies
import strategy              as apex_v5
import strategy_rsi_confluence as rsi_conf

# ── Config ─────────────────────────────────────────────────────────────────────

TIMEFRAMES  = ['4h', '1h']    # drop 15m for speed — 4h+1h are the meaningful TFs
TF_CONFIG   = {
    '4h':  {'limit': 700,  'expiry': 30},
    '1h':  {'limit': 1000, 'expiry': 96},
}
TOP_N_PAIRS  = 40          # reduced for speed
BATCH_SIZE   = 8
REQUEST_DELAY= 0.12
MIN_WARMUP   = 220
SCAN_STEP    = 3           # scan every Nth candle instead of every candle (3× faster)
BINANCE_REST = 'https://api.binance.com/api/v3'

EXCLUDED = {
    'RLUSDUSDT','USD1USDT','TUSDUSDT','USDPUSDT','SUSDUSDT','DAIUSDT',
    'FDUSDUSDT','BUSDUSDT','EURUSDT','GBPUSDT','PAXGUSDT','XAUTUSDT',
    'UUSDT','AUDUSDT','BRLLUSDT','USDCUSDT','PYUSDUSDT','XUSDUSDT',
}

# ── Data Fetching ──────────────────────────────────────────────────────────────

async def fetch_pairs(session: aiohttp.ClientSession, n: int) -> List[str]:
    STABLE = {'USDT','USDC','BUSD','TUSD','FDUSD','DAI','USDP','SUSD','EUR','GBP'}
    try:
        async with session.get(f'{BINANCE_REST}/ticker/24hr',
                               timeout=aiohttp.ClientTimeout(total=15)) as r:
            data = await r.json()
        usdt = [
            d for d in data
            if d['symbol'].endswith('USDT')
            and d['symbol'].replace('USDT','') not in STABLE
            and d['symbol'] not in EXCLUDED
            and float(d.get('quoteVolume', 0)) > 500_000
        ]
        usdt.sort(key=lambda x: float(x['quoteVolume']), reverse=True)
        return [d['symbol'] for d in usdt[:n]]
    except Exception as e:
        print(f'  ⚠ Pair fetch error: {e}')
        return ['BTCUSDT','ETHUSDT','SOLUSDT','BNBUSDT','XRPUSDT',
                'ADAUSDT','DOGEUSDT','AVAXUSDT','LINKUSDT','DOTUSDT']


async def fetch_candles(session, pair, tf, limit) -> List[dict]:
    url = f'{BINANCE_REST}/klines?symbol={pair}&interval={tf}&limit={limit}'
    try:
        async with session.get(url, timeout=aiohttp.ClientTimeout(total=12)) as r:
            if r.status != 200:
                return []
            data = await r.json()
        return [{'time':int(c[0])//1000,'open':float(c[1]),'high':float(c[2]),
                 'low':float(c[3]),'close':float(c[4]),'volume':float(c[5])} for c in data]
    except Exception:
        return []

# ── Outcome Checker ────────────────────────────────────────────────────────────

def check_outcome(signal: dict, future: List[dict], expiry: int) -> dict:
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
            tp_first = (c['open'] >= tp) if is_long else (c['open'] <= tp)
            if tp_first:
                return {'status':'WIN',  'rr': round( abs(tp-entry)/sl_dist,2), 'bars':idx+1}
            return     {'status':'LOSS', 'rr': round(-abs(sl-entry)/sl_dist,2), 'bars':idx+1}
        if tp_hit:
            return {'status':'WIN',  'rr': round( abs(tp-entry)/sl_dist,2), 'bars':idx+1}
        if sl_hit:
            return {'status':'LOSS', 'rr': round(-abs(sl-entry)/sl_dist,2), 'bars':idx+1}

    return {'status':'EXPIRED', 'rr':0.0, 'bars':expiry}

# ── Statistics ─────────────────────────────────────────────────────────────────

def calc_stats(results: List[dict]) -> dict:
    if not results:
        return {'total':0,'resolved':0,'wins':0,'losses':0,'expired':0,
                'win_rate':0,'avg_rr_win':0,'avg_rr_loss':0,
                'profit_factor':0,'expectancy':0,'total_r':0,
                'max_drawdown_r':0,'avg_bars':0,'avg_confidence':0,
                'by_tf':{},'by_type':{},'by_tier':{},'equity_curve':[]}

    resolved = [r for r in results if r['outcome']['status'] in ('WIN','LOSS')]
    wins     = [r for r in resolved if r['outcome']['status'] == 'WIN']
    losses   = [r for r in resolved if r['outcome']['status'] == 'LOSS']
    expired  = [r for r in results  if r['outcome']['status'] == 'EXPIRED']

    n_res  = len(resolved)
    n_win  = len(wins)
    wr     = round(n_win/n_res*100,1) if n_res else 0.0
    r_won  = sum(r['outcome']['rr'] for r in wins)
    r_lost = abs(sum(r['outcome']['rr'] for r in losses))
    pf     = round(r_won/r_lost,2) if r_lost>0 else (99.0 if r_won>0 else 0.0)
    ev     = round((r_won-r_lost)/n_res,3) if n_res else 0.0
    total_r= round(r_won-r_lost,2)
    avg_w  = round(r_won/n_win,2)     if n_win            else 0.0
    avg_l  = round(-r_lost/max(len(losses),1),2)
    avg_b  = round(sum(r['outcome']['bars'] for r in resolved)/n_res,1) if n_res else 0.0
    avg_c  = round(sum(r['signal']['confidence'] for r in results)/len(results),1)

    # Equity + drawdown
    equity=[]; cum_r=0.0; peak=0.0; max_dd=0.0
    for r in sorted(results, key=lambda x: x['signal']['candleTime']):
        if r['outcome']['status'] in ('WIN','LOSS'):
            cum_r += r['outcome']['rr']
            equity.append(round(cum_r,2))
            if equity[-1]>peak: peak=equity[-1]
            dd=peak-equity[-1]
            if dd>max_dd: max_dd=dd

    def group(key_fn):
        g = defaultdict(lambda:{'w':0,'l':0,'r':0.0})
        for r in resolved:
            k=key_fn(r)
            if r['outcome']['status']=='WIN': g[k]['w']+=1; g[k]['r']+=r['outcome']['rr']
            else:                             g[k]['l']+=1; g[k]['r']+=r['outcome']['rr']
        out={}
        for k,v in g.items():
            t=v['w']+v['l']
            out[k]={'wins':v['w'],'losses':v['l'],
                    'win_rate':round(v['w']/t*100,1) if t else 0,
                    'total_r':round(v['r'],2)}
        return dict(sorted(out.items(),key=lambda x:-x[1]['win_rate']))

    return {'total':len(results),'resolved':n_res,'wins':n_win,
            'losses':len(losses),'expired':len(expired),
            'win_rate':wr,'avg_rr_win':avg_w,'avg_rr_loss':avg_l,
            'profit_factor':pf,'expectancy':ev,'total_r':total_r,
            'max_drawdown_r':round(max_dd,2),'avg_bars':avg_b,
            'avg_confidence':avg_c,
            'by_tf':group(lambda r:r['signal']['timeframe']),
            'by_type':group(lambda r:r['signal']['type']),
            'by_tier':group(lambda r:r['signal']['tier']),
            'equity_curve':equity}

# ── Scanning ───────────────────────────────────────────────────────────────────

async def scan_strategy(
    strategy_module,
    strategy_name: str,
    pairs: List[str],
    candle_cache: Dict[str, Dict[str, List[dict]]],
) -> List[dict]:
    """Run a strategy over the pre-fetched candle cache."""
    results = []
    total   = len(pairs) * len(TIMEFRAMES)
    done    = 0

    for pair in pairs:
        for tf in TIMEFRAMES:
            done += 1
            candles = candle_cache.get(pair, {}).get(tf, [])
            if len(candles) < MIN_WARMUP + 10:
                continue

            expiry = TF_CONFIG[tf]['expiry']
            seen   = set()
            count  = 0

            for idx in range(MIN_WARMUP, len(candles) - 5, SCAN_STEP):
                window = candles[:idx + 1]
                try:
                    sigs = strategy_module.compute_signals(window, pair, tf)
                except Exception:
                    continue

                for sig in sigs:
                    key = f"{sig['candleTime']}_{sig['type']}"
                    if key in seen:
                        continue
                    seen.add(key)
                    future  = candles[idx + 1:]
                    outcome = check_outcome(sig, future, expiry)
                    results.append({'signal': sig, 'outcome': outcome})
                    count += 1

            status = '✓' if count > 0 else '·'
            print(f"  [{strategy_name}] [{done:>3}/{total}] {status} {pair:>12} {tf:<4}  {count:>3} signals")

    return results

# ── Reporting ──────────────────────────────────────────────────────────────────

W = 72

def sep(c='─', w=W): return c * w

def bar(pct, width=18):
    filled = int(round(pct/100*width))
    return '█'*filled + '░'*(width-filled)

def verdict_str(ev, wr, pf):
    if ev >= 0.4 and wr >= 45 and pf >= 1.4: return '🏆 HIGHLY PROFITABLE'
    if ev >= 0.2 and wr >= 38 and pf >= 1.2: return '✅ PROFITABLE'
    if ev >= 0.05:                            return '🟡 MARGINAL EDGE'
    if ev >= 0.0:                             return '⚠️  BREAKEVEN'
    return '❌ UNPROFITABLE'

def print_side_by_side(s_a: dict, s_b: dict, name_a: str, name_b: str,
                       elapsed: float, pairs: int, lines: List[str]):
    def p(s=''):
        print(s); lines.append(s)

    p()
    p(sep('═',W*2+3))
    p(f"  🔬  HEAD-TO-HEAD BACKTEST COMPARISON")
    p(f"  Generated : {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}")
    p(f"  Pairs     : {pairs}   Timeframes: {', '.join(TIMEFRAMES)}   Elapsed: {elapsed:.1f}s")
    p(sep('═',W*2+3))

    # Column headers
    p(f"  {'METRIC':<28}  {name_a:^30}  {name_b:^30}")
    p(sep('─',W*2+3))

    def row(label, va, vb, highlight=False):
        la = str(va)
        lb = str(vb)
        winner = ''
        if highlight:
            # Try to determine winner numerically
            try:
                fa, fb = float(str(va).replace('%','').replace('R','')), \
                         float(str(vb).replace('%','').replace('R',''))
                if fa > fb:   winner_a, winner_b = ' ◀', '  '
                elif fb > fa: winner_a, winner_b = '  ', ' ◀'
                else:         winner_a, winner_b = '  ', '  '
            except: winner_a, winner_b = '  ', '  '
        else: winner_a, winner_b = '  ', '  '
        p(f"  {label:<28}  {la+winner_a:^30}  {lb+winner_b:^30}")

    def row_bar(label, va, vb, is_pct=True):
        suffix = '%' if is_pct else 'R'
        la = f"{va}{suffix}  {bar(va if is_pct else min(va*10,100), 12)}"
        lb = f"{vb}{suffix}  {bar(vb if is_pct else min(vb*10,100), 12)}"
        p(f"  {label:<28}  {la:<30}  {lb:<30}")

    p()
    p(f"  {'OVERVIEW':}")
    p(sep())

    row('Total signals',         s_a['total'],          s_b['total'])
    row('Resolved (W+L)',        s_a['resolved'],        s_b['resolved'])
    row('Wins',                  s_a['wins'],            s_b['wins'],  True)
    row('Losses',                s_a['losses'],          s_b['losses'])
    row('Expired',               s_a['expired'],         s_b['expired'])

    p()
    p(f"  {'PERFORMANCE':}")
    p(sep())

    row_bar('Win Rate',          s_a['win_rate'],        s_b['win_rate'])
    row('Avg R:R on Wins',       f"1:{s_a['avg_rr_win']}",  f"1:{s_b['avg_rr_win']}", True)
    row('Avg R:R on Losses',     f"{s_a['avg_rr_loss']}R",  f"{s_b['avg_rr_loss']}R")
    row('Profit Factor',         s_a['profit_factor'],   s_b['profit_factor'],  True)
    row('Expectancy / trade',    f"{s_a['expectancy']:+.3f}R", f"{s_b['expectancy']:+.3f}R", True)
    row('Total R accumulated',   f"{s_a['total_r']:+.2f}R",   f"{s_b['total_r']:+.2f}R",   True)
    row('Max Drawdown',          f"-{s_a['max_drawdown_r']}R", f"-{s_b['max_drawdown_r']}R")
    row('Avg bars to resolve',   s_a['avg_bars'],        s_b['avg_bars'])
    row('Avg signal confidence', f"{s_a['avg_confidence']}%",  f"{s_b['avg_confidence']}%")

    p()
    p(f"  {'VERDICT':}")
    p(sep())
    p(f"  {name_a:<28}  {verdict_str(s_a['expectancy'], s_a['win_rate'], s_a['profit_factor'])}")
    p(f"  {name_b:<28}  {verdict_str(s_b['expectancy'], s_b['win_rate'], s_b['profit_factor'])}")

    # ── Winner declaration ─────────────────────────────────────────────────────
    score_a = (s_a['expectancy']*40 + s_a['win_rate']*0.5 +
               s_a['profit_factor']*10 + (s_a['total_r']>0)*5)
    score_b = (s_b['expectancy']*40 + s_b['win_rate']*0.5 +
               s_b['profit_factor']*10 + (s_b['total_r']>0)*5)
    p()
    p(sep('═',W*2+3))
    if score_a > score_b * 1.05:
        p(f"  🥇  WINNER: {name_a}  (composite score {score_a:.1f} vs {score_b:.1f})")
    elif score_b > score_a * 1.05:
        p(f"  🥇  WINNER: {name_b}  (composite score {score_b:.1f} vs {score_a:.1f})")
    else:
        p(f"  🤝  TOO CLOSE TO CALL  ({name_a}: {score_a:.1f}  vs  {name_b}: {score_b:.1f})")
    p(sep('═',W*2+3))

    # ── Per-timeframe breakdown ────────────────────────────────────────────────
    p()
    p(f"  {'BY TIMEFRAME':}")
    all_tfs = sorted(set(list(s_a['by_tf'].keys()) + list(s_b['by_tf'].keys())))
    p(f"  {'TF':<8} {'A_WR':>7} {'A_R':>9}   {'B_WR':>7} {'B_R':>9}   Winner")
    p(sep())
    for tf in all_tfs:
        va = s_a['by_tf'].get(tf, {'win_rate':0,'total_r':0})
        vb = s_b['by_tf'].get(tf, {'win_rate':0,'total_r':0})
        w  = name_a if va['win_rate']>vb['win_rate'] else (name_b if vb['win_rate']>va['win_rate'] else 'TIE')
        p(f"  {tf:<8} {va['win_rate']:>6.1f}%  {va['total_r']:>+8.2f}R   "
          f"{vb['win_rate']:>6.1f}%  {vb['total_r']:>+8.2f}R   {w}")

    # ── Per-direction breakdown ────────────────────────────────────────────────
    p()
    p(f"  {'BY DIRECTION':}")
    all_dirs = sorted(set(list(s_a['by_type'].keys()) + list(s_b['by_type'].keys())))
    p(f"  {'Dir':<8} {'A_WR':>7} {'A_R':>9}   {'B_WR':>7} {'B_R':>9}   Winner")
    p(sep())
    for d in all_dirs:
        va = s_a['by_type'].get(d, {'win_rate':0,'total_r':0})
        vb = s_b['by_type'].get(d, {'win_rate':0,'total_r':0})
        w  = name_a if va['win_rate']>vb['win_rate'] else (name_b if vb['win_rate']>va['win_rate'] else 'TIE')
        p(f"  {d:<8} {va['win_rate']:>6.1f}%  {va['total_r']:>+8.2f}R   "
          f"{vb['win_rate']:>6.1f}%  {vb['total_r']:>+8.2f}R   {w}")

    # ── Per-tier breakdown ─────────────────────────────────────────────────────
    p()
    p(f"  {'BY TIER':}")
    all_tiers = sorted(set(list(s_a['by_tier'].keys()) + list(s_b['by_tier'].keys())))
    p(f"  {'Tier':<10} {'A_WR':>7} {'A_R':>9}   {'B_WR':>7} {'B_R':>9}   Winner")
    p(sep())
    for t in all_tiers:
        va = s_a['by_tier'].get(t, {'win_rate':0,'total_r':0})
        vb = s_b['by_tier'].get(t, {'win_rate':0,'total_r':0})
        w  = name_a if va['win_rate']>vb['win_rate'] else (name_b if vb['win_rate']>va['win_rate'] else 'TIE')
        p(f"  {t:<10} {va['win_rate']:>6.1f}%  {va['total_r']:>+8.2f}R   "
          f"{vb['win_rate']:>6.1f}%  {vb['total_r']:>+8.2f}R   {w}")

    # ── Equity curves side by side ─────────────────────────────────────────────
    for name, stats, sym in [(name_a, s_a, '▲'), (name_b, s_b, '●')]:
        eq = stats.get('equity_curve', [])
        if len(eq) < 5:
            continue
        p()
        p(f"  Equity Curve — {name}:")
        chart_w = 55
        step    = max(1, len(eq)//chart_w)
        sampled = eq[::step][-chart_w:]
        mn, mx  = min(sampled), max(sampled)
        rng     = mx-mn if mx!=mn else 1.0
        for row_n in range(6, -1, -1):
            thresh = mn + (row_n/6)*rng
            line   = ''.join('█' if v>=thresh else ' ' for v in sampled)
            p(f"  {thresh:>+8.1f}R │{line}")
        p(f"  {'':>9}└{'─'*chart_w}")

    p()
    p(sep('═',W*2+3))
    p()


# ── Main ───────────────────────────────────────────────────────────────────────

async def run():
    start = time.time()
    report_lines = []

    print()
    print(sep('═',W*2+3))
    print('  🔬  HEAD-TO-HEAD BACKTEST: APEX v5  vs  RSI Confluence')
    print(sep('═',W*2+3))
    print()

    async with aiohttp.ClientSession() as session:

        # ── Fetch pairs ────────────────────────────────────────────────────────
        print('  Fetching top pairs by volume...')
        pairs = await fetch_pairs(session, TOP_N_PAIRS)
        print(f'  Testing {len(pairs)} pairs × {len(TIMEFRAMES)} TFs\n')

        # ── Fetch ALL candles once and cache ───────────────────────────────────
        print('  Fetching candle data (shared between both strategies)...')
        candle_cache: Dict[str, Dict[str, List[dict]]] = {}
        tasks = [(p, tf, TF_CONFIG[tf]['limit']) for p in pairs for tf in TIMEFRAMES]

        for batch_start in range(0, len(tasks), BATCH_SIZE):
            batch = tasks[batch_start:batch_start+BATCH_SIZE]
            coros = [fetch_candles(session, p, tf, lim) for p, tf, lim in batch]
            results = await asyncio.gather(*coros, return_exceptions=True)
            for (pair, tf, _), candles in zip(batch, results):
                if isinstance(candles, list) and len(candles) >= MIN_WARMUP:
                    if pair not in candle_cache:
                        candle_cache[pair] = {}
                    candle_cache[pair][tf] = candles
            await asyncio.sleep(REQUEST_DELAY)

        cached_streams = sum(len(v) for v in candle_cache.values())
        print(f'  Cached {cached_streams} streams for {len(candle_cache)} pairs\n')

        valid_pairs = [p for p in pairs if p in candle_cache]

        # ── Run APEX v5 ────────────────────────────────────────────────────────
        print(sep('─',W*2+3))
        print('  Running APEX v5...')
        print(sep('─',W*2+3))
        results_apex = await scan_strategy(apex_v5, 'APEX-v5', valid_pairs, candle_cache)

        # ── Run RSI Confluence ─────────────────────────────────────────────────
        print()
        print(sep('─',W*2+3))
        print('  Running RSI Confluence...')
        print(sep('─',W*2+3))
        results_rsi  = await scan_strategy(rsi_conf, 'RSI-Conf', valid_pairs, candle_cache)

    elapsed = time.time() - start

    # ── Compute stats ──────────────────────────────────────────────────────────
    stats_apex = calc_stats(results_apex)
    stats_rsi  = calc_stats(results_rsi)

    # ── Print report ───────────────────────────────────────────────────────────
    print_side_by_side(stats_apex, stats_rsi, 'APEX-v5', 'RSI-Confluence',
                       elapsed, len(valid_pairs), report_lines)

    # ── Save outputs ───────────────────────────────────────────────────────────
    base = os.path.dirname(__file__)

    json_out = {
        'generated':  datetime.now(timezone.utc).isoformat(),
        'pairs':      len(valid_pairs),
        'timeframes': TIMEFRAMES,
        'elapsed_s':  round(elapsed, 1),
        'apex_v5':    {k:v for k,v in stats_apex.items() if k != 'equity_curve'},
        'rsi_conf':   {k:v for k,v in stats_rsi.items()  if k != 'equity_curve'},
    }
    with open(os.path.join(base, 'comparison_results.json'), 'w') as f:
        json.dump(json_out, f, indent=2)

    with open(os.path.join(base, 'comparison_report.txt'), 'w') as f:
        f.write('\n'.join(report_lines))

    print(f'  📁 JSON  → comparison_results.json')
    print(f'  📄 Text  → comparison_report.txt')
    print()


if __name__ == '__main__':
    asyncio.run(run())
