#!/usr/bin/env python3
"""
backtest_pdh_pdl.py — Grid-search backtest for the PDH/PDL Rejection strategy.

Tests all combinations of:
  ZONE_PCT     × MIN_BODY_PCT × SL_BUFFER_PCT × RR
across 44 days of cached 15m + 4h candles for all 366 pairs.

Outputs:
  - Top 20 parameter combos by EV/trade
  - Recommended config
  - Win rate by direction (LONG vs SHORT)
  - Win rate by body size bucket
  - Win rate by distance-to-level bucket
  - Sample winning and losing trades

Usage:
    cd python-engine && python3 backtest_pdh_pdl.py
"""
import sys, json, sqlite3
from pathlib import Path
from datetime import datetime
from itertools import product
from collections import defaultdict

sys.path.insert(0, str(Path(__file__).parent))
from strategy_pdh_pdl import check_pdh_pdl, clear_cooldowns

DB_PATH = Path(__file__).parent / 'signals.db'

def log(msg: str):
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


def forward_sim_15m(candles: list, entry_idx: int,
                    entry: float, sl: float, tp: float,
                    max_hold_bars: int = 48) -> dict:
    """
    Walk forward candles from entry_idx+1 to find WIN/LOSS/TIMEOUT.
    max_hold_bars: 48 × 15m = 12 hours max hold.

    Returns dict with:
      outcome: 'WIN' | 'LOSS' | 'TIMEOUT'
      bars:    how many bars until resolution
      max_fav: max favourable price seen (peak before reversal if any)
    """
    is_long = tp > entry
    max_fav = entry

    for j in range(entry_idx + 1, min(entry_idx + max_hold_bars + 1, len(candles))):
        h = float(candles[j]['high'])
        l = float(candles[j]['low'])

        if is_long:
            if h > max_fav: max_fav = h
            if h >= tp: return {'outcome': 'WIN',  'bars': j - entry_idx, 'max_fav': max_fav}
            if l <= sl: return {'outcome': 'LOSS', 'bars': j - entry_idx, 'max_fav': max_fav}
        else:
            if l < max_fav: max_fav = l
            if l <= tp: return {'outcome': 'WIN',  'bars': j - entry_idx, 'max_fav': max_fav}
            if h >= sl: return {'outcome': 'LOSS', 'bars': j - entry_idx, 'max_fav': max_fav}

    final = float(candles[min(entry_idx + max_hold_bars, len(candles)-1)]['close'])
    if is_long:
        outcome = 'WIN' if final >= tp else 'TIMEOUT'
    else:
        outcome = 'WIN' if final <= tp else 'TIMEOUT'
    return {'outcome': outcome, 'bars': max_hold_bars, 'max_fav': max_fav}


def run_grid(candle_store: dict, params: dict) -> dict:
    """Run the strategy with given params over all pairs. Returns stats dict."""
    zone_pct      = params['zone_pct']
    min_body_pct  = params['min_body_pct']
    sl_buffer_pct = params['sl_buffer_pct']
    rr            = params['rr']

    wins = losses = timeouts = 0
    wins_long = losses_long = 0
    wins_short = losses_short = 0
    signals_detail = []

    pairs_15m = {k[:-4]: k for k in candle_store if k.endswith('_15m')}
    pairs_4h  = {k[:-3]: k for k in candle_store if k.endswith('_4h')}
    common    = set(pairs_15m) & set(pairs_4h)

    for pair in common:
        candles_15 = candle_store[pairs_15m[pair]]
        candles_4h = candle_store[pairs_4h[pair]]

        # Pre-build a time-indexed list for fast 4h lookup
        # For each 15m bar, find the last 4h candle that opened before it
        c4h_times = [float(c['time']) for c in candles_4h]

        clear_cooldowns()

        min_bars = 32
        for i in range(min_bars, len(candles_15) - 1):
            window_15 = candles_15[:i + 1]
            cur_time  = float(candles_15[i]['time'])

            # Binary search for last 4h candle before this 15m candle
            lo2, hi2 = 0, len(c4h_times) - 1
            idx4h = -1
            while lo2 <= hi2:
                mid = (lo2 + hi2) // 2
                if c4h_times[mid] <= cur_time:
                    idx4h = mid; lo2 = mid + 1
                else:
                    hi2 = mid - 1
            if idx4h < 1:
                continue
            relevant_4h = candles_4h[:idx4h + 1]

            sig = check_pdh_pdl(
                window_15, relevant_4h, pair,
                zone_pct=zone_pct,
                min_body_pct=min_body_pct,
                sl_buffer_pct=sl_buffer_pct,
                max_sl_pct=2.0,
                rr=rr,
                cooldown_bars=8,
                use_cooldown=True,
            )
            if sig is None:
                continue

            result = forward_sim_15m(
                candles_15, i,
                sig['entry'], sig['stopLoss'], sig['takeProfit'],
                max_hold_bars=48,
            )
            outcome = result['outcome']

            if outcome == 'WIN':
                wins += 1
                if sig['type'] == 'LONG': wins_long += 1
                else: wins_short += 1
            elif outcome == 'LOSS':
                losses += 1
                if sig['type'] == 'LONG': losses_long += 1
                else: losses_short += 1
            else:
                timeouts += 1

            signals_detail.append({
                'pair':       pair,
                'type':       sig['type'],
                'body_pct':   sig['indicators']['body_pct'],
                'dist':       sig['indicators']['dist_to_level'],
                'sl_pct':     sig['indicators']['sl_pct'],
                'vol_mult':   sig['indicators']['vol_mult'],
                'entry':      sig['entry'],
                'outcome':    outcome,
                'bars':       result['bars'],
                'conf':       sig['confidence'],
            })

    total  = wins + losses + timeouts
    wr     = wins / (wins + losses) if (wins + losses) > 0 else 0
    ev     = wr * rr - (1 - wr) * 1.0 if (wins + losses) > 0 else 0
    total_r = wins * rr - losses

    return {
        'wins':         wins,
        'losses':       losses,
        'timeouts':     timeouts,
        'total':        total,
        'wr':           wr,
        'ev':           ev,
        'total_r':      total_r,
        'wins_long':    wins_long,
        'losses_long':  losses_long,
        'wins_short':   wins_short,
        'losses_short': losses_short,
        'detail':       signals_detail,
    }


