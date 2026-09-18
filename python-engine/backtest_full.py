#!/usr/bin/env python3
"""
backtest_full.py — COMPREHENSIVE 7-Day Backtest
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Strategy  : RSI Confluence + EMA200 Filter + Trailing Stop
Pairs     : All available Binance USDT pairs (180+)
Timeframes: 15m, 30m, 1h, 2h, 4h, 6h, 12h, 1d
Window    : Last 7 days of each candle stream
Trailing  : Activates +0.5R, trails 0.35R below peak

Output    : Full terminal report + backtest_full_results.json
"""

import asyncio
import aiohttp
import json
import os
import sys
import time
from collections import defaultdict
from datetime import datetime, timezone
from typing import List, Dict, Tuple, Optional
import numpy as np
import talib

sys.path.insert(0, os.path.dirname(__file__))
from strategy_rsi_confluence import compute_signals, TRAIL_ACTIVATE_R, TRAIL_DISTANCE_R

# ── Config ─────────────────────────────────────────────────────────────────────

BINANCE_REST = 'https://api.binance.com/api/v3'

# All timeframes to test
TIMEFRAMES = ['15m', '30m', '1h', '2h', '4h', '6h', '12h', '1d']

# Candles needed per timeframe for 7-day test + 220-bar warmup
# Formula: warmup(220) + 7_days_in_bars
TF_CONFIG = {
    '15m': {'bars_per_day': 96,  'limit': 900,  'expiry': 192},  # 7d=672 bars
    '30m': {'bars_per_day': 48,  'limit': 560,  'expiry': 96},   # 7d=336 bars
    '1h':  {'bars_per_day': 24,  'limit': 400,  'expiry': 48},   # 7d=168 bars
    '2h':  {'bars_per_day': 12,  'limit': 304,  'expiry': 24},   # 7d=84 bars
    '4h':  {'bars_per_day': 6,   'limit': 262,  'expiry': 21},   # 7d=42 bars
    '6h':  {'bars_per_day': 4,   'limit': 248,  'expiry': 14},   # 7d=28 bars
    '12h': {'bars_per_day': 2,   'limit': 234,  'expiry': 7},    # 7d=14 bars
    '1d':  {'bars_per_day': 1,   'limit': 227,  'expiry': 4},    # 7d=7 bars
}

MIN_WARMUP   = 220
BATCH_SIZE   = 12      # parallel fetches
REQUEST_DELAY= 0.08    # seconds between batches
MIN_SIGNALS_TO_SHOW = 1

# Stablecoins and pegged tokens to exclude
EXCLUDED = {
    'USDCUSDT','TUSDUSDT','BUSDUSDT','USDPUSDT','SUSDUSDT','DAIUSDT',
    'FDUSDUSDT','EURUSDT','GBPUSDT','PAXGUSDT','XAUTUSDT','PYUSDUSDT',
    'RLUSDUSDT','USD1USDT','UUSDT','XUSDUSDT','EURIUSDT','BRLLUSDT',
    'AUDUSDT','BIGTIMEUSDT',
}

# ANSI colours
G  = '\033[92m'; R  = '\033[91m'; Y  = '\033[93m'
C  = '\033[96m'; B  = '\033[1m';  GR = '\033[90m'
O  = '\033[38;5;214m'; X = '\033[0m'

def wc(v):
    if v >= 65: return G+B
    if v >= 55: return G
    if v >= 45: return Y
    if v >= 35: return O
    return R

def rc(v):
    if v >= 10: return G+B
    if v >= 0:  return G
    if v >= -5: return Y
    return R

def bar(pct, w=18):
    f = int(round(min(pct, 100) / 100 * w))
    return '█'*f + '░'*(w-f)

def sep(c='─', w=80): return c * w

# ── Fetch pairs ────────────────────────────────────────────────────────────────

