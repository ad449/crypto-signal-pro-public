"""
backtest_new_strategies_pinescript.py
Backtests strategy_order_block and strategy_volume_pressure
against Binance Futures historical candles.

Simulation rules:
  - Entry at signal candle close
  - WIN:  any subsequent candle high (LONG) or low (SHORT) reaches TP  → rr_achieved = TP_R
  - LOSS: candle CLOSE beyond SL  → rr_achieved = -1.0  (candle-close rule, NOT wick)
  - Cap at 60 bars if unresolved → OPEN
  - Cooldown: bar-index based (critical — time.time() cooldowns break backtests)
"""

import sys, os
sys.path.insert(0, os.path.dirname(__file__))

import requests
import time as _time_mod
from datetime import datetime, timezone
from strategy_order_block import compute_order_block_signals
from strategy_volume_pressure import compute_volume_pressure_signals

# ── Fetch candles ──────────────────────────────────────────────────────────────

def fetch_candles(symbol: str, interval: str, limit: int = 500) -> list:
    url = "https://fapi.binance.com/fapi/v1/klines"
    params = {"symbol": symbol, "interval": interval, "limit": limit}
    try:
        r = requests.get(url, params=params, timeout=20)
        r.raise_for_status()
        raw = r.json()
    except Exception as e:
        print(f"  [FETCH ERROR] {symbol} {interval}: {e}")
        return []
    candles = []
    for k in raw:
        candles.append({
            'time':   int(k[0]),
            'open':   float(k[1]),
            'high':   float(k[2]),
            'low':    float(k[3]),
            'close':  float(k[4]),
            'volume': float(k[5]),
        })
    return candles


# ── Simulate a list of candles producing signals ───────────────────────────────

def simulate(candles: list, signal_fn, pair: str, tf: str,
             cooldown_bars: int = 8, max_hold: int = 60) -> list:
    """
    Walk candles bar by bar, call signal_fn on each prefix, simulate outcome.

    signal_fn(candles_slice, pair, tf) → list of signal dicts
    Returns list of result dicts.
    """
    results = []
    last_signal_bar = -cooldown_bars - 1
    n = len(candles)

    for i in range(50, n):
        # Cooldown check (bar-index based)
        if i - last_signal_bar <= cooldown_bars:
            continue

        slice_ = candles[:i + 1]
        try:
            sigs = signal_fn(slice_, pair, tf)
        except Exception as e:
            continue

        if not sigs:
            continue

        sig = sigs[0]  # take the first signal if multiple
        last_signal_bar = i

        entry  = sig['entry']
        sl     = sig['stopLoss']
        tp     = sig['takeProfit']
        sig_type = sig['type']   # 'LONG' or 'SHORT'
        rr     = sig.get('riskReward', 2.3)

        # Simulate forward from bar i+1
        outcome    = 'OPEN'
        rr_achieved = 0.0
        exit_bar   = None

        for j in range(i + 1, min(i + 1 + max_hold, n)):
            c = candles[j]
            c_high  = c['high']
            c_low   = c['low']
            c_close = c['close']

            if sig_type == 'LONG':
                # Win: high reaches TP
                if c_high >= tp:
                    outcome = 'WIN'
                    rr_achieved = rr
                    exit_bar = j
                    break
                # Loss: CLOSE beyond SL (candle-close rule)
                if c_close <= sl:
                    outcome = 'LOSS'
                    rr_achieved = -1.0
                    exit_bar = j
                    break
            else:  # SHORT
                # Win: low reaches TP
                if c_low <= tp:
                    outcome = 'WIN'
                    rr_achieved = rr
                    exit_bar = j
                    break
                # Loss: CLOSE beyond SL
                if c_close >= sl:
                    outcome = 'LOSS'
                    rr_achieved = -1.0
                    exit_bar = j
                    break

        candle_dt = datetime.fromtimestamp(candles[i]['time'] / 1000, tz=timezone.utc)

        results.append({
            'pair':        pair,
            'tf':          tf,
            'bar_idx':     i,
            'date':        candle_dt.strftime('%Y-%m-%d %H:%M'),
            'type':        sig_type,
            'setup_type':  sig.get('setup_type', ''),
            'confidence':  sig.get('confidence', 0),
            'entry':       entry,
            'sl':          sl,
            'tp':          tp,
            'rr':          rr,
            'outcome':     outcome,
            'rr_achieved': rr_achieved,
        })

    return results


# ── Report ─────────────────────────────────────────────────────────────────────

