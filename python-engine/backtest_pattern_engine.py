#!/usr/bin/env python3
"""
backtest_pattern_engine.py — Backtest all chart patterns on cached candles.

Runs detect_patterns() on every candle bar across all cached 15m/1h/4h series,
then forward-simulates each signal to WIN/LOSS/TIMEOUT.

Outputs:
  - Per-pattern WR, EV, avg RR, avg bars to resolution
  - Per-timeframe breakdown
  - Per-direction (LONG vs SHORT)
  - Confidence band analysis
  - Sample wins / losses
  - Verdict: which patterns to keep, block, or watch

Usage:
    cd python-engine && python3 backtest_pattern_engine.py
"""
import sys, json, sqlite3, time
from pathlib import Path
from datetime import datetime
from collections import defaultdict

sys.path.insert(0, str(Path(__file__).parent))

from pattern_engine import detect_patterns

DB_PATH = Path(__file__).parent / 'signals.db'


def log(msg: str):
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


def forward_sim(candles: list, entry_idx: int,
                entry: float, sl: float, tp: float,
                is_long: bool, max_hold: int = 32) -> dict:
    """
    Walk forward candles from entry_idx+1.
    Returns: outcome, bars, max_favourable_r
    """
    sl_dist = abs(entry - sl)
    if sl_dist == 0:
        return {'outcome': 'SKIP', 'bars': 0, 'max_r': 0}

    max_fav = entry
    for j in range(entry_idx + 1, min(entry_idx + max_hold + 1, len(candles))):
        h = float(candles[j]['high'])
        l = float(candles[j]['low'])

        if is_long:
            if h > max_fav: max_fav = h
            if h >= tp: return {'outcome': 'WIN',  'bars': j - entry_idx, 'max_r': (max_fav - entry) / sl_dist}
            if l <= sl: return {'outcome': 'LOSS', 'bars': j - entry_idx, 'max_r': (max_fav - entry) / sl_dist}
        else:
            if l < max_fav: max_fav = l
            if l <= tp: return {'outcome': 'WIN',  'bars': j - entry_idx, 'max_r': (entry - max_fav) / sl_dist}
            if h >= sl: return {'outcome': 'LOSS', 'bars': j - entry_idx, 'max_r': (entry - max_fav) / sl_dist}

    final = float(candles[min(entry_idx + max_hold, len(candles)-1)]['close'])
    if is_long:
        outcome = 'WIN' if final >= tp else 'TIMEOUT'
        max_r   = (max_fav - entry) / sl_dist
    else:
        outcome = 'WIN' if final <= tp else 'TIMEOUT'
        max_r   = (entry - max_fav) / sl_dist
    return {'outcome': outcome, 'bars': max_hold, 'max_r': max_r}