async def fetch_all_usdt_pairs(session: aiohttp.ClientSession) -> List[str]:
    """Fetch ALL active USDT spot pairs from Binance, sorted by 24h volume."""
    try:
        async with session.get(f'{BINANCE_REST}/ticker/24hr',
                               timeout=aiohttp.ClientTimeout(total=20)) as r:
            data = await r.json()

        pairs = [
            d for d in data
            if d['symbol'].endswith('USDT')
            and d['symbol'] not in EXCLUDED
            and float(d.get('quoteVolume', 0)) > 100_000   # min $100k daily vol
        ]
        pairs.sort(key=lambda x: float(x['quoteVolume']), reverse=True)
        symbols = [d['symbol'] for d in pairs]
        return symbols
    except Exception as e:
        print(f'  ⚠ Pair list fetch error: {e}')
        return []

# ── EMA200 screen ──────────────────────────────────────────────────────────────

def passes_ema200(candles: List[dict]) -> Tuple[bool, str]:
    """Quick EMA200 check using already-fetched 1h candles."""
    if len(candles) < 205:
        return False, 'insufficient data'
    closes = np.array([c['close'] for c in candles], dtype=np.float64)
    ema200 = talib.EMA(closes, timeperiod=200)
    last_c = closes[-1]
    last_e = ema200[-1]
    if np.isnan(last_e) or last_e <= 0:
        return False, 'EMA NaN'
    pct = (last_c - last_e) / last_e * 100
    if last_c < last_e * 0.98:
        return False, f'below EMA200 ({pct:+.1f}%)'
    # Slope check
    e20ago = ema200[-21] if len(ema200) > 21 else ema200[0]
    slope  = (last_e - e20ago) / e20ago * 100 if not np.isnan(e20ago) and e20ago > 0 else 0
    if slope < -0.5:
        return False, f'EMA200 declining ({slope:.2f}%)'
    return True, f'{pct:+.1f}%'

# ── Candle fetch ───────────────────────────────────────────────────────────────

async def fetch_candles(session, pair, tf, limit) -> List[dict]:
    url = f'{BINANCE_REST}/klines?symbol={pair}&interval={tf}&limit={limit}'
    try:
        async with session.get(url, timeout=aiohttp.ClientTimeout(total=12)) as r:
            if r.status != 200: return []
            data = await r.json()
        return [{
            'time':   int(c[0]) // 1000,
            'open':   float(c[1]),
            'high':   float(c[2]),
            'low':    float(c[3]),
            'close':  float(c[4]),
            'volume': float(c[5]),
        } for c in data]
    except: return []

# ── Trailing stop outcome ──────────────────────────────────────────────────────

def check_outcome(sig: dict, future: List[dict], expiry: int) -> dict:
    entry   = sig['entry']
    tp      = sig['takeProfit']
    sl_orig = sig['stopLoss']
    sl_dist = abs(entry - sl_orig)
    if sl_dist == 0:
        return {'status': 'INVALID', 'rr': 0.0, 'bars': 0, 'trail': False}

    trail_gap      = TRAIL_DISTANCE_R * sl_dist
    activate_price = entry + TRAIL_ACTIVATE_R * sl_dist
    trail_active   = False
    trailing_sl    = sl_orig
    peak           = entry

    for idx, c in enumerate(future[:expiry]):
        if c['high'] > peak:
            peak = c['high']
        if not trail_active and peak >= activate_price:
            trail_active = True
        if trail_active:
            new_sl = peak - trail_gap
            if new_sl > trailing_sl:
                trailing_sl = new_sl

        eff_sl  = max(trailing_sl, sl_orig)
        tp_hit  = c['high'] >= tp
        sl_hit  = c['low']  <= eff_sl

        if tp_hit and sl_hit:
            tp_first = c['open'] >= tp
            if tp_first:
                return {'status':'WIN',  'rr':round(abs(tp-entry)/sl_dist,2),  'bars':idx+1,'trail':False}
            rr = (eff_sl - entry) / sl_dist
            return {'status':'WIN' if rr>0 else 'LOSS', 'rr':round(rr,2), 'bars':idx+1,'trail':trail_active}
        if tp_hit:
            return {'status':'WIN',  'rr':round(abs(tp-entry)/sl_dist,2),  'bars':idx+1,'trail':False}
        if sl_hit:
            rr = (eff_sl - entry) / sl_dist
            return {'status':'WIN' if rr>0 else 'LOSS', 'rr':round(rr,2), 'bars':idx+1,'trail':trail_active}

    # Expired — lock in trailing SL if above entry
    if trail_active and trailing_sl > entry:
        rr = (trailing_sl - entry) / sl_dist
        return {'status':'WIN', 'rr':round(rr,2), 'bars':expiry, 'trail':True}
    return {'status':'EXPIRED', 'rr':0.0, 'bars':expiry, 'trail':False}

