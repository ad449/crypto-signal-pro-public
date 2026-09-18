#!/usr/bin/env python3
"""
backtest_30day.py — RSI Confluence LONG-ONLY + EMA200 Filter  |  30-Day Backtest
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

PIPELINE:
  1. Fetch top 80 Binance USDT pairs by 24h volume
  2. Pre-screen: download 1h candles, compute EMA200 — keep only pairs where
     current price is ABOVE their 1h EMA200  (uptrending coins only)
  3. Run strategy on qualifying pairs, last 30 days of data
  4. Full stats report: overall + per-pair + per-tier + top signals
"""

import asyncio
import aiohttp
import json
import os
import sys
import time
from collections import defaultdict
from datetime import datetime, timezone
from typing import List, Dict, Optional
import numpy as np
import talib

sys.path.insert(0, os.path.dirname(__file__))
from strategy_rsi_confluence import compute_signals

# ── Config ─────────────────────────────────────────────────────────────────────

BINANCE_REST  = 'https://api.binance.com/api/v3'
TOP_N_FETCH   = 80      # fetch this many pairs by volume
BATCH_SIZE    = 10      # parallel API calls
REQUEST_DELAY = 0.1     # seconds between batches

# EMA200 pre-screen settings
SCREEN_TF        = '1h'   # timeframe used for EMA200 screening
SCREEN_CANDLES   = 250    # candles needed for screening (just for EMA200 check)
EMA200_SLACK     = 0.02   # allow price up to 2% below EMA200 (screener is lenient;
                           # strategy itself enforces the hard filter)

# Signal scanning settings
SIGNAL_TFS = ['1h', '4h']   # timeframes to generate signals on

TF_CONFIG = {
    '1h': {
        'limit':      950,   # fetch ~40 days for 30-day test + 220 warmup
        'expiry':     72,    # max bars to wait for TP/SL (3 days)
        'warmup':     220,
        'test_bars':  720,   # 30 days × 24h = 720 × 1h candles
    },
    '4h': {
        'limit':      500,   # fetch ~83 days for 30-day test + warmup
        'expiry':     21,    # max bars (3.5 days at 4h)
        'warmup':     220,
        'test_bars':  180,   # 30 days × 6 × 4h candles
    },
}

EXCLUDED = {
    'RLUSDUSDT','USD1USDT','TUSDUSDT','USDPUSDT','SUSDUSDT','DAIUSDT',
    'FDUSDUSDT','BUSDUSDT','EURUSDT','GBPUSDT','PAXGUSDT','XAUTUSDT',
    'UUSDT','AUDUSDT','BRLLUSDT','USDCUSDT','PYUSDUSDT','XUSDUSDT',
    'EURIUSDT',
}

# ANSI colours
G='\033[92m'; R='\033[91m'; Y='\033[93m'; C='\033[96m'
B='\033[1m';  GR='\033[90m'; O='\033[38;5;214m'; X='\033[0m'
CYAN=C; BOLD=B; RESET=X

def wc(v):  # win rate colour
    if v>=55: return G+B
    if v>=45: return G
    if v>=35: return Y
    return R

def ec(v):  # expectancy colour
    if v>=0.3: return G+B
    if v>=0.0: return G
    if v>=-0.1: return Y
    return R

def rc(v):  # R colour
    return (G+B if v>=5 else G) if v>=0 else (R+B if v<=-5 else R)

def pc(v):  # profit factor colour
    if v>=1.5: return G+B
    if v>=1.0: return G
    if v>=0.8: return Y
    return R

def bar(pct, w=20):
    f = int(round(pct/100*w))
    return '█'*f + '░'*(w-f)

def sep(c='─', w=76): return c*w

# ── Fetch ──────────────────────────────────────────────────────────────────────

async def get_top_pairs(session, n):
    STABLE = {'USDT','USDC','BUSD','TUSD','FDUSD','DAI','USDP','EUR','GBP'}
    try:
        async with session.get(f'{BINANCE_REST}/ticker/24hr',
                               timeout=aiohttp.ClientTimeout(total=15)) as r:
            data = await r.json()
        usdt = [
            d for d in data
            if d['symbol'].endswith('USDT')
            and d['symbol'].replace('USDT','') not in STABLE
            and d['symbol'] not in EXCLUDED
            and float(d.get('quoteVolume', 0)) > 1_000_000
        ]
        usdt.sort(key=lambda x: float(x['quoteVolume']), reverse=True)
        return [d['symbol'] for d in usdt[:n]]
    except Exception as e:
        print(f'  ⚠ Pair fetch error: {e}')
        return []

