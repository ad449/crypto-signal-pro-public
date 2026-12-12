"""
backtest_new_strategies.py
Walk-forward backtest for BB_RANGE and EMA_TREND strategies.
Fetches 500×1h candles per pair from Binance Futures, generates signals,
and evaluates each signal over the next 12 candles.
"""

import sys
import os
import time
import datetime
import statistics
import json

import requests

# ── Path setup ───────────────────────────────────────────────────────────────
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
ENGINE_DIR = os.path.join(SCRIPT_DIR, 'python-engine')
sys.path.insert(0, ENGINE_DIR)

from strategy_bb_range import compute_bb_range_signals, clear_cooldowns as bb_clear
from strategy_ema_trend import compute_ema_trend_signals, clear_cooldowns as ema_clear

# ── Config ───────────────────────────────────────────────────────────────────
PAIRS = [
    'BTCUSDT', 'ETHUSDT', 'SOLUSDT', 'BNBUSDT', 'XRPUSDT',
    'DOGEUSDT', 'ADAUSDT', 'AVAXUSDT', 'LINKUSDT', 'DOTUSDT',
    'MATICUSDT', 'LTCUSDT', 'ATOMUSDT', 'NEARUSDT', 'APTUSDT',
    'AAVEUSDT', 'UNIUSDT', 'INJUSDT', 'OPUSDT', 'ARBUSDT',
    'SEIUSDT', 'SUIUSDT', 'TIAUSDT', 'WIFUSDT', 'FETUSDT',
    'RENDERUSDT', 'JUPUSDT', 'PYTHUSDT', 'EIGENUSDT', 'ENAUSDT',
]
INTERVAL        = '1h'
LIMIT           = 500
WALK_FWD_CANDLES = 12
START_IDX       = 60
SKIP_CANDLES    = 12   # after a signal fires, skip forward this many candles

KLINES_URL = 'https://fapi.binance.com/fapi/v1/klines'

OUTPUT_MD   = '/media/adveeha/ad2/extention/.agents/tasks/range-trend-backtest.md'
OUTPUT_JSON = '/media/adveeha/ad2/extention/.agents/tasks/range-trend-backtest-raw.json'


# ── Data fetch ────────────────────────────────────────────────────────────────

def fetch_candles(pair: str) -> list[dict] | None:
    params = {'symbol': pair, 'interval': INTERVAL, 'limit': LIMIT}
    for attempt in range(2):
        try:
            resp = requests.get(KLINES_URL, params=params, timeout=15)
            resp.raise_for_status()
            raw = resp.json()
            candles = [
                {
                    'time':   int(k[0]),
                    'open':   float(k[1]),
                    'high':   float(k[2]),
                    'low':    float(k[3]),
                    'close':  float(k[4]),
                    'volume': float(k[5]),
                }
                for k in raw
            ]
            return candles
        except Exception as exc:
            if attempt == 0:
                print(f"  Retry {pair}: {exc}")
                time.sleep(1.0)
            else:
                print(f"  SKIP {pair}: {exc}")
                return None
    return None


# ── Walk-forward outcome ──────────────────────────────────────────────────────

def evaluate_signal(signal: dict, candles: list, signal_idx: int) -> dict:
    """
    Check candles[signal_idx+1 : signal_idx+13] for SL/TP hit.
    Returns the signal dict augmented with outcome and R.
    """
    entry     = signal['entry']
    sl        = signal['stopLoss']
    tp        = signal['takeProfit']
    direction = signal['type']
    rr        = signal['riskReward']

    outcome = 'TIMEOUT'
    R       = 0.0

    for j in range(signal_idx + 1, min(signal_idx + WALK_FWD_CANDLES + 1, len(candles))):
        c = candles[j]
        if direction == 'LONG':
            if c['low'] <= sl:
                outcome = 'LOSS'
                R = -1.0
                break
            if c['high'] >= tp:
                outcome = 'WIN'
                R = float(rr)
                break
        else:  # SHORT
            if c['high'] >= sl:
                outcome = 'LOSS'
                R = -1.0
                break
            if c['low'] <= tp:
                outcome = 'WIN'
                R = float(rr)
                break

    return {**signal, 'outcome': outcome, 'R': R}


# ── Stats ─────────────────────────────────────────────────────────────────────