def run_backtest():
    log("=" * 70)
    log("PATTERN ENGINE BACKTEST")
    log("Runs detect_patterns() on all cached candles — 15m + 1h + 4h")
    log("=" * 70)

    # ── Load candle cache ──────────────────────────────────────────────────────
    conn = sqlite3.connect(str(DB_PATH))
    rows = conn.execute("SELECT key, data FROM candle_cache").fetchall()
    conn.close()

    candle_store = {}
    for k, d in rows:
        try:
            c = json.loads(d)
            if len(c) >= 50:
                candle_store[k] = c
        except:
            pass

    log(f"Loaded {len(candle_store)} candle series")
    for tf in ('15m', '1h', '4h'):
        n = sum(1 for k in candle_store if k.endswith(f'_{tf}'))
        log(f"  {tf}: {n} pairs")

    # ── Stats accumulators ─────────────────────────────────────────────────────
    # {pattern_name: {'wins','losses','timeouts','signals':[...]}}
    results = defaultdict(lambda: {'wins': 0, 'losses': 0, 'timeouts': 0, 'signals': []})
    tf_results = defaultdict(lambda: {'wins': 0, 'losses': 0, 'timeouts': 0})
    dir_results = defaultdict(lambda: {'wins': 0, 'losses': 0, 'timeouts': 0})
    conf_results = defaultdict(lambda: {'wins': 0, 'losses': 0})

    total_signals = 0
    pairs_done    = 0
    pairs_total   = sum(1 for k in candle_store if k.endswith('_1h'))  # use 1h as reference

    # Max hold candles by TF
    max_hold = {'15m': 32, '1h': 16, '4h': 8}  # ~8h on 15m, ~16h on 1h, ~32h on 4h

    tfs_to_test = ['1h', '4h']   # skip 15m — too few pattern signals, too slow

    log(f"\nScanning {sum(1 for k in candle_store if k.split('_')[-1] in tfs_to_test)} pair×TF combinations…")
    log("(This may take 2–4 minutes)")
    start_t = time.time()

    for key, candles in candle_store.items():
        parts = key.rsplit('_', 1)
        if len(parts) != 2:
            continue
        pair, tf = parts
        if tf not in tfs_to_test:
            continue

        mh = max_hold.get(tf, 16)
        min_bars = 60   # pattern engine needs at least 60 bars

        # Step size: every 2 bars on 1h/4h — patterns span many candles
        step = 2

        for i in range(min_bars, len(candles) - 1, step):
            window = candles[:i + 1]
            try:
                sigs = detect_patterns(window, pair, tf, btc_mode='both')
            except Exception:
                continue

            for psig in sigs:
                try:
                    d = psig.to_dict()
                except Exception:
                    continue

                entry = float(d.get('entry', 0))
                sl    = float(d.get('stopLoss', d.get('stop_loss', 0)))
                tp    = float(d.get('takeProfit', d.get('take_profit', 0)))
                conf  = int(d.get('confidence', 0))
                is_long = d.get('type', 'LONG') == 'LONG'
                pattern = psig.pattern if hasattr(psig, 'pattern') else d.get('indicators', {}).get('pattern_name', 'Unknown')

                if entry <= 0 or sl <= 0 or tp <= 0:
                    continue
                sl_pct = abs(entry - sl) / entry * 100
                if sl_pct > 5.0:  # skip very wide SL
                    continue

                result = forward_sim(candles, i, entry, sl, tp, is_long, mh)
                outcome = result['outcome']

                if outcome == 'SKIP':
                    continue

                total_signals += 1
                rr_des = float(d.get('riskReward', d.get('risk_reward', 1.5)))

                rec = {
                    'pair':     pair,
                    'tf':       tf,
                    'type':     'LONG' if is_long else 'SHORT',
                    'pattern':  pattern,
                    'conf':     conf,
                    'sl_pct':   round(sl_pct, 2),
                    'rr_des':   rr_des,
                    'outcome':  outcome,
                    'bars':     result['bars'],
                    'max_r':    round(result['max_r'], 2),
                }

                results[pattern]['signals'].append(rec)
                if outcome == 'WIN':
                    results[pattern]['wins'] += 1
                    tf_results[tf]['wins']   += 1
                    dir_results[d.get('type','LONG')]['wins'] += 1
                    conf_results[min(conf // 10 * 10, 90)]['wins'] += 1
                elif outcome == 'LOSS':
                    results[pattern]['losses'] += 1
                    tf_results[tf]['losses']   += 1
                    dir_results[d.get('type','LONG')]['losses'] += 1
                    conf_results[min(conf // 10 * 10, 90)]['losses'] += 1
                else:
                    results[pattern]['timeouts'] += 1
                    tf_results[tf]['timeouts']   += 1
                    dir_results[d.get('type','LONG')]['timeouts'] += 1

        pairs_done += 1
        if pairs_done % 50 == 0:
            elapsed = time.time() - start_t
            log(f"  {pairs_done} pair×TF done in {elapsed:.0f}s | {total_signals} signals found")

    elapsed = time.time() - start_t
    log(f"\nScan complete — {total_signals} signals in {elapsed:.0f}s")

    # ── Results ────────────────────────────────────────────────────────────────
    print("\n" + "=" * 70)
    print("PER-PATTERN RESULTS")
    print("=" * 70)
    print(f"{'Pattern':<30} {'Sigs':>5} {'W':>4} {'L':>4} {'TO':>4} {'WR%':>6} {'EV':>8} {'TotalR':>8} {'Verdict'}")
    print("─" * 85)

    verdicts = {}
    for pat, d in sorted(results.items(), key=lambda x: -(x[1]['wins']+x[1]['losses'])):
        w = d['wins']; l = d['losses']; t = d['timeouts']
        total = w + l + t
        resolved = w + l
        if resolved == 0:
            continue
        wr = w / resolved
        # avg RR from signals
        rr_list = [s['rr_des'] for s in d['signals'] if s['outcome'] != 'TIMEOUT']
        avg_rr  = sum(rr_list) / len(rr_list) if rr_list else 1.5
        ev      = wr * avg_rr - (1 - wr) * 1.0
        total_r = w * avg_rr - l * 1.0

        if resolved < 10:
            verdict = "⚠️  Too few"
        elif wr >= 0.60 and ev > 0.20:
            verdict = "✅ KEEP"
        elif wr >= 0.52 and ev > 0.0:
            verdict = "🟡 MARGINAL"
        else:
            verdict = "❌ BLOCK"

        verdicts[pat] = verdict
        print(f"{pat:<30} {total:>5} {w:>4} {l:>4} {t:>4} {wr*100:>6.1f}% {ev:>+8.3f}R {total_r:>+8.1f}R  {verdict}")

    # ── Timeframe breakdown ────────────────────────────────────────────────────
    print("\n" + "=" * 70)
    print("PER-TIMEFRAME BREAKDOWN")
    print("=" * 70)
    print(f"{'TF':<8} {'W':>4} {'L':>4} {'TO':>4} {'WR%':>7} {'EV':>8}")
    print("─" * 40)
    for tf in ('15m', '1h', '4h'):
        d = tf_results[tf]
        w, l, t = d['wins'], d['losses'], d['timeouts']
        res = w + l
        if res == 0: continue
        wr = w / res
        ev = wr * 1.5 - (1-wr) * 1.0
        print(f"{tf:<8} {w:>4} {l:>4} {t:>4} {wr*100:>7.1f}% {ev:>+8.3f}R")

    # ── Direction breakdown ────────────────────────────────────────────────────
    print("\n" + "=" * 70)
    print("LONG vs SHORT")
    print("=" * 70)
    for direction in ('LONG', 'SHORT'):
        d = dir_results[direction]
        w, l, t = d['wins'], d['losses'], d['timeouts']
        res = w + l
        if res == 0: continue
        wr = w / res
        ev = wr * 1.5 - (1-wr) * 1.0
        print(f"  {direction:<6} {w}W {l}L  WR={wr*100:.1f}%  EV={ev:+.3f}R")

    # ── Confidence band ────────────────────────────────────────────────────────
    print("\n" + "=" * 70)
    print("WIN RATE BY CONFIDENCE BAND")
    print("=" * 70)
    for band in sorted(conf_results.keys()):
        d = conf_results[band]
        w, l = d['wins'], d['losses']
        res = w + l
        if res < 3: continue
        wr = w / res
        print(f"  Conf {band}-{band+9}%  WR={wr*100:.1f}%  ({w}W {l}L)")

    # ── Sample signals ─────────────────────────────────────────────────────────
    print("\n" + "=" * 70)
    print("SAMPLE WINNING PATTERNS (top 5)")
    print("=" * 70)
    all_wins = []
    for pat, d in results.items():
        all_wins.extend([s for s in d['signals'] if s['outcome']=='WIN'])
    all_wins.sort(key=lambda x: -x['max_r'])
    for s in all_wins[:5]:
        print(f"  ✅ {s['pair']:<14} {s['pattern']:<28} {s['tf']:<5} {s['type']:<6} "
              f"max={s['max_r']:.1f}R  bars={s['bars']}  conf={s['conf']}%")

    print("\n" + "=" * 70)
    print("SAMPLE LOSING PATTERNS (most damaging)")
    print("=" * 70)
    all_losses = []
    for pat, d in results.items():
        all_losses.extend([s for s in d['signals'] if s['outcome']=='LOSS'])
    all_losses.sort(key=lambda x: x['sl_pct'], reverse=True)
    for s in all_losses[:5]:
        print(f"  ❌ {s['pair']:<14} {s['pattern']:<28} {s['tf']:<5} {s['type']:<6} "
              f"SL={s['sl_pct']:.2f}%  bars={s['bars']}  conf={s['conf']}%")

    # ── Overall verdict ────────────────────────────────────────────────────────
    print("\n" + "=" * 70)
    keep    = [p for p,v in verdicts.items() if '✅' in v]
    block   = [p for p,v in verdicts.items() if '❌' in v]
    marginal= [p for p,v in verdicts.items() if '🟡' in v]
    few     = [p for p,v in verdicts.items() if '⚠' in v]

    print(f"VERDICT SUMMARY  ({total_signals} total signals, {elapsed:.0f}s)")
    print("=" * 70)
    if keep:
        print(f"\n✅ KEEP ({len(keep)}) — positive EV, deploy live:")
        for p in keep: print(f"   • {p}")
    if marginal:
        print(f"\n🟡 MARGINAL ({len(marginal)}) — monitor, needs more data:")
        for p in marginal: print(f"   • {p}")
    if block:
        print(f"\n❌ BLOCK ({len(block)}) — negative EV, disable:")
        for p in block: print(f"   • {p}")
    if few:
        print(f"\n⚠️  TOO FEW DATA ({len(few)}) — cannot judge:")
        for p in few: print(f"   • {p}")
    print("=" * 70)


if __name__ == '__main__':
    run_backtest()
