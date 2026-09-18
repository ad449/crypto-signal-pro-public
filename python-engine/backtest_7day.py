#!/usr/bin/env python3
"""
backtest_7day.py — RSI Confluence LONG-ONLY  |  7-Day Focused Backtest
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Tests 8 high-volume pairs across 1h + 4h over the last 7 days.
Uses 15m for granular scanning, 1h + 4h for signal generation.
LONG signals only.
"""

import asyncio, aiohttp, json, os, sys, time
from datetime import datetime, timezone
from typing import List, Dict
import numpy as np

sys.path.insert(0, os.path.dirname(__file__))
from strategy_rsi_confluence import compute_signals

BINANCE_REST = 'https://api.binance.com/api/v3'

# ── 8 high-volume liquid pairs ─────────────────────────────────────────────────
PAIRS = [
    'BTCUSDT',   # #1 by volume
    'ETHUSDT',   # #2
    'SOLUSDT',   # #3
    'XRPUSDT',   # #4
    'BNBUSDT',   # #5
    'DOGEUSDT',  # high volatility, good for RSI extremes
    'ADAUSDT',   # showed +141R in last test
    'LINKUSDT',  # solid alt
]

# Timeframes: 1h gives ~168 bars in 7 days (good volume of signals)
#             4h gives ~42 bars in 7 days
TIMEFRAMES = ['1h', '4h']

TF_CONFIG = {
    '1h': {
        'limit':  400,  # fetch 400 candles (~17 days) for warmup + 7-day test
        'expiry': 48,   # signal expires after 48 bars (2 days) if not resolved
        'warmup': 220,  # candles needed to warm up indicators
        'test_bars': 168,  # last 168 bars = 7 days of 1h candles
    },
    '4h': {
        'limit':  300,  # fetch 300 candles (~50 days) for warmup + 7-day test
        'expiry': 21,   # signal expires after 21 bars (~3.5 days)
        'warmup': 220,
        'test_bars': 42,   # last 42 bars = 7 days of 4h candles
    },
}

MIN_RR = 2.0

# ── Fetch ──────────────────────────────────────────────────────────────────────

async def fetch(session, pair, tf, limit):
    url = f'{BINANCE_REST}/klines?symbol={pair}&interval={tf}&limit={limit}'
    try:
        async with session.get(url, timeout=aiohttp.ClientTimeout(total=12)) as r:
            if r.status != 200: return []
            data = await r.json()
        return [{'time':int(c[0])//1000,'open':float(c[1]),'high':float(c[2]),
                 'low':float(c[3]),'close':float(c[4]),'volume':float(c[5])} for c in data]
    except: return []

# ── Trailing Stop Parameters ───────────────────────────────────────────────────
#
# How it works (LONG signal example):
#   Entry = 100, SL = 98  →  sl_dist = 2
#
#   TRAIL_ACTIVATE_R = 0.5  → trailing kicks in once price reaches 100 + (0.5×2) = 101
#   TRAIL_DISTANCE_R = 0.35 → trail SL sits 0.35×2 = 0.7 below the running peak
#
#   If price peaks at 104:  trailing SL = 104 - 0.7 = 103.3  →  locked +1.65R
#   If price then drops and hits 103.3 → exit at +1.65R instead of -1R
#
TRAIL_ACTIVATE_R  = 0.5    # activate after this many R move in our favour
TRAIL_DISTANCE_R  = 0.35   # trail this many R below the running high

# ── Outcome ────────────────────────────────────────────────────────────────────