# ── Statistics ─────────────────────────────────────────────────────────────────

def calc_stats(results: List[dict]) -> dict:
    if not results:
        return dict(total=0,resolved=0,wins=0,losses=0,expired=0,
                    wr=0,ev=0,pf=0,total_r=0,max_dd=0,
                    avg_rr_w=0,avg_bars=0,avg_conf=0,trail_wins=0,
                    by_tf={},by_tier={},by_type={},by_pair={})

    res   = [r for r in results if r['o']['status'] in ('WIN','LOSS')]
    wins  = [r for r in res if r['o']['status']=='WIN']
    loss  = [r for r in res if r['o']['status']=='LOSS']
    exp   = [r for r in results if r['o']['status']=='EXPIRED']
    n     = len(res)
    wr    = round(len(wins)/n*100,1) if n else 0
    r_w   = sum(r['o']['rr'] for r in wins)
    r_l   = abs(sum(r['o']['rr'] for r in loss))
    pf    = round(r_w/r_l,2) if r_l>0 else (99.0 if r_w>0 else 0)
    ev    = round((r_w-r_l)/n,3) if n else 0
    tr    = round(r_w-r_l,2)
    arw   = round(r_w/len(wins),2) if wins else 0
    ab    = round(sum(r['o']['bars'] for r in res)/n,1) if n else 0
    ac    = round(sum(r['s']['confidence'] for r in results)/len(results),1)
    tw    = sum(1 for r in wins if r['o'].get('trail'))

    cum=0; peak=0; max_dd=0
    for r in sorted(results,key=lambda x:x['s']['candleTime']):
        if r['o']['status'] in ('WIN','LOSS'):
            cum+=r['o']['rr']
            if cum>peak: peak=cum
            dd=peak-cum
            if dd>max_dd: max_dd=dd

    def group(fn):
        g = defaultdict(lambda:{'w':0,'l':0,'r':0.0})
        for r in res:
            k=fn(r)
            if r['o']['status']=='WIN': g[k]['w']+=1; g[k]['r']+=r['o']['rr']
            else:                       g[k]['l']+=1; g[k]['r']+=r['o']['rr']
        out={}
        for k,v in g.items():
            t=v['w']+v['l']
            out[k]={'wins':v['w'],'losses':v['l'],
                    'win_rate':round(v['w']/t*100,1) if t else 0,
                    'total_r':round(v['r'],2)}
        return dict(sorted(out.items(),key=lambda x:-x[1]['win_rate']))

    return dict(total=len(results),resolved=n,wins=len(wins),losses=len(loss),
                expired=len(exp),wr=wr,ev=ev,pf=pf,total_r=tr,
                max_dd=round(max_dd,2),avg_rr_w=arw,avg_bars=ab,avg_conf=ac,
                trail_wins=tw,
                by_tf=group(lambda r:r['s']['timeframe']),
                by_tier=group(lambda r:r['s']['tier']),
                by_type=group(lambda r:r['s']['type']),
                by_pair=group(lambda r:r['s']['pair']))

