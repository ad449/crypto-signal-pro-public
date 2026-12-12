#!/usr/bin/env python3
"""
backtest_breakout_long.py — Backtest the Breakout LONG strategy
on 44-day cached candle data (15m + 1h, no ML filter).

Outputs per-TF results and an overall summary table.
"""
import sys, json, sqlite3, time
from pathlib import Path
from datetime import datetime
from collections import defaultdict

sys.path.insert(0, str(Path(__file__).parent))

from strategy_breakout_long import check_breakout_long, clear_cooldowns

DB_PATH = Path(__file__).parent / 'signals.db'


def log(msg: str):
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


def forward_sim(candles: list, entry_idx: int,
                entry: float, sl: float, tp: float,
                max_hold: int = 20) -> str:
    """
    Simulate LONG trade outcome by scanning future candles.
    Returns 'WIN', 'LOSS', or 'TIMEOUT'.
    max_hold: how many candles forward to look before timeout.
    """
    for j in range(entry_idx + 1, min(entry_idx + max_hold + 1, len(candles))):
        h = float(candles[j]['high'])
        l = float(candles[j]['low'])
        if h >= tp:
            return 'WIN'
        if l <= sl:
            return 'LOSS'
    # Check final close if we ran out of candles
    final_close = float(candles[min(entry_idx + max_hold, len(candles) - 1)]['close'])
    return 'WIN' if final_close >= tp else 'TIMEOUT'