def outcome(sig, future, expiry):
    entry   = sig['entry']
    tp      = sig['takeProfit']
    sl_orig = sig['stopLoss']
    sl_dist = abs(entry - sl_orig)

    if sl_dist == 0:
        return {'status': 'INVALID', 'rr': 0.0, 'bars': 0, 'trailing': False}

    # Trailing state
    trailing_active = False
    trailing_sl     = sl_orig
    peak_price      = entry

    activate_price  = entry + TRAIL_ACTIVATE_R * sl_dist
    trail_gap       = TRAIL_DISTANCE_R * sl_dist

    for idx, c in enumerate(future[:expiry]):

        # Track highest price seen
        if c['high'] > peak_price:
            peak_price = c['high']

        # Activate trailing stop once price moves enough in our favour
        if not trailing_active and peak_price >= activate_price:
            trailing_active = True

        # Move trail SL up to track the peak (never moves down)
        if trailing_active:
            new_trail = peak_price - trail_gap
            if new_trail > trailing_sl:
                trailing_sl = new_trail

        # Effective SL is the higher of original SL and trailing SL
        effective_sl = max(trailing_sl, sl_orig)

        tp_hit = c['high'] >= tp
        sl_hit = c['low']  <= effective_sl

        if tp_hit and sl_hit:
            # Same candle — use open to decide which hit first
            tp_first = c['open'] >= tp
            if tp_first:
                rr = abs(tp - entry) / sl_dist
                return {'status': 'WIN', 'rr': round(rr, 2), 'bars': idx+1,
                        'trailing': False, 'exit': tp}
            else:
                rr = (effective_sl - entry) / sl_dist
                status = 'WIN' if rr > 0 else 'LOSS'
                return {'status': status, 'rr': round(rr, 2), 'bars': idx+1,
                        'trailing': trailing_active, 'exit': effective_sl}

        if tp_hit:
            rr = abs(tp - entry) / sl_dist
            return {'status': 'WIN', 'rr': round(rr, 2), 'bars': idx+1,
                    'trailing': False, 'exit': tp}

        if sl_hit:
            rr = (effective_sl - entry) / sl_dist  # positive = profit locked
            if rr > 0:
                return {'status': 'WIN',  'rr': round(rr, 2),  'bars': idx+1,
                        'trailing': trailing_active, 'exit': effective_sl}
            elif rr == 0:
                return {'status': 'WIN',  'rr': 0.01, 'bars': idx+1,
                        'trailing': trailing_active, 'exit': effective_sl}
            else:
                return {'status': 'LOSS', 'rr': round(rr, 2), 'bars': idx+1,
                        'trailing': trailing_active, 'exit': effective_sl}

    # Expired — if trailing was active and SL is above entry, exit as a win
    if trailing_active and trailing_sl > entry:
        rr = (trailing_sl - entry) / sl_dist
        return {'status': 'WIN', 'rr': round(rr, 2), 'bars': expiry,
                'trailing': True, 'exit': trailing_sl}

    return {'status': 'EXPIRED', 'rr': 0.0, 'bars': expiry, 'trailing': False}

# ── Colour helpers ─────────────────────────────────────────────────────────────

G  = '\033[92m'   # green
R  = '\033[91m'   # red
Y  = '\033[93m'   # yellow
C  = '\033[96m'   # cyan
B  = '\033[1m'    # bold
GR = '\033[90m'   # grey
X  = '\033[0m'    # reset
O  = '\033[38;5;214m'  # orange

def wr_col(wr):
    if wr >= 55: return G+B
    if wr >= 45: return G
    if wr >= 35: return Y
    return R

def ev_col(ev):
    if ev >= 0.3: return G+B
    if ev >= 0.0: return G
    if ev >= -0.1: return Y
    return R

def pf_col(pf):
    if pf >= 1.5: return G+B
    if pf >= 1.0: return G
    if pf >= 0.8: return Y
    return R

# ── Stats ──────────────────────────────────────────────────────────────────────