def report(strategy_name: str, all_results: list) -> dict:
    resolved = [r for r in all_results if r['outcome'] != 'OPEN']
    wins     = [r for r in resolved if r['outcome'] == 'WIN']
    losses   = [r for r in resolved if r['outcome'] == 'LOSS']
    opens    = [r for r in all_results if r['outcome'] == 'OPEN']

    n_total    = len(all_results)
    n_resolved = len(resolved)
    n_wins     = len(wins)
    wr_pct     = (n_wins / n_resolved * 100) if n_resolved > 0 else 0.0
    total_r    = sum(r['rr_achieved'] for r in resolved)
    avg_r_win  = (sum(r['rr_achieved'] for r in wins) / n_wins) if n_wins > 0 else 0.0
    exp_r      = (total_r / n_resolved) if n_resolved > 0 else 0.0

    # Per-pair breakdown
    pairs = sorted(set(r['pair'] for r in all_results))
    pair_stats = {}
    for p in pairs:
        pr = [r for r in resolved if r['pair'] == p]
        pw = [r for r in pr if r['outcome'] == 'WIN']
        pair_stats[p] = {
            'resolved': len(pr),
            'wins':     len(pw),
            'wr':       len(pw) / len(pr) * 100 if pr else 0,
            'total_r':  sum(r['rr_achieved'] for r in pr),
        }

    # Sample best and worst
    sorted_res = sorted(resolved, key=lambda r: r['rr_achieved'], reverse=True)
    best  = sorted_res[:3]
    worst = sorted_res[-3:]

    return {
        'strategy':   strategy_name,
        'n_total':    n_total,
        'n_resolved': n_resolved,
        'n_wins':     n_wins,
        'n_losses':   len(losses),
        'n_open':     len(opens),
        'wr_pct':     wr_pct,
        'total_r':    total_r,
        'avg_r_win':  avg_r_win,
        'exp_r':      exp_r,
        'pair_stats': pair_stats,
        'best':       best,
        'worst':      worst,
        'all_results':all_results,
    }


def meets_criteria(stats: dict) -> bool:
    """Deployment criteria: WR≥55%, Total R>0, resolved≥15, Exp R≥0.2"""
    return (
        stats['wr_pct']    >= 55.0 and
        stats['total_r']   >  0.0  and
        stats['n_resolved'] >= 15  and
        stats['exp_r']     >= 0.2
    )


# ── Markdown output ────────────────────────────────────────────────────────────

def stats_to_md(stats: dict) -> str:
    lines = []
    lines.append(f"\n## Strategy: {stats['strategy']}")
    lines.append(f"- Signals total:  {stats['n_total']}")
    lines.append(f"- Resolved:       {stats['n_resolved']}  (wins {stats['n_wins']}, losses {stats['n_losses']}, open {stats['n_open']})")
    lines.append(f"- Win Rate:       {stats['wr_pct']:.1f}%")
    lines.append(f"- Total R:        {stats['total_r']:+.2f}R")
    lines.append(f"- Avg R (wins):   {stats['avg_r_win']:.2f}R")
    lines.append(f"- Expected R:     {stats['exp_r']:+.3f}R per signal")

    crit = meets_criteria(stats)
    lines.append(f"\n**Deployment criteria: {'✅ PASS' if crit else '❌ FAIL'}**")
    if not crit:
        thresholds = []
        if stats['wr_pct'] < 55:
            thresholds.append(f"WR {stats['wr_pct']:.1f}% < 55%")
        if stats['total_r'] <= 0:
            thresholds.append(f"Total R {stats['total_r']:+.2f}R ≤ 0")
        if stats['n_resolved'] < 15:
            thresholds.append(f"Only {stats['n_resolved']} resolved signals (need ≥15)")
        if stats['exp_r'] < 0.2:
            thresholds.append(f"Expected R {stats['exp_r']:+.3f} < 0.2")
        lines.append(f"  Failing: {'; '.join(thresholds)}")

    lines.append("\n### Per-pair breakdown")
    lines.append("| Pair | Resolved | Wins | WR% | Total R |")
    lines.append("|------|----------|------|-----|---------|")
    for p, ps in stats['pair_stats'].items():
        lines.append(f"| {p} | {ps['resolved']} | {ps['wins']} | {ps['wr']:.1f}% | {ps['total_r']:+.2f}R |")

    if stats['best']:
        lines.append("\n### Best signals")
        for r in stats['best']:
            lines.append(f"- {r['date']} | {r['pair']} {r['tf']} {r['type']} | {r['setup_type']} | "
                         f"conf={r['confidence']}% | R={r['rr_achieved']:+.2f}")
    if stats['worst']:
        lines.append("\n### Worst signals")
        for r in stats['worst']:
            lines.append(f"- {r['date']} | {r['pair']} {r['tf']} {r['type']} | {r['setup_type']} | "
                         f"conf={r['confidence']}% | R={r['rr_achieved']:+.2f}")

    return "\n".join(lines)


# ── Main ───────────────────────────────────────────────────────────────────────