def run_backtest():
    log("=" * 70)
    log("PDH/PDL REJECTION — GRID SEARCH BACKTEST")
    log("Strategy: 4h session high/low → 15m reversal + confirmation break")
    log("=" * 70)

    # Load candle cache
    conn  = sqlite3.connect(str(DB_PATH))
    rows  = conn.execute("SELECT key, data FROM candle_cache").fetchall()
    conn.close()

    candle_store = {}
    for k, d in rows:
        try:
            candles = json.loads(d)
            if len(candles) >= 40:
                candle_store[k] = candles
        except Exception:
            pass

    pairs_15m = sum(1 for k in candle_store if k.endswith('_15m'))
    pairs_4h  = sum(1 for k in candle_store if k.endswith('_4h'))
    log(f"Loaded {len(candle_store)} series | 15m:{pairs_15m} | 4h:{pairs_4h}")

    # ── Grid (Phase 1: coarse, fast) ──────────────────────────────────────────
    GRID = {
        'zone_pct':      [0.3, 0.5, 1.0],       # how close to level (%)
        'min_body_pct':  [0.3, 0.5, 1.0],       # signal candle body (%)
        'sl_buffer_pct': [0.1, 0.2],             # SL buffer beyond wick
        'rr':            [2.0, 3.0, 4.0],        # risk:reward target
    }

    total_combos = 1
    for v in GRID.values(): total_combos *= len(v)
    log(f"\nGrid: {total_combos} combinations × {min(pairs_15m, pairs_4h)} pairs")
    log("Running… (~60s)\n")

    results = []
    combo_idx = 0

    for zone_pct, min_body_pct, sl_buf, rr in product(
        GRID['zone_pct'], GRID['min_body_pct'], GRID['sl_buffer_pct'], GRID['rr']
    ):
        combo_idx += 1
        params = {
            'zone_pct':      zone_pct,
            'min_body_pct':  min_body_pct,
            'sl_buffer_pct': sl_buf,
            'rr':            rr,
        }
        stats = run_grid(candle_store, params)
        stats['params'] = params

        if combo_idx % 20 == 0:
            log(f"  Progress: {combo_idx}/{total_combos}  "
                f"(last: zone={zone_pct} body={min_body_pct} sl={sl_buf} rr={rr} "
                f"→ WR={stats['wr']*100:.0f}% signals={stats['total']})")

        results.append(stats)

    # ── Sort by EV descending ─────────────────────────────────────────────────
    results.sort(key=lambda x: x['ev'], reverse=True)

    # ── Print top 20 ──────────────────────────────────────────────────────────
    log("\n" + "=" * 70)
    log("TOP 20 PARAMETER COMBOS by EV/trade")
    log(f"{'Zone%':>6} {'Body%':>6} {'SL%':>5} {'RR':>4} | "
        f"{'Signals':>8} {'WR%':>6} {'EV':>7} {'TotalR':>8}")
    log("-" * 70)

    for r in results[:20]:
        p = r['params']
        log(f"{p['zone_pct']:>6.1f} {p['min_body_pct']:>6.1f} {p['sl_buffer_pct']:>5.2f} {p['rr']:>4.1f} | "
            f"{r['total']:>8} {r['wr']*100:>6.1f}% {r['ev']:>7.3f}R {r['total_r']:>8.1f}R")

    # ── Best config ───────────────────────────────────────────────────────────
    # Only consider combos with ≥30 resolved signals and EV > 0
    valid = [r for r in results if (r['wins'] + r['losses']) >= 30 and r['ev'] > 0]
    best  = valid[0] if valid else results[0]
    bp    = best['params']

    log("\n" + "=" * 70)
    log("RECOMMENDED CONFIGURATION")
    log("=" * 70)
    log(f"  ZONE_PCT          = {bp['zone_pct']}    # price within X% of level")
    log(f"  MIN_BODY_PCT      = {bp['min_body_pct']}    # signal candle body")
    log(f"  SL_BUFFER_PCT     = {bp['sl_buffer_pct']}   # SL buffer beyond wick")
    log(f"  RR                = {bp['rr']}    # risk:reward")
    log("")
    log(f"  Signals           : {best['total']}")
    log(f"  Win Rate          : {best['wr']*100:.1f}%")
    log(f"  EV/trade          : {best['ev']:+.3f}R")
    log(f"  Total R           : {best['total_r']:+.1f}R")
    log(f"  Wins              : {best['wins']}  Losses: {best['losses']}  Timeouts: {best['timeouts']}")

    # Long vs Short breakdown
    wl = best['wins_long']
    ll = best['losses_long']
    ws = best['wins_short']
    ls = best['losses_short']
    if wl + ll > 0:
        log(f"  LONG  WR          : {wl/(wl+ll)*100:.1f}%  ({wl}W {ll}L)")
    if ws + ls > 0:
        log(f"  SHORT WR          : {ws/(ws+ls)*100:.1f}%  ({ws}W {ls}L)")

    # ── Breakdown by body bucket ───────────────────────────────────────────────
    if best['detail']:
        log("\n── Win Rate by Signal Candle Body Size ──────────────────────")
        buckets = [(0, 0.5, '0.0-0.5%'), (0.5, 1.0, '0.5-1.0%'),
                   (1.0, 1.5, '1.0-1.5%'), (1.5, 99, '1.5%+')]
        for lo, hi, label in buckets:
            subset = [d for d in best['detail'] if lo <= d['body_pct'] < hi and d['outcome'] != 'TIMEOUT']
            if not subset: continue
            w = sum(1 for d in subset if d['outcome'] == 'WIN')
            log(f"  Body {label:>10}  WR={w/len(subset)*100:>5.1f}%  ({w}/{len(subset)})")

        log("\n── Win Rate by Distance to Level ────────────────────────────")
        dbuckets = [(0, 0.1, '0.0-0.1%'), (0.1, 0.3, '0.1-0.3%'),
                    (0.3, 0.5, '0.3-0.5%'), (0.5, 1.0, '0.5-1.0%')]
        for lo, hi, label in dbuckets:
            subset = [d for d in best['detail'] if lo <= abs(d['dist']) < hi and d['outcome'] != 'TIMEOUT']
            if not subset: continue
            w = sum(1 for d in subset if d['outcome'] == 'WIN')
            log(f"  Dist {label:>10}  WR={w/len(subset)*100:>5.1f}%  ({w}/{len(subset)})")

        log("\n── Win Rate by SL% bucket ───────────────────────────────────")
        sbuckets = [(0, 0.5, '0.0-0.5%'), (0.5, 1.0, '0.5-1.0%'),
                    (1.0, 1.5, '1.0-1.5%'), (1.5, 2.0, '1.5-2.0%')]
        for lo, hi, label in sbuckets:
            subset = [d for d in best['detail'] if lo <= d['sl_pct'] < hi and d['outcome'] != 'TIMEOUT']
            if not subset: continue
            w = sum(1 for d in subset if d['outcome'] == 'WIN')
            log(f"  SL%  {label:>10}  WR={w/len(subset)*100:>5.1f}%  ({w}/{len(subset)})")

        # Sample wins / losses
        wins_ex   = [d for d in best['detail'] if d['outcome'] == 'WIN'][:8]
        losses_ex = [d for d in best['detail'] if d['outcome'] == 'LOSS'][:5]

        log(f"\n── Sample WINs ──────────────────────────────────────────────")
        for d in wins_ex:
            log(f"  {d['pair']:<16} {d['type']:<6} body={d['body_pct']:.1f}%  "
                f"dist={d['dist']:+.2f}%  SL={d['sl_pct']:.2f}%  bars={d['bars']}")
        log(f"\n── Sample LOSSes ────────────────────────────────────────────")
        for d in losses_ex:
            log(f"  {d['pair']:<16} {d['type']:<6} body={d['body_pct']:.1f}%  "
                f"dist={d['dist']:+.2f}%  SL={d['sl_pct']:.2f}%  bars={d['bars']}")

    # ── Verdict ───────────────────────────────────────────────────────────────
    log("\n" + "=" * 70)
    if best['wr'] >= 0.52 and best['ev'] > 0.15:
        log("✅ POSITIVE EV — ready to integrate into live engine")
        log(f"   Add to main.py: check_pdh_pdl on 15m candle close")
    elif best['ev'] > 0:
        log("⚠️  Weak positive EV — consider more filtering before going live")
    else:
        log("❌ Negative EV — strategy needs more research")

    log(f"\nTo apply best params, update strategy_pdh_pdl.py:")
    log(f"  ZONE_PCT = {bp['zone_pct']}")
    log(f"  MIN_BODY_PCT = {bp['min_body_pct']}")
    log(f"  SL_BUFFER_PCT = {bp['sl_buffer_pct']}")
    log(f"  RR = {bp['rr']}")
    log("=" * 70)

    return best


if __name__ == '__main__':
    run_backtest()