def stats(results):
    if not results:
        return dict(total=0, resolved=0, wins=0, losses=0, expired=0,
                    wr=0, ev=0, pf=0, total_r=0, max_dd=0,
                    avg_rr_w=0, avg_bars=0, avg_conf=0)
    res  = [r for r in results if r['o']['status'] in ('WIN','LOSS')]
    wins = [r for r in res if r['o']['status']=='WIN']
    loss = [r for r in res if r['o']['status']=='LOSS']
    exp  = [r for r in results if r['o']['status']=='EXPIRED']
    n    = len(res)
    wr   = round(len(wins)/n*100,1) if n else 0
    r_w  = sum(r['o']['rr'] for r in wins)
    r_l  = abs(sum(r['o']['rr'] for r in loss))
    pf   = round(r_w/r_l,2) if r_l>0 else (99.0 if r_w>0 else 0.0)
    ev   = round((r_w-r_l)/n,3) if n else 0
    tr   = round(r_w-r_l,2)
    avg_rr_w = round(r_w/len(wins),2) if wins else 0
    avg_b    = round(sum(r['o']['bars'] for r in res)/n,1) if n else 0
    avg_c    = round(sum(r['s']['confidence'] for r in results)/len(results),1)
    # equity + drawdown
    cum=0; peak=0; max_dd=0
    for r in sorted(results,key=lambda x:x['s']['candleTime']):
        if r['o']['status'] in ('WIN','LOSS'):
            cum+=r['o']['rr']
            if cum>peak: peak=cum
            if peak-cum>max_dd: max_dd=peak-cum

    # Trailing stop stats
    trail_wins  = sum(1 for r in results if r['o'].get('trailing') and r['o']['status']=='WIN')
    trail_saves = sum(1 for r in results if r['o'].get('trailing') and r['o']['status']=='WIN'
                      and r['o']['rr'] < 1.5)   # wins that closed below full TP = saved by trail

    return dict(total=len(results),resolved=n,wins=len(wins),losses=len(loss),
                expired=len(exp),wr=wr,ev=ev,pf=pf,total_r=tr,max_dd=round(max_dd,2),
                avg_rr_w=avg_rr_w,avg_bars=avg_b,avg_conf=avg_c,
                trail_wins=trail_wins, trail_saves=trail_saves)

# ── Main ───────────────────────────────────────────────────────────────────────