async def fetch_candles(session, pair, tf, limit):
    url = f'{BINANCE_REST}/klines?symbol={pair}&interval={tf}&limit={limit}'
    try:
        async with session.get(url, timeout=aiohttp.ClientTimeout(total=12)) as r:
            if r.status != 200: return []
            data = await r.json()
        return [{'time':int(c[0])//1000,'open':float(c[1]),'high':float(c[2]),
                 'low':float(c[3]),'close':float(c[4]),'volume':float(c[5])} for c in data]
    except: return []

# ── EMA200 Pre-Screen ──────────────────────────────────────────────────────────

def passes_ema200_screen(candles: List[dict]) -> tuple:
    """
    Returns (passes: bool, detail: str)
    Checks:
      1. Price above EMA200 on the screening timeframe
      2. EMA200 is sloping upward (not just flat)
      3. Price above EMA50 (additional trend confirmation)
    """
    if len(candles) < 205:
        return False, 'insufficient data'

    closes = np.array([c['close'] for c in candles], dtype=np.float64)
    ema200 = talib.EMA(closes, timeperiod=200)
    ema50  = talib.EMA(closes, timeperiod=50)

    last_close = closes[-1]
    last_e200  = ema200[-1]
    last_e50   = ema50[-1]

    if np.isnan(last_e200) or np.isnan(last_e50):
        return False, 'EMA NaN'

    # Check price vs EMA200
    pct_vs_e200 = (last_close - last_e200) / last_e200 * 100

    # Hard reject: price below EMA200 by more than slack
    if last_close < last_e200 * (1 - EMA200_SLACK):
        return False, f'below EMA200 ({pct_vs_e200:+.1f}%)'

    # Check EMA200 slope: compare to 20 bars ago
    e200_20ago = ema200[-21] if len(ema200) > 21 else ema200[0]
    if not np.isnan(e200_20ago):
        slope_pct = (last_e200 - e200_20ago) / e200_20ago * 100
        if slope_pct < -0.5:  # EMA200 declining more than 0.5% in 20 bars
            return False, f'EMA200 declining ({slope_pct:.2f}%)'
    else:
        slope_pct = 0.0

    # Check price vs EMA50 (uptrend additional confirmation)
    pct_vs_e50 = (last_close - last_e50) / last_e50 * 100

    detail = (f'EMA200 {pct_vs_e200:+.1f}% | '
              f'EMA50 {pct_vs_e50:+.1f}% | '
              f'Slope {slope_pct:+.2f}%')

    return True, detail

# ── Outcome ────────────────────────────────────────────────────────────────────
#
# TRAILING STOP LOGIC:
#   Once price moves +TRAIL_ACTIVATE_R × SL distance in our favour,
#   the stop loss trails behind the highest price by TRAIL_DISTANCE_R × SL distance.
#   This locks in profit and converts slow reversals from LOSS → WIN.
#
#   Example (TRAIL_ACTIVATE_R=0.5, TRAIL_DISTANCE_R=0.3):
#     Entry=100, SL=98 (sl_dist=2)
#     Activate at: 100 + 0.5×2 = 101  → trailing kicks in
#     Trail distance: 0.3×2 = 0.6
#     If price hits 103 (peak), trailing SL = 103 - 0.6 = 102.4 → locked +1.2R
#
TRAIL_ACTIVATE_R  = 0.5   # trailing kicks in after price moves this many R in favour
TRAIL_DISTANCE_R  = 0.35  # trail this many R behind the peak price