# ── Print report ───────────────────────────────────────────────────────────────

def print_report(st, n_pairs, n_qualified, n_tfs, elapsed, all_results):
    print(f'\n{B}{C}{sep("═")}{X}')
    print(f'{B}{C}  🔬  RSI CONFLUENCE — FULL BACKTEST REPORT{X}')
    print(f'{B}{C}  Strategy: RSI Extreme + Reversal Patterns + FVG + EMA200 + Trailing Stop{X}')
    print(f'{B}{C}  Generated: {datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")}  │  Elapsed: {elapsed:.1f}s{X}')
    print(f'{B}{C}{sep("═")}{X}')

    print(f'\n  Pairs scanned:    {n_pairs} total  →  {n_qualified} passed EMA200')
    print(f'  Timeframes:       {n_tfs} ({", ".join(TIMEFRAMES)})')
    print(f'  Trailing stop:    activates +{TRAIL_ACTIVATE_R}R  │  trails {TRAIL_DISTANCE_R}R below peak')

    print(f'\n{sep()}')
    print(f'  {B}OVERALL RESULTS{X}\n')

    def row(l, v, col=''):
        print(f'  {l:<32}  {col}{v}{X}')

    row('Total signals',         st['total'])
    row('Resolved (W+L)',         st['resolved'])
    row('Wins ✅',                st['wins'],    G+B)
    row('Losses ❌',              st['losses'],  R)
    row('Expired ⏳',             st['expired'], GR)
    row('Trail stop saves',       st['trail_wins'], C)
    print()
    row('Win Rate',   f"{st['wr']}%  {bar(st['wr'])}", wc(st['wr']))
    row('Avg R:R on wins',        f"1:{st['avg_rr_w']}", G)
    row('Profit Factor',          st['pf'],             G+B if st['pf']>=1.5 else G if st['pf']>=1 else Y if st['pf']>=0.8 else R)
    row('Expectancy / trade',     f"{st['ev']:+.3f} R",  G+B if st['ev']>=0.3 else G if st['ev']>=0 else Y if st['ev']>=-0.1 else R)
    row('Total R accumulated',    f"{st['total_r']:+.2f} R", rc(st['total_r']))
    row('Max Drawdown',           f"-{st['max_dd']:.2f} R", R)
    row('Avg bars to resolve',    st['avg_bars'])
    row('Avg signal confidence',  f"{st['avg_conf']}%", C)

    # Verdict
    ev, wr, pf = st['ev'], st['wr'], st['pf']
    print()
    if ev >= 0.3 and wr >= 60 and pf >= 1.5:
        v = f'{G}{B}🏆 HIGHLY PROFITABLE — Strong proven edge!{X}'
    elif ev >= 0.15 and wr >= 50 and pf >= 1.2:
        v = f'{G}✅ PROFITABLE — Positive expectancy confirmed{X}'
    elif ev >= 0.05 and pf >= 1.0:
        v = f'{Y}🟡 MARGINAL EDGE — Small but real{X}'
    elif ev >= 0.0:
        v = f'{Y}⚠️  NEAR BREAKEVEN{X}'
    else:
        v = f'{R}❌ UNPROFITABLE — Needs review{X}'
    print(f'  Verdict: {v}')

    # ── By Timeframe ────────────────────────────────────────────────────────────
    print(f'\n{sep()}')
    print(f'  {B}{"BY TIMEFRAME":<14} {"W":>5} {"L":>5} {"WR%":>7} {"Total R":>10}{X}')
    print(sep())
    for tf in TIMEFRAMES:
        v = st['by_tf'].get(tf)
        if not v: continue
        wrc = wc(v['win_rate']); rrc = rc(v['total_r'])
        print(f'  {B}{tf:<14}{X} {v["wins"]:>5} {v["losses"]:>5} '
              f'{wrc}{v["win_rate"]:>6.1f}%{X}  '
              f'{rrc}{v["total_r"]:>+9.2f}R{X}  {wrc}{bar(v["win_rate"],14)}{X}')

    # ── By Direction ────────────────────────────────────────────────────────────
    print(f'\n{sep()}')
    print(f'  {B}{"BY DIRECTION":<14} {"W":>5} {"L":>5} {"WR%":>7} {"Total R":>10}{X}')
    print(sep())
    for k, v in st['by_type'].items():
        wrc = wc(v['win_rate']); rrc = rc(v['total_r'])
        print(f'  {B}{k:<14}{X} {v["wins"]:>5} {v["losses"]:>5} '
              f'{wrc}{v["win_rate"]:>6.1f}%{X}  '
              f'{rrc}{v["total_r"]:>+9.2f}R{X}  {wrc}{bar(v["win_rate"],14)}{X}')

    # ── By Tier ─────────────────────────────────────────────────────────────────
    print(f'\n{sep()}')
    print(f'  {B}{"BY TIER":<14} {"W":>5} {"L":>5} {"WR%":>7} {"Total R":>10}{X}')
    print(sep())
    for k, v in st['by_tier'].items():
        wrc = wc(v['win_rate']); rrc = rc(v['total_r'])
        print(f'  {B}{k:<14}{X} {v["wins"]:>5} {v["losses"]:>5} '
              f'{wrc}{v["win_rate"]:>6.1f}%{X}  '
              f'{rrc}{v["total_r"]:>+9.2f}R{X}  {wrc}{bar(v["win_rate"],14)}{X}')

    # ── Top 20 pairs by win rate (≥3 resolved) ──────────────────────────────────
    top = {k:v for k,v in st['by_pair'].items() if v['wins']+v['losses']>=3}
    top = dict(sorted(top.items(), key=lambda x:-x[1]['win_rate'])[:20])
    if top:
        print(f'\n{sep()}')
        print(f'  {B}TOP 20 PAIRS (≥3 resolved):{X}')
        print(f'  {B}{"Pair":<16} {"W":>4} {"L":>4} {"WR%":>7} {"Total R":>9}{X}')
        print(sep())
        for k, v in top.items():
            wrc = wc(v['win_rate']); rrc = rc(v['total_r'])
            sym = k.replace('USDT','')
            print(f'  {B}{sym:<16}{X} {v["wins"]:>4} {v["losses"]:>4} '
                  f'{wrc}{v["win_rate"]:>6.1f}%{X}  '
                  f'{rrc}{v["total_r"]:>+8.2f}R{X}  {wrc}{bar(v["win_rate"],12)}{X}')

    # ── Bottom 10 pairs ─────────────────────────────────────────────────────────
    bot = {k:v for k,v in st['by_pair'].items() if v['wins']+v['losses']>=3}
    bot = dict(sorted(bot.items(), key=lambda x:x[1]['win_rate'])[:10])
    if bot:
        print(f'\n{sep()}')
        print(f'  {B}{R}WORST 10 PAIRS (≥3 resolved — consider blacklisting):{X}')
        print(f'  {B}{"Pair":<16} {"W":>4} {"L":>4} {"WR%":>7} {"Total R":>9}{X}')
        print(sep())
        for k, v in bot.items():
            sym = k.replace('USDT','')
            print(f'  {R}{sym:<16}{X} {v["wins"]:>4} {v["losses"]:>4} '
                  f'{R}{v["win_rate"]:>6.1f}%{X}  '
                  f'{R}{v["total_r"]:>+8.2f}R{X}  {R}{bar(v["win_rate"],12)}{X}')

    # ── Best individual signals ──────────────────────────────────────────────────
    won = sorted([r for r in all_results if r['o']['status']=='WIN'],
                 key=lambda x:-x['o']['rr'])
    if won:
        print(f'\n{sep()}')
        print(f'  {B}{G}🎯 TOP 10 WINNING SIGNALS:{X}')
        print(f'\n  {B}{"Pair":<12} {"TF":<5} {"Tier":<8} {"Conf":>4}  {"R:R":>6}  {"Bars":>5}  Patterns{X}')
        print(sep())
        for r in won[:10]:
            s = r['s']
            pats = ', '.join(s['indicators'].get('patterns',[])[:2]) or '—'
            fvg  = ' +FVG' if s['indicators'].get('fvg') else ''
            trail= ' 🎯trail' if r['o'].get('trail') else ''
            print(f'  {B}{s["pair"]:<12}{X} {s["timeframe"]:<5} '
                  f'{C}{s["tier"]:<8}{X} {s["confidence"]:>3}%  '
                  f'{G}1:{r["o"]["rr"]:>4.2f}{X}  '
                  f'{r["o"]["bars"]:>5}  '
                  f'{G}{pats}{fvg}{trail}{X}')

    # ── Best timeframe per pair table ────────────────────────────────────────────
    print(f'\n{sep()}')
    print(f'  {B}BEST TIMEFRAME PER PAIR (top 15 by total R):{X}')
    print(f'  {B}{"Pair":<14} {"Best TF":<8} {"WR%":>7} {"Total R":>9}{X}')
    print(sep())

    pair_tf: Dict[str, Dict] = defaultdict(dict)
    for r in all_results:
        if r['o']['status'] not in ('WIN','LOSS'): continue
        pair = r['s']['pair']
        tf   = r['s']['timeframe']
        if tf not in pair_tf[pair]:
            pair_tf[pair][tf] = {'w':0,'l':0,'r':0.0}
        if r['o']['status']=='WIN':
            pair_tf[pair][tf]['w']+=1; pair_tf[pair][tf]['r']+=r['o']['rr']
        else:
            pair_tf[pair][tf]['l']+=1; pair_tf[pair][tf]['r']+=r['o']['rr']

    best_tf_rows = []
    for pair, tfs in pair_tf.items():
        for tf, v in tfs.items():
            t = v['w']+v['l']
            if t < 2: continue
            wr_v = round(v['w']/t*100,1)
            best_tf_rows.append((pair, tf, wr_v, round(v['r'],2)))

    best_tf_rows.sort(key=lambda x:-x[3])
    for pair, tf, wr_v, total_r in best_tf_rows[:15]:
        wrc = wc(wr_v); rrc = rc(total_r)
        sym = pair.replace('USDT','')
        print(f'  {B}{sym:<14}{X} {tf:<8} {wrc}{wr_v:>6.1f}%{X}  {rrc}{total_r:>+8.2f}R{X}')

    print(f'\n{B}{C}{sep("═")}{X}\n')