def compute_stats(results: list[dict]) -> dict:
    wins     = [r for r in results if r['outcome'] == 'WIN']
    losses   = [r for r in results if r['outcome'] == 'LOSS']
    timeouts = [r for r in results if r['outcome'] == 'TIMEOUT']

    total    = len(results)
    n_wins   = len(wins)
    n_losses = len(losses)
    n_to     = len(timeouts)

    denom = n_wins + n_losses
    wr_pct = (n_wins / denom * 100.0) if denom > 0 else 0.0

    avg_win_r  = statistics.mean([r['R'] for r in wins])    if wins    else 0.0
    avg_loss_r = statistics.mean([r['R'] for r in losses])  if losses  else 0.0
    ev         = statistics.mean([r['R'] for r in results]) if results else 0.0

    decision = 'DEPLOY' if wr_pct >= 60.0 and ev > 0.10 else 'SKIP'

    return {
        'total':      total,
        'wins':       n_wins,
        'losses':     n_losses,
        'timeouts':   n_to,
        'wr_pct':     round(wr_pct, 2),
        'avg_win_r':  round(avg_win_r, 4),
        'avg_loss_r': round(avg_loss_r, 4),
        'ev':         round(ev, 4),
        'decision':   decision,
    }


# ── Markdown report ───────────────────────────────────────────────────────────