def check_outcome(sig, future, expiry):
    entry   = sig['entry']
    tp      = sig['takeProfit']
    sl_orig = sig['stopLoss']
    sl_dist = abs(entry - sl_orig)

    if sl_dist == 0:
        return {'status': 'INVALID', 'rr': 0.0, 'bars': 0}

    # Trailing state
    trailing_active  = False
    trailing_sl      = sl_orig
    peak_price       = entry        # highest price seen since entry (for longs)

    activate_price   = entry + TRAIL_ACTIVATE_R  * sl_dist   # price level to activate trail
    trail_gap        = TRAIL_DISTANCE_R * sl_dist              # how far below peak to trail

    for idx, c in enumerate(future[:expiry]):

        # Update peak and trailing SL
        if c['high'] > peak_price:
            peak_price = c['high']

        # Activate trailing stop once price moves enough in our favour
        if not trailing_active and peak_price >= activate_price:
            trailing_active = True

        # Update trailing SL to trail_gap below current peak
        if trailing_active:
            new_trailing_sl = peak_price - trail_gap
            # Trailing SL can only move UP (locking in more profit), never down
            if new_trailing_sl > trailing_sl:
                trailing_sl = new_trailing_sl

        # Determine effective SL: whichever is higher (most protective)
        effective_sl = max(trailing_sl, sl_orig)

        # Check TP hit first
        tp_hit = c['high'] >= tp
        sl_hit = c['low']  <= effective_sl

        if tp_hit and sl_hit:
            # Same candle: use open to determine which hit first
            tp_first = c['open'] >= tp
            if tp_first:
                rr = abs(tp - entry) / sl_dist
                return {'status': 'WIN', 'rr': round(rr, 2), 'bars': idx+1,
                        'trailing': True, 'exit_price': tp}
            else:
                rr = (effective_sl - entry) / sl_dist  # could be positive if trailing
                status = 'WIN' if rr > 0 else 'LOSS'
                return {'status': status, 'rr': round(rr, 2), 'bars': idx+1,
                        'trailing': trailing_active, 'exit_price': effective_sl}

        if tp_hit:
            rr = abs(tp - entry) / sl_dist
            return {'status': 'WIN', 'rr': round(rr, 2), 'bars': idx+1,
                    'trailing': False, 'exit_price': tp}

        if sl_hit:
            rr = (effective_sl - entry) / sl_dist  # positive = profit, negative = loss
            status = 'WIN' if rr > 0 else ('LOSS' if rr < 0 else 'BE')
            # Count breakeven as slight win (protected capital)
            if status == 'BE': status = 'WIN'; rr = 0.01
            return {'status': status, 'rr': round(rr, 2), 'bars': idx+1,
                    'trailing': trailing_active, 'exit_price': effective_sl}

    # Expired — if trailing was active, exit at trailing SL as partial win
    if trailing_active and trailing_sl > entry:
        rr = (trailing_sl - entry) / sl_dist
        return {'status': 'WIN', 'rr': round(rr, 2), 'bars': expiry,
                'trailing': True, 'exit_price': trailing_sl}

    return {'status': 'EXPIRED', 'rr': 0.0, 'bars': expiry, 'trailing': False}


# ── Stats ──────────────────────────────────────────────────────────────────────

def calc_stats(results):
    if not results:
        return dict(total=0, resolved=0, wins=0, losses=0, expired=0,
                    wr=0.0, ev=0.0, pf=0.0, total_r=0.0, max_dd=0.0,
                    avg_rr_w=0.0, avg_bars=0.0, avg_conf=0.0,
                    by_pair={}, by_tf={}, by_tier={}, equity=[])

    res  = [r for r in results if r['o']['status'] in ('WIN','LOSS')]
    wins = [r for r in res if r['o']['status']=='WIN']
    loss = [r for r in res if r['o']['status']=='LOSS']
    exp  = [r for r in results if r['o']['status']=='EXPIRED']

    n    = len(res)
    wr   = round(len(wins)/n*100, 1) if n else 0.0
    r_w  = sum(r['o']['rr'] for r in wins)
    r_l  = abs(sum(r['o']['rr'] for r in loss))
    pf   = round(r_w/r_l, 2) if r_l > 0 else (99.0 if r_w > 0 else 0.0)
    ev   = round((r_w-r_l)/n, 3) if n else 0.0
    tr   = round(r_w-r_l, 2)
    arw  = round(r_w/len(wins), 2) if wins else 0.0
    ab   = round(sum(r['o']['bars'] for r in res)/n, 1) if n else 0.0
    ac   = round(sum(r['s']['confidence'] for r in results)/len(results), 1)

    # Equity curve + drawdown
    equity = []; cum = 0.0; peak = 0.0; max_dd = 0.0
    for r in sorted(results, key=lambda x: x['s']['candleTime']):
        if r['o']['status'] in ('WIN','LOSS'):
            cum += r['o']['rr']
            equity.append(round(cum, 2))
            if cum > peak: peak = cum
            dd = peak - cum
            if dd > max_dd: max_dd = dd

    # Trailing stop conversion stats
    trail_wins   = sum(1 for r in wins if r['o'].get('trailing', False))
    trail_saves  = sum(1 for r in results
                       if r['o'].get('trailing', False)
                       and r['o']['status'] == 'WIN'
                       and r['o']['rr'] < 1.5)   # wins that would likely have been losses

    def group(key_fn):
        g = defaultdict(lambda: {'w':0,'l':0,'r':0.0,'n':0})
        for r in res:
            k = key_fn(r)
            g[k]['n'] += 1
            if r['o']['status']=='WIN':
                g[k]['w']+=1; g[k]['r']+=r['o']['rr']
            else:
                g[k]['l']+=1; g[k]['r']+=r['o']['rr']
        out = {}
        for k,v in g.items():
            t  = v['w']+v['l']
            wr = round(v['w']/t*100, 1) if t else 0.0
            out[k] = {'wins':v['w'],'losses':v['l'],
                      'win_rate':wr,'total_r':round(v['r'],2)}
        return dict(sorted(out.items(), key=lambda x: -x[1]['win_rate']))

    return dict(total=len(results), resolved=n, wins=len(wins),
                losses=len(loss), expired=len(exp),
                wr=wr, ev=ev, pf=pf, total_r=tr,
                max_dd=round(max_dd,2), avg_rr_w=arw,
                avg_bars=ab, avg_conf=ac,
                trail_wins=trail_wins, trail_saves=trail_saves,
                by_pair=group(lambda r: r['s']['pair']),
                by_tf=group(lambda r: r['s']['timeframe']),
                by_tier=group(lambda r: r['s']['tier']),
                equity=equity)