def main():
    print("=" * 60)
    print("Backtest: Order Block + Volume Pressure strategies")
    print("=" * 60)

    # ── Order Block: BTCUSDT, ETHUSDT, SOLUSDT, XAUUSDT on 4h ────────────────
    ob_pairs = ['BTCUSDT', 'ETHUSDT', 'SOLUSDT', 'XAUUSDT']
    ob_tf    = '4h'
    ob_results = []

    print(f"\n[1/2] Order Block strategy — {ob_pairs} on {ob_tf}")
    for pair in ob_pairs:
        print(f"  Fetching {pair} {ob_tf} …", end=' ', flush=True)
        candles = fetch_candles(pair, ob_tf, 500)
        if len(candles) < 100:
            print(f"insufficient candles ({len(candles)}), skipping")
            continue
        print(f"{len(candles)} candles → simulating …", end=' ', flush=True)

        def _ob_fn(c, p, t):
            return compute_order_block_signals(c, p, t, btc_aligned=True)

        results = simulate(candles, _ob_fn, pair, ob_tf, cooldown_bars=5, max_hold=60)
        ob_results.extend(results)
        resolved = [r for r in results if r['outcome'] != 'OPEN']
        wins     = [r for r in resolved if r['outcome'] == 'WIN']
        print(f"{len(results)} signals, {len(resolved)} resolved, "
              f"{len(wins)}/{len(resolved)} wins "
              f"({len(wins)/len(resolved)*100:.0f}% WR)" if resolved else
              f"{len(results)} signals, 0 resolved")

    ob_stats = report("ORDER_BLOCK", ob_results)

    # ── Volume Pressure: BTCUSDT, ETHUSDT, SOLUSDT, BNBUSDT, XRPUSDT 15m + 1h ─
    vp_pairs = ['BTCUSDT', 'ETHUSDT', 'SOLUSDT', 'BNBUSDT', 'XRPUSDT']
    vp_tfs   = ['15m', '1h']
    vp_results = []

    print(f"\n[2/2] Volume Pressure strategy — {vp_pairs} on {vp_tfs}")
    for tf in vp_tfs:
        for pair in vp_pairs:
            print(f"  Fetching {pair} {tf} …", end=' ', flush=True)
            candles = fetch_candles(pair, tf, 500)
            if len(candles) < 50:
                print(f"insufficient candles ({len(candles)}), skipping")
                continue
            print(f"{len(candles)} candles → simulating …", end=' ', flush=True)

            def _vp_fn(c, p, t):
                return compute_volume_pressure_signals(c, p, t, btc_aligned=True)

            results = simulate(candles, _vp_fn, pair, tf, cooldown_bars=4, max_hold=60)
            vp_results.extend(results)
            resolved = [r for r in results if r['outcome'] != 'OPEN']
            wins     = [r for r in resolved if r['outcome'] == 'WIN']
            print(f"{len(results)} signals, {len(resolved)} resolved, "
                  f"{len(wins)}/{len(resolved)} wins "
                  f"({len(wins)/len(resolved)*100:.0f}% WR)" if resolved else
                  f"{len(results)} signals, 0 resolved")

    vp_stats = report("VOLUME_PRESSURE", vp_results)

    # ── Print summaries ────────────────────────────────────────────────────────
    print("\n" + "=" * 60)
    print("RESULTS SUMMARY")
    print("=" * 60)
    for stats in [ob_stats, vp_stats]:
        print(f"\n{stats['strategy']}:")
        print(f"  Signals: {stats['n_total']}, Resolved: {stats['n_resolved']}")
        print(f"  WR: {stats['wr_pct']:.1f}%, Total R: {stats['total_r']:+.2f}, "
              f"Exp R: {stats['exp_r']:+.3f}")
        print(f"  PASS: {meets_criteria(stats)}")

    # ── Write results.md ──────────────────────────────────────────────────────
    out_dir = '/media/adveeha/ad2/extention/.agents/tasks/pinescript-backtest'
    os.makedirs(out_dir, exist_ok=True)
    out_path = os.path.join(out_dir, 'results.md')

    now_str = datetime.now(tz=timezone.utc).strftime('%Y-%m-%d %H:%M UTC')
    md_lines = [
        f"# Pine Script Strategy Backtest Results",
        f"",
        f"Generated: {now_str}",
        f"",
        f"## Deployment Criteria",
        f"- WR ≥ 55%",
        f"- Total R > 0",
        f"- Resolved signals ≥ 15",
        f"- Expected R per signal ≥ +0.2R",
        f"",
        stats_to_md(ob_stats),
        "",
        stats_to_md(vp_stats),
    ]
    with open(out_path, 'w') as f:
        f.write('\n'.join(md_lines))
    print(f"\nResults written to {out_path}")

    return ob_stats, vp_stats


if __name__ == '__main__':
    main()