def build_report(
    date_str: str,
    pairs_tested: list[str],
    skipped_pairs: list[str],
    bb_results: list[dict],
    ema_results: list[dict],
    bb_stats: dict,
    ema_stats: dict,
) -> str:
    lines = []
    lines.append('# Range & Trend Strategy Backtest Report')
    lines.append('')
    lines.append(f'**Date run:** {date_str}  ')
    lines.append(f'**Pairs tested:** {len(pairs_tested)} / {len(PAIRS)}  ')
    if skipped_pairs:
        lines.append(f'**Pairs skipped (fetch error):** {", ".join(skipped_pairs)}  ')
    lines.append(f'**Candles per pair:** {LIMIT} × {INTERVAL}  ')
    lines.append(f'**Signal window:** candles[60 : n-12], walk-forward 12 candles  ')
    lines.append(f'**Decision criteria:** WR ≥ 60% AND EV > +0.10R  ')
    lines.append('')
    lines.append('---')
    lines.append('')

    for name, results, stats in [
        ('BB_RANGE (Bollinger Band Range)', bb_results, bb_stats),
        ('EMA_TREND_FOLLOW (EMA Pullback)', ema_results, ema_stats),
    ]:
        lines.append(f'## Strategy: {name}')
        lines.append('')
        lines.append('### Stats')
        lines.append('')
        lines.append('| Metric | Value |')
        lines.append('|--------|-------|')
        lines.append(f'| Total signals | {stats["total"]} |')
        lines.append(f'| Wins | {stats["wins"]} |')
        lines.append(f'| Losses | {stats["losses"]} |')
        lines.append(f'| Timeouts | {stats["timeouts"]} |')
        lines.append(f'| Win Rate (excl. timeouts) | {stats["wr_pct"]:.2f}% |')
        lines.append(f'| Avg Win R | +{stats["avg_win_r"]:.4f}R |')
        lines.append(f'| Avg Loss R | {stats["avg_loss_r"]:.4f}R |')
        lines.append(f'| EV / trade (all outcomes) | {stats["ev"]:+.4f}R |')
        lines.append(f'| **Decision** | **{stats["decision"]}** |')
        lines.append('')

        # Outcome breakdown by pair
        pair_map: dict[str, dict] = {}
        for r in results:
            p = r['pair']
            if p not in pair_map:
                pair_map[p] = {'W': 0, 'L': 0, 'T': 0}
            pair_map[p][r['outcome'][0]] += 1

        if pair_map:
            lines.append('### Per-Pair Breakdown')
            lines.append('')
            lines.append('| Pair | W | L | T | Total |')
            lines.append('|------|---|---|---|-------|')
            for p in sorted(pair_map):
                d = pair_map[p]
                lines.append(f'| {p} | {d["W"]} | {d["L"]} | {d["T"]} | {d["W"]+d["L"]+d["T"]} |')
            lines.append('')

        # Sample signals (up to 5)
        sample = results[:5]
        if sample:
            lines.append('### Sample Signals (first 5)')
            lines.append('')
            lines.append('| Pair | Type | Entry | SL | TP | RR | Outcome | R |')
            lines.append('|------|------|-------|----|----|-----|---------|---|')
            for r in sample:
                lines.append(
                    f'| {r["pair"]} | {r["type"]} | {r["entry"]:.6g} '
                    f'| {r["stopLoss"]:.6g} | {r["takeProfit"]:.6g} '
                    f'| {r["riskReward"]} | {r["outcome"]} | {r["R"]:+.2f} |'
                )
            lines.append('')
        lines.append('---')
        lines.append('')

    # Overall recommendation
    lines.append('## Overall Recommendation')
    lines.append('')
    deploy_list = []
    skip_list   = []
    for name, stats in [('BB_RANGE', bb_stats), ('EMA_TREND_FOLLOW', ema_stats)]:
        if stats['decision'] == 'DEPLOY':
            deploy_list.append(f'**{name}** (WR {stats["wr_pct"]:.1f}%, EV {stats["ev"]:+.4f}R)')
        else:
            skip_list.append(f'**{name}** (WR {stats["wr_pct"]:.1f}%, EV {stats["ev"]:+.4f}R)')

    if deploy_list:
        lines.append('**Ready to deploy:**')
        for item in deploy_list:
            lines.append(f'- {item}')
        lines.append('')
    if skip_list:
        lines.append('**Not ready (needs tuning):**')
        for item in skip_list:
            lines.append(f'- {item}')
        lines.append('')

    lines.append('*Report generated by backtest_new_strategies.py*')
    return '\n'.join(lines)


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    print('=' * 60)
    print('Backtest: BB_RANGE + EMA_TREND_FOLLOW')
    print('=' * 60)

    all_bb_results:  list[dict] = []
    all_ema_results: list[dict] = []
    pairs_tested:    list[str]  = []
    skipped_pairs:   list[str]  = []

    for idx, pair in enumerate(PAIRS):
        print(f'\n[{idx+1}/{len(PAIRS)}] {pair} — fetching {LIMIT} × {INTERVAL} candles ...')
        candles = fetch_candles(pair)
        time.sleep(0.1)

        if candles is None or len(candles) < START_IDX + WALK_FWD_CANDLES + 1:
            print(f'  Skipped (insufficient data or fetch error)')
            skipped_pairs.append(pair)
            continue

        pairs_tested.append(pair)
        n = len(candles)

        # ── BB_RANGE pass ─────────────────────────────────────────────────────
        bb_clear()   # clear module-level cooldown dict before each pair
        bb_pair_sigs = []
        i = START_IDX
        while i < n - WALK_FWD_CANDLES:
            bb_clear()   # reset cooldown so each candle slice is independent
            sigs = compute_bb_range_signals(
                candles[:i], pair, INTERVAL, btc_4h_change_pct=0.0
            )
            if sigs:
                result = evaluate_signal(sigs[0], candles, i - 1)
                bb_pair_sigs.append(result)
                i += SKIP_CANDLES
            else:
                i += 1

        print(f'  BB_RANGE  signals: {len(bb_pair_sigs)}')
        all_bb_results.extend(bb_pair_sigs)

        # ── EMA_TREND pass ────────────────────────────────────────────────────
        ema_clear()
        ema_pair_sigs = []
        i = START_IDX
        while i < n - WALK_FWD_CANDLES:
            ema_clear()
            sigs = compute_ema_trend_signals(candles[:i], pair, INTERVAL)
            if sigs:
                result = evaluate_signal(sigs[0], candles, i - 1)
                ema_pair_sigs.append(result)
                i += SKIP_CANDLES
            else:
                i += 1

        print(f'  EMA_TREND signals: {len(ema_pair_sigs)}')
        all_ema_results.extend(ema_pair_sigs)

    # ── Compute stats ─────────────────────────────────────────────────────────
    bb_stats  = compute_stats(all_bb_results)
    ema_stats = compute_stats(all_ema_results)

    print('\n' + '=' * 60)
    print('RESULTS SUMMARY')
    print('=' * 60)
    for name, stats in [('BB_RANGE', bb_stats), ('EMA_TREND', ema_stats)]:
        print(f'\n{name}:')
        print(f'  Signals : {stats["total"]}  |  W: {stats["wins"]}  L: {stats["losses"]}  T: {stats["timeouts"]}')
        print(f'  WR%%     : {stats["wr_pct"]:.2f}%%  (excl. timeouts)')
        print(f'  Avg Win  : +{stats["avg_win_r"]:.4f}R')
        print(f'  Avg Loss : {stats["avg_loss_r"]:.4f}R')
        print(f'  EV/trade : {stats["ev"]:+.4f}R')
        print(f'  Decision : {stats["decision"]}')

    # ── Write report ──────────────────────────────────────────────────────────
    date_str = datetime.datetime.utcnow().strftime('%Y-%m-%d %H:%M UTC')
    report   = build_report(
        date_str, pairs_tested, skipped_pairs,
        all_bb_results, all_ema_results,
        bb_stats, ema_stats,
    )

    os.makedirs(os.path.dirname(OUTPUT_MD), exist_ok=True)
    with open(OUTPUT_MD, 'w') as f:
        f.write(report)
    print(f'\nReport written → {OUTPUT_MD}')

    # Raw JSON for debugging
    with open(OUTPUT_JSON, 'w') as f:
        json.dump({'bb': all_bb_results, 'ema': all_ema_results}, f, indent=2)
    print(f'Raw JSON  → {OUTPUT_JSON}')

    return bb_stats, ema_stats


if __name__ == '__main__':
    main()