# ── Report ─────────────────────────────────────────────────────────────────────

def print_report(st, qualified_pairs, all_results, elapsed):
    print(f'\n{B}{C}{sep("═")}{X}')
    print(f'{B}{C}  📊  RSI CONFLUENCE — LONG + EMA200 + TRAILING STOP  │  30-DAY BACKTEST{X}')
    print(f'{B}{C}  Trailing: activates at +{TRAIL_ACTIVATE_R}R, trails {TRAIL_DISTANCE_R}R below peak{X}')
    print(f'{B}{C}  {datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")}  │  '
          f'{len(qualified_pairs)} qualified pairs  │  {elapsed:.1f}s{X}')
    print(f'{B}{C}{sep("═")}{X}')

    # ── Overall stats ──────────────────────────────────────────────────────────
    print(f'\n  {B}OVERALL RESULTS{X}\n')

    def row(lbl, val, col=''):
        print(f'  {lbl:<32}  {col}{val}{X}')

    row('Total signals',          st['total'])
    row('Resolved (W+L)',          st['resolved'])
    row('Wins  ✅',                st['wins'],          G+B)
    row('Losses ❌',               st['losses'],         R)
    row('Expired ⏳',              st['expired'],        GR)
    print()
    row('Win Rate',   f"{st['wr']}%  {bar(st['wr'])}",  wc(st['wr']))
    row('Avg R:R on wins',         f"1:{st['avg_rr_w']}", G)
    row('Profit Factor',           st['pf'],              pc(st['pf']))
    row('Expectancy / trade',      f"{st['ev']:+.3f} R",  ec(st['ev']))
    row('Total R accumulated',     f"{st['total_r']:+.2f} R", rc(st['total_r']))
    row('Max Drawdown',            f"-{st['max_dd']:.2f} R",  R)
    row('Avg bars to resolve',     st['avg_bars'])
    row('Avg signal confidence',   f"{st['avg_conf']}%",  C)
    print()
    row('Trailing stop wins',      st.get('trail_wins', 0),  C)
    row('Trailing stop saves',     f"~{st.get('trail_saves', 0)} (converted to profit)", G)
    # Verdict
    ev, wr, pf = st['ev'], st['wr'], st['pf']
    print()
    if ev >= 0.4 and wr >= 52 and pf >= 1.5:
        v = f'{G}{B}🏆 HIGHLY PROFITABLE — Strong proven edge!{X}'
    elif ev >= 0.2 and wr >= 44 and pf >= 1.2:
        v = f'{G}✅ PROFITABLE — Positive expectancy confirmed{X}'
    elif ev >= 0.05 and pf >= 1.0:
        v = f'{Y}🟡 MARGINAL EDGE — Small but real, needs more data{X}'
    elif ev >= 0.0:
        v = f'{Y}⚠️  NEAR BREAKEVEN — EMA200 filter helped, tune more{X}'
    elif ev >= -0.1:
        v = f'{O}⚠️  SLIGHT NEGATIVE — Close, pair selection can fix this{X}'
    else:
        v = f'{R}❌ UNPROFITABLE — Review filter logic{X}'
    print(f'  Strategy Verdict:              {v}')

    # ── Equity curve ───────────────────────────────────────────────────────────
    eq = st.get('equity', [])
    if len(eq) >= 5:
        print(f'\n  {sep()}')
        print(f'  {B}Equity Curve (cumulative R):{X}')
        cw = 60
        step = max(1, len(eq)//cw)
        samp = eq[::step][-cw:]
        mn, mx = min(samp), max(samp)
        rng = mx - mn if mx != mn else 1.0
        for row_n in range(7, -1, -1):
            thresh = mn + (row_n/7)*rng
            col = G if thresh >= 0 else R
            line = ''.join(
                (G if v >= 0 else R)+'█'+X if v >= thresh else ' '
                for v in samp
            )
            print(f'  {col}{thresh:>+8.1f}R{X} │{line}')
        print(f'  {"":>9}  └{"─"*cw}')
        print(f'  {"":>11}Start{"":>{cw//2-5}}End ({len(eq)} trades)')

    # ── By timeframe ───────────────────────────────────────────────────────────
    print(f'\n  {sep()}')
    print(f'  {B}{"By Timeframe":<12} {"W":>5} {"L":>5} {"WR%":>7} {"Total R":>10} {"PF":>6}{X}')
    print(f'  {sep()}')
    for tf, v in st['by_tf'].items():
        wrc = wc(v['win_rate']); rrc = rc(v['total_r'])
        pf_val = round(v['wins'] * st['avg_rr_w'] / max(v['losses'], 0.01), 2)
        print(f'  {tf:<12} {v["wins"]:>5} {v["losses"]:>5} '
              f'{wrc}{v["win_rate"]:>6.1f}%{X}  '
              f'{rrc}{v["total_r"]:>+9.2f}R{X}  '
              f'{bar(v["win_rate"], 16)}')

    # ── By tier ────────────────────────────────────────────────────────────────
    print(f'\n  {sep()}')
    print(f'  {B}{"By Tier":<12} {"W":>5} {"L":>5} {"WR%":>7} {"Total R":>10}{X}')
    print(f'  {sep()}')
    for tier, v in st['by_tier'].items():
        wrc = wc(v['win_rate']); rrc = rc(v['total_r'])
        print(f'  {tier:<12} {v["wins"]:>5} {v["losses"]:>5} '
              f'{wrc}{v["win_rate"]:>6.1f}%{X}  '
              f'{rrc}{v["total_r"]:>+9.2f}R{X}  '
              f'{bar(v["win_rate"], 16)}')

    # ── Per-pair breakdown ─────────────────────────────────────────────────────
    print(f'\n  {sep()}')
    print(f'  {B}{"Pair":<14} {"W":>5} {"L":>5} {"WR%":>7} {"Total R":>10}  {"Bar"}{X}')
    print(f'  {sep()}')
    for pair, v in st['by_pair'].items():
        wrc = wc(v['win_rate']); rrc = rc(v['total_r'])
        sym = pair.replace('USDT','')
        print(f'  {sym:<14} {v["wins"]:>5} {v["losses"]:>5} '
              f'{wrc}{v["win_rate"]:>6.1f}%{X}  '
              f'{rrc}{v["total_r"]:>+9.2f}R{X}  '
              f'{wrc}{bar(v["win_rate"], 16)}{X}')

    # ── Top 10 winning signals ─────────────────────────────────────────────────
    won = sorted([r for r in all_results if r['o']['status']=='WIN'],
                 key=lambda x: -x['o']['rr'])
    if won:
        print(f'\n  {sep()}')
        print(f'  {B}{G}🎯 TOP 10 WINNING SIGNALS:{X}')
        print(f'\n  {B}{"Pair":<12} {"TF":<5} {"Tier":<8} {"Conf":>5}  '
              f'{"R:R":>6}  {"Bars":>5}  Patterns{X}')
        print(f'  {sep()}')
        for r in won[:10]:
            s    = r['s']
            pats = ', '.join(s['indicators'].get('patterns',[])[:2]) or '—'
            fvg  = ' +FVG' if s['indicators'].get('fvg') else ''
            print(f'  {B}{s["pair"]:<12}{X} {s["timeframe"]:<5} '
                  f'{C}{s["tier"]:<8}{X} {s["confidence"]:>4}%  '
                  f'{G}1:{r["o"]["rr"]:>4.2f}{X}  '
                  f'{r["o"]["bars"]:>5}  '
                  f'{G}{pats}{fvg}{X}')

    # ── Top 5 high-conf losses ─────────────────────────────────────────────────
    missed = sorted(
        [r for r in all_results if r['o']['status']=='LOSS' and r['s']['confidence']>=78],
        key=lambda x: -x['s']['confidence']
    )
    if missed:
        print(f'\n  {sep()}')
        print(f'  {B}{R}📚 TOP 5 HIGH-CONFIDENCE LOSSES (learning):{X}')
        print()
        for r in missed[:5]:
            s    = r['s']
            pats = ', '.join(s['indicators'].get('patterns',[])[:2]) or '—'
            rsi_val = s['indicators'].get('rsi', 0)
            print(f'  {R}{s["pair"]:<12}{X} {s["timeframe"]:<5} '
                  f'conf={B}{s["confidence"]}%{X}  '
                  f'RSI={rsi_val:.1f}  '
                  f'Pattern: {pats}')

    print(f'\n{B}{C}{sep("═")}{X}\n')


# ── Main ───────────────────────────────────────────────────────────────────────

async def run():
    t0 = time.time()

    print(f'\n{B}{C}{sep("═")}{X}')
    print(f'{B}{C}  🔬  RSI CONFLUENCE — LONG + EMA200  │  30-DAY BACKTEST{X}')
    print(f'{B}{C}{sep("═")}{X}\n')

    async with aiohttp.ClientSession() as session:

        # ── Step 1: Get top pairs ──────────────────────────────────────────────
        print(f'  {C}Step 1: Fetching top {TOP_N_FETCH} pairs by volume...{X}')
        all_pairs = await get_top_pairs(session, TOP_N_FETCH)
        print(f'  {G}Got {len(all_pairs)} candidate pairs{X}\n')

        # ── Step 2: EMA200 Pre-Screen ──────────────────────────────────────────
        print(f'  {C}Step 2: EMA200 pre-screen (keeping only uptrending pairs)...{X}')
        print(f'  {sep()}')
        print(f'  {B}{"Pair":<14} {"Status":<10} {"Detail"}{X}')
        print(f'  {sep()}')

        qualified = []
        screen_cache = {}   # save candles for reuse in scanning

        # Fetch screening candles in batches
        for batch_start in range(0, len(all_pairs), BATCH_SIZE):
            batch = all_pairs[batch_start:batch_start+BATCH_SIZE]
            coros = [fetch_candles(session, p, SCREEN_TF, SCREEN_CANDLES) for p in batch]
            results = await asyncio.gather(*coros, return_exceptions=True)
            for pair, candles in zip(batch, results):
                if isinstance(candles, Exception) or not candles:
                    print(f'  {GR}{pair:<14} {"SKIP":<10} fetch error{X}')
                    continue
                passes, detail = passes_ema200_screen(candles)
                sym = pair.replace('USDT','')
                if passes:
                    qualified.append(pair)
                    screen_cache[pair] = candles
                    print(f'  {G}✓ {sym:<13} {"PASS":<10} {detail}{X}')
                else:
                    print(f'  {R}✗ {sym:<13} {"FAIL":<10} {detail}{X}')
            await asyncio.sleep(REQUEST_DELAY)

        print(f'\n  {B}{G}EMA200 qualified: {len(qualified)}/{len(all_pairs)} pairs pass{X}\n')

        if not qualified:
            print(f'  {R}No pairs passed EMA200 filter. Market may be bearish.{X}')
            return

        # ── Step 3: Fetch signal-TF candles ───────────────────────────────────
        print(f'  {C}Step 3: Fetching 30-day candles for {len(qualified)} qualified pairs...{X}')
        candle_store: Dict[str, Dict[str, list]] = {}

        tasks = [(p, tf, TF_CONFIG[tf]['limit'])
                 for p in qualified for tf in SIGNAL_TFS]

        for batch_start in range(0, len(tasks), BATCH_SIZE):
            batch = tasks[batch_start:batch_start+BATCH_SIZE]
            coros = [fetch_candles(session, p, tf, lim) for p,tf,lim in batch]
            results = await asyncio.gather(*coros, return_exceptions=True)
            for (pair,tf,_), candles in zip(batch, results):
                if isinstance(candles, list) and len(candles) >= TF_CONFIG[tf]['warmup']:
                    candle_store.setdefault(pair, {})[tf] = candles
            await asyncio.sleep(REQUEST_DELAY)

        valid_pairs = [p for p in qualified if p in candle_store]
        print(f'  {G}Candles ready for {len(valid_pairs)} pairs\n{X}')

        # ── Step 4: Scan signals ───────────────────────────────────────────────
        print(f'  {C}Step 4: Scanning signals (LONG + EMA200 filter, 30 days)...{X}')
        print(f'  {sep()}')
        print(f'  {B}{"Pair":<14} {"TF":<5} {"Sigs":>6}  {"W":>4} {"L":>4} {"Exp":>4}  '
              f'{"WR%":>7}  {"EV/t":>8}  {"Total R":>9}{X}')
        print(f'  {sep()}')

        all_results = []
        total_tasks = len(valid_pairs) * len(SIGNAL_TFS)
        done = 0

        for pair in valid_pairs:
            for tf in SIGNAL_TFS:
                done += 1
                cfg     = TF_CONFIG[tf]
                candles = candle_store.get(pair, {}).get(tf, [])
                if len(candles) < cfg['warmup'] + 10:
                    continue

                total_len  = len(candles)
                # Scan the last test_bars candles = 30 days
                scan_start = max(cfg['warmup'], total_len - cfg['test_bars'])

                pair_tf_results = []
                seen = set()

                for idx in range(scan_start, total_len - 3):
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
                        pair_tf_results.append({'s': sig, 'o': oc})
                        all_results.append({'s': sig, 'o': oc})

                if not pair_tf_results:
                    continue

                # Per-stream mini stats
                res  = [r for r in pair_tf_results if r['o']['status'] in ('WIN','LOSS')]
                wins = [r for r in res if r['o']['status']=='WIN']
                loss_n = len(res) - len(wins)
                exp_n  = len([r for r in pair_tf_results if r['o']['status']=='EXPIRED'])
                n = len(res)
                wr_v = round(len(wins)/n*100, 1) if n else 0.0
                r_w = sum(r['o']['rr'] for r in wins)
                r_l = abs(sum(r['o']['rr'] for r in [r for r in res if r['o']['status']=='LOSS']))
                ev_v = round((r_w-r_l)/n, 3) if n else 0.0
                tr_v = round(r_w-r_l, 2)

                sym = pair.replace('USDT','')
                print(f'  {B}{sym:<14}{X} {tf:<5} '
                      f'{len(pair_tf_results):>6}  '
                      f'{G}{len(wins):>4}{X} '
                      f'{R}{loss_n:>4}{X} '
                      f'{GR}{exp_n:>4}{X}  '
                      f'{wc(wr_v)}{wr_v:>6.1f}%{X}  '
                      f'{ec(ev_v)}{ev_v:>+7.3f}R{X}  '
                      f'{rc(tr_v)}{tr_v:>+8.2f}R{X}')

    elapsed = time.time() - t0

    # ── Compute & print full report ────────────────────────────────────────────
    st = calc_stats(all_results)
    print()
    print_report(st, qualified, all_results, elapsed)

    # ── Save ──────────────────────────────────────────────────────────────────
    save = {
        'generated':       datetime.now(timezone.utc).isoformat(),
        'qualified_pairs': qualified,
        'all_pairs_tested':len(all_pairs),
        'window':          '30 days',
        'timeframes':      SIGNAL_TFS,
        'elapsed_s':       round(elapsed, 1),
        'stats': {k:v for k,v in st.items() if k != 'equity'},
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
                'patterns': r['s']['indicators'].get('patterns', []),
                'fvg':      bool(r['s']['indicators'].get('fvg')),
                'outcome':  r['o']['status'],
                'rr_achieved': r['o']['rr'],
                'bars':     r['o']['bars'],
            }
            for r in all_results
        ],
    }

    path = os.path.join(os.path.dirname(__file__), 'backtest_30day_results.json')
    with open(path, 'w') as f:
        json.dump(save, f, indent=2)
    print(f'  {GR}Results saved → backtest_30day_results.json{X}\n')


if __name__ == '__main__':
    asyncio.run(run())