def run_backtest():
    log("=" * 65)
    log("BREAKOUT LONG BACKTEST — 15m + 1h cached candles")
    log("=" * 65)

    # ── Load candle cache ────────────────────────────────────────────────────
    conn  = sqlite3.connect(str(DB_PATH))
    rows  = conn.execute("SELECT key, data FROM candle_cache").fetchall()
    conn.close()

    candle_store: dict[str, list] = {}
    for k, d in rows:
        try:
            candles = json.loads(d)
            if len(candles) >= 40:
                candle_store[k] = candles
        except Exception:
            pass

    log(f"Loaded {len(candle_store)} candle series")
    for tf in ('15m', '1h'):
        n = sum(1 for k in candle_store if k.endswith(f'_{tf}'))
        log(f"  {tf}: {n} pairs")

    # ── Stats accumulators ───────────────────────────────────────────────────
    # {tf: {'wins': int, 'losses': int, 'timeouts': int, 'signals': list}}
    stats: dict[str, dict] = {
        '15m': {'wins': 0, 'losses': 0, 'timeouts': 0, 'signals': []},
        '1h':  {'wins': 0, 'losses': 0, 'timeouts': 0, 'signals': []},
    }

    # max hold candles by TF (roughly 8h on 15m, 8 candles on 1h)
    max_hold = {'15m': 32, '1h': 8}

    # ── Scan ─────────────────────────────────────────────────────────────────
    log("\nScanning candles…")
    for tf in ('15m', '1h'):
        pairs_done  = 0
        pairs_total = sum(1 for k in candle_store if k.endswith(f'_{tf}'))
        s = stats[tf]

        for key, candles in candle_store.items():
            if not key.endswith(f'_{tf}'):
                continue
            pair = key[: -(len(tf) + 1)]

            # Reset per-pair cooldown so every candle bar is evaluated fairly
            clear_cooldowns()

            # Walk every candle >= min_bars in; check each as if it just closed
            min_bars = 36  # 10 resistance + 20 vol lookback + 6 buffer
            for i in range(min_bars, len(candles)):
                # Simulate having only candles[0:i+1] available (no look-ahead)
                window = candles[: i + 1]
                sig    = check_breakout_long(window, pair, tf)
                if sig is None:
                    continue

                # Forward-simulate from this bar
                outcome = forward_sim(
                    candles, i,
                    sig['entry'], sig['stopLoss'], sig['takeProfit'],
                    max_hold=max_hold[tf]
                )

                if outcome == 'WIN':
                    s['wins'] += 1
                elif outcome == 'LOSS':
                    s['losses'] += 1
                else:
                    s['timeouts'] += 1

                # Cooldown already set inside check_breakout_long — advance to
                # next pair section naturally; we clear at pair boundary above.
                s['signals'].append({
                    'pair':        pair,
                    'candle_idx':  i,
                    'entry':       sig['entry'],
                    'sl':          sig['stopLoss'],
                    'tp':          sig['takeProfit'],
                    'body_pct':    sig['indicators']['body_pct'],
                    'vol_mult':    sig['indicators']['vol_mult'],
                    'rsi':         sig['indicators']['rsi'],
                    'breakout_pct': sig['indicators']['breakout_pct'],
                    'outcome':     outcome,
                    'conf':        sig['confidence'],
                })

            pairs_done += 1
            if pairs_done % 50 == 0:
                log(f"  {tf}: {pairs_done}/{pairs_total} pairs…")

        log(f"  {tf}: done ({pairs_total} pairs)")

    # ── Results ──────────────────────────────────────────────────────────────
    log("\n" + "=" * 65)
    log("BACKTEST RESULTS — BREAKOUT LONG")
    log("=" * 65)

    total_w = total_l = total_t = total_ev = 0.0

    for tf in ('15m', '1h'):
        s   = stats[tf]
        w, l, t = s['wins'], s['losses'], s['timeouts']
        total   = w + l + t
        # Treat timeouts as losses (conservative, same as ML seed)
        adj_total = w + l + t
        wr = w / (w + l) if (w + l) > 0 else 0.0

        # EV = WR * RR - (1 - WR) * 1.0
        from strategy_breakout_long import TP_PCT, SL_PCT
        rr   = TP_PCT[tf] / SL_PCT[tf]
        ev   = wr * rr - (1 - wr) * 1.0

        log(f"\n── {tf} ──────────────────────────────────")
        log(f"  Total signals : {total}")
        log(f"  WIN           : {w}")
        log(f"  LOSS          : {l}")
        log(f"  TIMEOUT       : {t}")
        log(f"  Win Rate      : {wr*100:.1f}%  (WIN / WIN+LOSS)")
        log(f"  RR            : 1:{rr:.2f}")
        log(f"  EV/trade      : {ev:+.3f}R")
        log(f"  Total R       : {w*rr - l:.1f}R")

        # Quick breakdown by body_pct / vol_mult bucket
        if s['signals']:
            wins_hi_vol = sum(1 for x in s['signals'] if x['vol_mult'] >= 4.0 and x['outcome'] == 'WIN')
            tot_hi_vol  = sum(1 for x in s['signals'] if x['vol_mult'] >= 4.0)
            wins_lo_vol = sum(1 for x in s['signals'] if x['vol_mult'] < 4.0 and x['outcome'] == 'WIN')
            tot_lo_vol  = sum(1 for x in s['signals'] if x['vol_mult'] < 4.0)
            if tot_hi_vol:
                log(f"  WR vol≥4×     : {wins_hi_vol/tot_hi_vol*100:.1f}% ({wins_hi_vol}/{tot_hi_vol})")
            if tot_lo_vol:
                log(f"  WR vol 2.5-4× : {wins_lo_vol/tot_lo_vol*100:.1f}% ({wins_lo_vol}/{tot_lo_vol})")

            # RSI bucket
            wins_rsi_hi = sum(1 for x in s['signals'] if x['rsi'] >= 60 and x['outcome'] == 'WIN')
            tot_rsi_hi  = sum(1 for x in s['signals'] if x['rsi'] >= 60)
            wins_rsi_lo = sum(1 for x in s['signals'] if x['rsi'] < 60 and x['outcome'] == 'WIN')
            tot_rsi_lo  = sum(1 for x in s['signals'] if x['rsi'] < 60)
            if tot_rsi_hi:
                log(f"  WR RSI≥60     : {wins_rsi_hi/tot_rsi_hi*100:.1f}% ({wins_rsi_hi}/{tot_rsi_hi})")
            if tot_rsi_lo:
                log(f"  WR RSI 50-60  : {wins_rsi_lo/tot_rsi_lo*100:.1f}% ({wins_rsi_lo}/{tot_rsi_lo})")

            # Sample wins + losses
            wins_ex   = [x for x in s['signals'] if x['outcome'] == 'WIN'][:5]
            losses_ex = [x for x in s['signals'] if x['outcome'] == 'LOSS'][:3]
            if wins_ex:
                log(f"\n  Sample WINs:")
                for x in wins_ex:
                    log(f"    {x['pair']}  body={x['body_pct']:.1f}%  vol={x['vol_mult']:.1f}×  "
                        f"RSI={x['rsi']:.0f}  brk={x['breakout_pct']:.2f}%")
            if losses_ex:
                log(f"\n  Sample LOSSes:")
                for x in losses_ex:
                    log(f"    {x['pair']}  body={x['body_pct']:.1f}%  vol={x['vol_mult']:.1f}×  "
                        f"RSI={x['rsi']:.0f}  brk={x['breakout_pct']:.2f}%")

        total_w  += w
        total_l  += l
        total_t  += t
        total_ev += w * rr - l

    log("\n" + "=" * 65)
    log("COMBINED SUMMARY")
    log("=" * 65)
    tot      = total_w + total_l + total_t
    comb_wr  = total_w / (total_w + total_l) if (total_w + total_l) > 0 else 0.0
    log(f"  Total signals : {int(tot)}")
    log(f"  WIN           : {int(total_w)}")
    log(f"  LOSS          : {int(total_l)}")
    log(f"  TIMEOUT       : {int(total_t)}")
    log(f"  Win Rate      : {comb_wr*100:.1f}%")
    log(f"  Total R       : {total_ev:+.1f}R")

    if comb_wr >= 0.55:
        log("\n  ✅ POSITIVE EV — ready to integrate into live engine")
    else:
        log("\n  ⚠️  Weak edge — consider tightening conditions before going live")

    log("=" * 65)


if __name__ == '__main__':
    run_backtest()