# ── Main ───────────────────────────────────────────────────────────────────────

async def run():
    start = time.time()
    all_results: List[dict] = []

    print(f'\n{B}{C}{sep("═")}{X}')
    print(f'{B}{C}  🔬  FULL 7-DAY BACKTEST  |  180+ PAIRS  |  8 TIMEFRAMES{X}')
    print(f'{B}{C}  RSI Confluence + EMA200 + Trailing Stop{X}')
    print(f'{B}{C}{sep("═")}{X}\n')

    async with aiohttp.ClientSession() as session:

        # ── Step 1: Get all pairs ────────────────────────────────────────────
        print(f'  {C}[1/4] Fetching all USDT pairs...{X}')
        all_pairs = await fetch_all_usdt_pairs(session)
        print(f'  {G}Found {len(all_pairs)} USDT pairs{X}\n')

        # ── Step 2: EMA200 screen using 1h candles ───────────────────────────
        print(f'  {C}[2/4] EMA200 screening {len(all_pairs)} pairs...{X}')
        qualified: List[str] = []
        failed: List[str]    = []

        # Fetch 1h candles for screening in batches
        screen_tasks = [(p, '1h', 250) for p in all_pairs]
        screen_results: Dict[str, List[dict]] = {}

        for bi in range(0, len(screen_tasks), BATCH_SIZE):
            batch = screen_tasks[bi:bi+BATCH_SIZE]
            coros = [fetch_candles(session, p, tf, lim) for p,tf,lim in batch]
            res   = await asyncio.gather(*coros, return_exceptions=True)
            for (pair,_,_), candles in zip(batch, res):
                if isinstance(candles, list) and len(candles) >= 205:
                    screen_results[pair] = candles
            await asyncio.sleep(REQUEST_DELAY)

        for pair in all_pairs:
            candles = screen_results.get(pair, [])
            ok, detail = passes_ema200(candles)
            if ok:
                qualified.append(pair)
            else:
                failed.append(pair)

        print(f'  {G}✅ {len(qualified)} pairs ABOVE EMA200{X}')
        print(f'  {R}✗  {len(failed)} pairs below/declining EMA200{X}')
        print(f'  Sample qualified: {[p.replace("USDT","") for p in qualified[:10]]}...\n')

        # ── Step 3: Fetch signal-TF candles for all qualified pairs ──────────
        print(f'  {C}[3/4] Fetching {len(TIMEFRAMES)} TF candles for {len(qualified)} pairs...{X}')

        candle_store: Dict[str, Dict[str, List[dict]]] = {}

        # For 1h we already have screen candles — extend to 400 bars
        tasks_needed = []
        for pair in qualified:
            for tf in TIMEFRAMES:
                if tf == '1h' and pair in screen_results and len(screen_results[pair]) >= TF_CONFIG['1h']['limit']:
                    # Reuse screen candles if enough
                    candle_store.setdefault(pair, {})['1h'] = screen_results[pair]
                else:
                    tasks_needed.append((pair, tf, TF_CONFIG[tf]['limit']))

        total_tasks = len(tasks_needed)
        done = 0
        print(f'  Fetching {total_tasks} candle streams...', end='', flush=True)

        for bi in range(0, total_tasks, BATCH_SIZE):
            batch = tasks_needed[bi:bi+BATCH_SIZE]
            coros = [fetch_candles(session, p, tf, lim) for p,tf,lim in batch]
            res   = await asyncio.gather(*coros, return_exceptions=True)
            for (pair,tf,_), candles in zip(batch, res):
                if isinstance(candles, list) and len(candles) >= MIN_WARMUP:
                    candle_store.setdefault(pair, {})[tf] = candles
            done += len(batch)
            pct = done / total_tasks * 100
            print(f'\r  Fetching {total_tasks} streams... {done}/{total_tasks} ({pct:.0f}%)', end='', flush=True)
            await asyncio.sleep(REQUEST_DELAY)

        print(f'\r  {G}✅ Candle data ready — {sum(len(v) for v in candle_store.values())} streams loaded{X}\n')

        # ── Step 4: Scan signals ─────────────────────────────────────────────
        print(f'  {C}[4/4] Scanning signals (7-day window, trailing stop)...{X}')
        print(f'  {sep()}')
        print(f'  {B}{"Pair":<14} {"TF":<5} {"Sigs":>5}  {"W":>4} {"L":>4} {"Exp":>4}  {"WR%":>7}  {"EV/t":>8}  {"Total R":>9}{X}')
        print(f'  {sep()}')

        stream_count = 0

        for pair in qualified:
            pair_printed = False
            for tf in TIMEFRAMES:
                candles = candle_store.get(pair, {}).get(tf, [])
                if len(candles) < MIN_WARMUP + 5:
                    continue

                cfg        = TF_CONFIG[tf]
                total_len  = len(candles)
                bars_7d    = cfg['bars_per_day'] * 7
                scan_start = max(MIN_WARMUP, total_len - bars_7d)

                seen    = set()
                results = []

                for idx in range(scan_start, total_len - 2):
                    window = candles[:idx+1]
                    try:
                        sigs = compute_signals(window, pair, tf)
                    except Exception:
                        continue
                    for sig in sigs:
                        k = f"{sig['candleTime']}_{sig['type']}"
                        if k in seen: continue
                        seen.add(k)
                        oc = check_outcome(sig, candles[idx+1:], cfg['expiry'])
                        results.append({'s': sig, 'o': oc})
                        all_results.append({'s': sig, 'o': oc})

                if not results:
                    continue

                stream_count += 1
                res  = [r for r in results if r['o']['status'] in ('WIN','LOSS')]
                wins = [r for r in res if r['o']['status']=='WIN']
                los  = [r for r in res if r['o']['status']=='LOSS']
                exp  = [r for r in results if r['o']['status']=='EXPIRED']
                n    = len(res)
                wr_v = round(len(wins)/n*100,1) if n else 0
                r_w  = sum(r['o']['rr'] for r in wins)
                r_l  = abs(sum(r['o']['rr'] for r in los))
                ev_v = round((r_w-r_l)/n,3) if n else 0
                tr_v = round(r_w-r_l,2)

                sym = pair.replace('USDT','')
                print(f'  {B}{sym:<14}{X} {tf:<5} '
                      f'{len(results):>5}  '
                      f'{G}{len(wins):>4}{X} '
                      f'{R}{len(los):>4}{X} '
                      f'{GR}{len(exp):>4}{X}  '
                      f'{wc(wr_v)}{wr_v:>6.1f}%{X}  '
                      f'{G if ev_v>=0 else R}{ev_v:>+7.3f}R{X}  '
                      f'{rc(tr_v)}{tr_v:>+8.2f}R{X}')

    elapsed = time.time() - start

    # ── Stats + Report ─────────────────────────────────────────────────────────
    st = calc_stats(all_results)
    print()
    print_report(st, len(all_pairs), len(qualified), len(TIMEFRAMES), elapsed, all_results)

    # ── Save ───────────────────────────────────────────────────────────────────
    save = {
        'generated':       datetime.now(timezone.utc).isoformat(),
        'total_pairs':     len(all_pairs),
        'qualified_pairs': len(qualified),
        'qualified_list':  qualified,
        'failed_list':     failed,
        'timeframes':      TIMEFRAMES,
        'window':          '7 days',
        'elapsed_s':       round(elapsed, 1),
        'trail_activate_r':TRAIL_ACTIVATE_R,
        'trail_distance_r':TRAIL_DISTANCE_R,
        'stats': {k:v for k,v in st.items() if k not in ('by_pair',)},
        'by_pair': st['by_pair'],
        'signals': [
            {
                'pair':     r['s']['pair'],
                'tf':       r['s']['timeframe'],
                'tier':     r['s']['tier'],
                'conf':     r['s']['confidence'],
                'entry':    r['s']['entry'],
                'sl':       r['s']['stopLoss'],
                'tp':       r['s']['takeProfit'],
                'rr':       r['s']['riskReward'],
                'patterns': r['s']['indicators'].get('patterns',[]),
                'fvg':      bool(r['s']['indicators'].get('fvg')),
                'outcome':  r['o']['status'],
                'rr_achieved': r['o']['rr'],
                'bars':     r['o']['bars'],
                'trail':    r['o'].get('trail', False),
            }
            for r in all_results
        ],
    }

    out_path = os.path.join(os.path.dirname(__file__), 'backtest_full_results.json')
    with open(out_path, 'w') as f:
        json.dump(save, f, indent=2)

    print(f'  {GR}📁 Full results → backtest_full_results.json{X}')
    print(f'  {GR}📊 {len(all_results)} signals | {stream_count} streams with signals{X}\n')


if __name__ == '__main__':
    asyncio.run(run())