async def run():
    t0   = time.time()
    all_results = []

    print(f'\n{B}{C}{"━"*72}{X}')
    print(f'{B}{C}  📊  RSI CONFLUENCE — LONG + EMA200 + TRAILING STOP  │  7-DAY BACKTEST{X}')
    print(f'{B}{C}  Pairs: {", ".join(p.replace("USDT","") for p in PAIRS)}{X}')
    print(f'{B}{C}  Trailing: activates at +{TRAIL_ACTIVATE_R}R, trails {TRAIL_DISTANCE_R}R below peak{X}')
    print(f'{B}{C}{"━"*72}{X}\n')

    async with aiohttp.ClientSession() as session:

        # Fetch all data
        print(f'  {C}Fetching candle data...{X}')
        candle_cache = {}
        for pair in PAIRS:
            candle_cache[pair] = {}
            for tf in TIMEFRAMES:
                cfg = TF_CONFIG[tf]
                c   = await fetch(session, pair, tf, cfg['limit'])
                candle_cache[pair][tf] = c
                await asyncio.sleep(0.08)

        print(f'  {G}Data loaded. Scanning signals...{X}\n')
        print(f'  {"─"*72}')
        print(f'  {B}{"Pair":<12} {"TF":<5} {"Signals":>8}  {"W":>5} {"L":>5} {"Exp":>5}  '
              f'{"WR%":>7}  {"AvgRR":>7}  {"EV/t":>8}  {"Total R":>9}{X}')
        print(f'  {"─"*72}')

        per_pair_stats = {}

        for pair in PAIRS:
            per_pair_stats[pair] = {}
            for tf in TIMEFRAMES:
                cfg     = TF_CONFIG[tf]
                candles = candle_cache[pair].get(tf, [])
                if len(candles) < cfg['warmup'] + 10:
                    print(f'  {GR}{pair:<12} {tf:<5} — insufficient data{X}')
                    continue

                # Only scan the LAST test_bars candles (= 7 days)
                total_len  = len(candles)
                scan_start = max(cfg['warmup'], total_len - cfg['test_bars'])

                results = []
                seen    = set()

                for idx in range(scan_start, total_len - 3):
                    window = candles[:idx + 1]
                    try:
                        sigs = compute_signals(window, pair, tf)
                    except Exception as e:
                        continue
                    for sig in sigs:
                        k = f"{sig['candleTime']}_{sig['type']}"
                        if k in seen: continue
                        seen.add(k)
                        future  = candles[idx + 1:]
                        oc      = outcome(sig, future, cfg['expiry'])
                        results.append({'s': sig, 'o': oc})
                        all_results.append({'s': sig, 'o': oc})

                if not results:
                    print(f'  {GR}{pair:<12} {tf:<5} {"0":>8}  {"—":>5} {"—":>5} {"—":>5}  '
                          f'{"—":>7}  {"—":>7}  {"—":>8}  {"—":>9}{X}')
                    continue

                st = stats(results)
                per_pair_stats[pair][tf] = st

                wrc = wr_col(st['wr'])
                evc = ev_col(st['ev'])
                pfc = pf_col(st['pf'])
                rrc = G if st['total_r'] >= 0 else R

                print(f'  {B}{pair:<12}{X} {tf:<5} '
                      f'{st["total"]:>8}  '
                      f'{G}{st["wins"]:>5}{X} '
                      f'{R}{st["losses"]:>5}{X} '
                      f'{GR}{st["expired"]:>5}{X}  '
                      f'{wrc}{st["wr"]:>6.1f}%{X}  '
                      f'{G}1:{st["avg_rr_w"]:>4.2f}{X}  '
                      f'{evc}{st["ev"]:>+7.3f}R{X}  '
                      f'{rrc}{st["total_r"]:>+8.2f}R{X}')

        elapsed = time.time() - t0

        # ── OVERALL RESULTS ────────────────────────────────────────────────────
        st = stats(all_results)

        print(f'\n  {"─"*72}')
        print(f'\n{B}{C}  📊  OVERALL 7-DAY RESULTS — {len(PAIRS)} PAIRS × {len(TIMEFRAMES)} TIMEFRAMES{X}\n')

        def row(label, val, col=''):
            print(f'  {label:<30}  {col}{val}{X}')

        row('Total signals',       st['total'])
        row('Resolved (W+L)',       st['resolved'])
        row('Wins',                 st['wins'],    G+B)
        row('Losses',               st['losses'],  R)
        row('Expired',              st['expired'], GR)
        print()
        row('Win Rate',             f"{st['wr']}%",              wr_col(st['wr']))
        row('Avg R:R on wins',      f"1:{st['avg_rr_w']}",       G)
        row('Profit Factor',        st['pf'],                    pf_col(st['pf']))
        row('Expectancy / trade',   f"{st['ev']:+.3f} R",        ev_col(st['ev']))
        row('Total R accumulated',  f"{st['total_r']:+.2f} R",   G if st['total_r']>=0 else R)
        row('Max Drawdown',         f"-{st['max_dd']:.2f} R",    R)
        row('Avg bars to resolve',  st['avg_bars'])
        row('Avg confidence',       f"{st['avg_conf']}%",        C)
        row('Elapsed time',         f"{elapsed:.1f}s",           GR)
        print()
        row('Trailing stop wins',   st.get('trail_wins', 0),                         C)
        row('Trailing stop saves',  f"~{st.get('trail_saves', 0)} converted to +R",  G)

        # Verdict
        print()
        if st['ev'] >= 0.3 and st['wr'] >= 50 and st['pf'] >= 1.5:
            vrd = f'{G}{B}🏆 HIGHLY PROFITABLE — Strong edge!{X}'
        elif st['ev'] >= 0.15 and st['wr'] >= 42 and st['pf'] >= 1.2:
            vrd = f'{G}✅ PROFITABLE — Positive expectancy confirmed{X}'
        elif st['ev'] >= 0.0:
            vrd = f'{Y}🟡 MARGINAL — Small edge, needs more data{X}'
        elif st['ev'] >= -0.1:
            vrd = f'{Y}⚠️  NEAR BREAKEVEN — Close but not there yet{X}'
        else:
            vrd = f'{R}❌ UNPROFITABLE — Needs tuning{X}'
        print(f'  Strategy Verdict:              {vrd}')

        # ── Per-pair summary ───────────────────────────────────────────────────
        print(f'\n  {"─"*72}')
        print(f'\n  {B}Top performing pairs (by win rate):{X}\n')

        pair_totals = []
        for pair in PAIRS:
            pair_res = [r for r in all_results if r['s']['pair'] == pair]
            if not pair_res: continue
            ps = stats(pair_res)
            if ps['resolved'] < 2: continue
            pair_totals.append((pair, ps))

        pair_totals.sort(key=lambda x: -x[1]['wr'])
        for pair, ps in pair_totals:
            wrc = wr_col(ps['wr'])
            rrc = G if ps['total_r'] >= 0 else R
            bar_len = int(ps['wr'] / 5)
            bar = '█' * bar_len + '░' * (20 - bar_len)
            print(f'  {B}{pair.replace("USDT",""):<8}{X}  '
                  f'{wrc}{ps["wr"]:>5.1f}%{X}  '
                  f'{rrc}{ps["total_r"]:>+7.2f}R{X}  '
                  f'{wrc}{bar}{X}  '
                  f'W:{G}{ps["wins"]}{X} L:{R}{ps["losses"]}{X}')

        # ── Best signals ───────────────────────────────────────────────────────
        won = [r for r in all_results if r['o']['status'] == 'WIN']
        won.sort(key=lambda x: -x['o']['rr'])

        if won:
            print(f'\n  {"─"*72}')
            print(f'\n  {B}{G}🎯 TOP 10 WINNING SIGNALS:{X}\n')
            print(f'  {B}{"Pair":<12} {"TF":<5} {"Tier":<8} {"Conf":>5}  '
                  f'{"Entry":>12}  {"R:R":>6}  {"Bars":>5}  {"Pattern":<35}{X}')
            print(f'  {"─"*72}')
            for r in won[:10]:
                s  = r['s']
                inds = s['indicators']
                pats = ', '.join(inds.get('patterns', [])[:2]) or '—'
                print(f'  {B}{s["pair"]:<12}{X} {s["timeframe"]:<5} '
                      f'{C}{s["tier"]:<8}{X} {s["confidence"]:>4}%  '
                      f'${s["entry"]:>11,.4f}  '
                      f'{G}1:{r["o"]["rr"]:>4.2f}{X}  '
                      f'{r["o"]["bars"]:>5}  '
                      f'{G}{pats:<35}{X}')

        # ── Missed signals (losses with high confidence) ───────────────────────
        missed = [r for r in all_results
                  if r['o']['status']=='LOSS' and r['s']['confidence']>=75]
        missed.sort(key=lambda x: -x['s']['confidence'])

        if missed:
            print(f'\n  {"─"*72}')
            print(f'\n  {B}{R}⚠️  TOP 5 HIGH-CONF LOSSES (for learning):{X}\n')
            for r in missed[:5]:
                s    = r['s']
                inds = s['indicators']
                pats = ', '.join(inds.get('patterns', [])[:2]) or '—'
                print(f'  {R}{s["pair"]:<12}{X} {s["timeframe"]:<5} '
                      f'conf={s["confidence"]}%  RSI={inds["rsi"]:.1f}  '
                      f'Pattern: {pats}')

        print(f'\n{B}{C}{"━"*72}{X}\n')

        # Save
        save = {
            'generated': datetime.now(timezone.utc).isoformat(),
            'pairs': PAIRS, 'timeframes': TIMEFRAMES,
            'window': '7 days', 'elapsed_s': round(elapsed,1),
            'stats': {k:v for k,v in st.items()},
            'signals': [
                {'pair':r['s']['pair'],'tf':r['s']['timeframe'],
                 'type':r['s']['type'],'tier':r['s']['tier'],
                 'conf':r['s']['confidence'],'entry':r['s']['entry'],
                 'sl':r['s']['stopLoss'],'tp':r['s']['takeProfit'],
                 'rr':r['s']['riskReward'],
                 'patterns':r['s']['indicators'].get('patterns',[]),
                 'outcome':r['o']['status'],'rr_achieved':r['o']['rr'],
                 'bars':r['o']['bars']}
                for r in all_results
            ]
        }
        path = os.path.join(os.path.dirname(__file__), 'backtest_7day_results.json')
        with open(path,'w') as f: json.dump(save,f,indent=2)
        print(f'  {GR}Results saved → backtest_7day_results.json{X}\n')


if __name__ == '__main__':
    asyncio.run(run())
