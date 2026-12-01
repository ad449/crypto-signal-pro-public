#!/usr/bin/env python3
"""
backtest_ml_seed.py — Run all strategies on cached candle data,
forward-simulate outcomes, save to DB as source='backtest',
retrain the ML model, then show ML vs no-ML comparison.

Steps:
  1. Load 44-day cached candles (4h + 6h + 1h series)
  2. Run every strategy on every candle
  3. Forward-simulate: WIN if TP hit in next 20 candles, LOSS if SL hit
  4. Save resolved signals to signals table with source='backtest'
  5. Retrain ML model on this data
  6. Compare: strategy WR with ML vs without ML
"""
import sys, json, sqlite3, time, uuid, numpy as np, talib
from pathlib import Path
from datetime import datetime
from collections import defaultdict

sys.path.insert(0, str(Path(__file__).parent))

from strategy_rsi_confluence       import compute_signals
from strategy_ema_pullback         import compute_ema_pullback_signals
from strategy_ema_pullback_bear    import compute_ema_pullback_bear_signals
from strategy_pump_reversal        import compute_pump_reversal_signals
from strategy_mtf_short            import compute_mtf_short_signals

DB_PATH = Path(__file__).parent / 'signals.db'

def log(msg):
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)

def record(results, strat, outcome, saved):
    pass  # replaced by inline process() helper


def forward_sim(candles, entry_idx, entry, sl, tp, is_long, max_hold=20):
    """Returns 'WIN' or 'LOSS'."""
    sl_dist = abs(entry - sl)
    if sl_dist <= 0:
        return None
    for j in range(entry_idx + 1, min(entry_idx + max_hold + 1, len(candles))):
        h, l = candles[j]['high'], candles[j]['low']
        if is_long:
            if h >= tp: return 'WIN'
            if l <= sl: return 'LOSS'
        else:
            if l <= tp: return 'WIN'
            if h >= sl: return 'LOSS'
    # Timeout — treat as LOSS (conservative)
    final = candles[min(entry_idx + max_hold, len(candles)-1)]['close']
    if is_long:
        return 'WIN' if final >= tp else 'LOSS'
    else:
        return 'WIN' if final <= tp else 'LOSS'

def save_backtest_signal(sig: dict, outcome: str):
    """Save a backtest signal with resolved outcome directly to DB."""

    # Sanitize indicators — convert numpy types to Python native
    def sanitize(obj):
        if isinstance(obj, dict):
            return {k: sanitize(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [sanitize(v) for v in obj]
        if isinstance(obj, (bool,)):
            return bool(obj)
        try:
            import numpy as np
            if isinstance(obj, (np.bool_,)):     return bool(obj)
            if isinstance(obj, (np.integer,)):   return int(obj)
            if isinstance(obj, (np.floating,)):  return float(obj)
            if isinstance(obj, (np.ndarray,)):   return obj.tolist()
        except Exception:
            pass
        return obj

    sig_clean = sanitize(sig)
    conn = sqlite3.connect(str(DB_PATH))
    try:
        # Check for exact duplicate
        existing = conn.execute(
            "SELECT id FROM signals WHERE pair=? AND timeframe=? AND type=? "
            "AND candle_time=? AND source='backtest'",
            (sig_clean['pair'], sig_clean['timeframe'], sig_clean['type'], sig_clean['candleTime'])
        ).fetchone()
        if existing:
            conn.close()
            return False

        conn.execute("""
            INSERT OR IGNORE INTO signals
            (id, pair, timeframe, type, tier, confidence,
             entry, stop_loss, take_profit, risk_reward,
             trail_activate, trail_distance,
             reasons, indicators, timestamp, candle_time,
             status, source, close_price, closed_at, rr_achieved)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """, (
            sig_clean['id'],
            sig_clean['pair'],
            sig_clean['timeframe'],
            sig_clean['type'],
            sig_clean.get('tier', 'NORMAL'),
            sig_clean['confidence'],
            sig_clean['entry'],
            sig_clean['stopLoss'],
            sig_clean['takeProfit'],
            sig_clean['riskReward'],
            sig_clean.get('trailActivate'),
            sig_clean.get('trailDistance'),
            json.dumps(sig_clean.get('reasons', [])),
            json.dumps(sig_clean.get('indicators', {})),
            sig_clean['timestamp'],
            sig_clean['candleTime'],
            outcome,
            'backtest',
            sig_clean['entry'],
            sig_clean['timestamp'],
            sig_clean['riskReward'] if outcome == 'WIN' else -1.0,
        ))
        conn.commit()
        return True
    except Exception as e:
        log(f"  Save error: {e}")
        return False
    finally:
        conn.close()

def main():
    log("="*65)
    log("BACKTEST ML SEED — All strategies on cached candle data")
    log("="*65)

    # ── Load cached candles ───────────────────────────────────────────────────
    conn = sqlite3.connect(str(DB_PATH))
    cur  = conn.cursor()
    cur.execute("SELECT key, data FROM candle_cache")
    rows = cur.fetchall()
    conn.close()

    candle_store = {}
    for k, d in rows:
        try:
            candles = json.loads(d)
            if len(candles) >= 60:
                candle_store[k] = candles
        except:
            pass

    log(f"Loaded {len(candle_store)} candle series from cache")

    tfs = defaultdict(int)
    for k in candle_store:
        if '_' in k:
            tfs[k.rsplit('_',1)[1]] += 1
    for tf, n in sorted(tfs.items()):
        log(f"  {tf}: {n} pairs")

    # ── Clear existing backtest signals ───────────────────────────────────────
    conn = sqlite3.connect(str(DB_PATH))
    cur  = conn.cursor()
    cur.execute("DELETE FROM signals WHERE source='backtest'")
    deleted = cur.rowcount
    conn.commit()
    conn.close()
    log(f"\nCleared {deleted} existing backtest signals")
    log("Running strategies on all pairs...\n")

    results = defaultdict(lambda: {'wins': 0, 'losses': 0, 'saved': 0})
    total_saved = 0
    pairs_processed = 0

    all_pairs = sorted(set(k.rsplit('_',1)[0] for k in candle_store if '_' in k))

    def process(strat, sig, candles, entry_idx, is_long, max_hold=20):
        """Run forward sim and save. Returns True if saved."""
        nonlocal total_saved
        outcome = forward_sim(candles, entry_idx, sig['entry'],
                               sig['stopLoss'], sig['takeProfit'], is_long, max_hold)
        if not outcome: return
        sig['id']        = str(uuid.uuid4())
        sig['timestamp'] = candles[entry_idx]['time'] * 1000
        saved = save_backtest_signal(sig, outcome)
        if outcome == 'WIN': results[strat]['wins']   += 1
        else:                results[strat]['losses'] += 1
        if saved:
            results[strat]['saved'] += 1
            total_saved += 1

    for pair in all_pairs:
        pairs_processed += 1

        # ── 1. RSI Confluence (4h + 6h) ───────────────────────────────────────
        for tf in ['4h', '6h']:
            candles = candle_store.get(f"{pair}_{tf}", [])
            if len(candles) < 110: continue
            for i in range(100, len(candles) - 20):
                try:
                    sigs = compute_signals(candles[:i+1], pair, tf,
                                           candles_5m=None, mode='short')
                except: continue
                for sig in sigs:
                    if sig['confidence'] < 60: continue
                    process('RSI_Confluence', sig, candles, i, sig['type']=='LONG')

        # ── 2. EMA Bull Pullback (4h + 6h) ────────────────────────────────────
        for tf in ['4h', '6h']:
            candles = candle_store.get(f"{pair}_{tf}", [])
            if len(candles) < 110: continue
            for i in range(100, len(candles) - 20):
                try:
                    sigs = compute_ema_pullback_signals(candles[:i+1], pair, tf,
                                                        btc_bullish=True)
                except: continue
                for sig in sigs:
                    if sig['confidence'] < 60: continue
                    process('EMA_Bull_PB', sig, candles, i, True)

        # ── 3. EMA Bear Pullback (4h + 6h) ────────────────────────────────────
        for tf in ['4h', '6h']:
            candles = candle_store.get(f"{pair}_{tf}", [])
            if len(candles) < 110: continue
            for i in range(100, len(candles) - 20):
                try:
                    sigs = compute_ema_pullback_bear_signals(candles[:i+1], pair, tf,
                                                              btc_bearish=True)
                except: continue
                for sig in sigs:
                    if sig['confidence'] < 60: continue
                    process('EMA_Bear_PB', sig, candles, i, False)

        # ── 4. Pump Exhaustion SHORT (4h) ─────────────────────────────────────
        candles_4h = candle_store.get(f"{pair}_4h", [])
        if len(candles_4h) >= 60:
            for i in range(50, len(candles_4h) - 12):
                try:
                    sigs = compute_pump_reversal_signals(candles_4h[:i+1], pair, '4h')
                except: continue
                for sig in sigs:
                    if sig['confidence'] < 60: continue
                    process('Pump_Exhaustion', sig, candles_4h, i, False, 12)

        # ── 5. MTF Short (1h entry + 4h filter) ───────────────────────────────
        candles_1h = candle_store.get(f"{pair}_1h", [])
        candles_4h = candle_store.get(f"{pair}_4h", [])
        if len(candles_1h) >= 60 and len(candles_4h) >= 60:
            for i in range(60, len(candles_1h) - 25):
                ct = candles_1h[i]['time']
                c4h_slice = [c for c in candles_4h if c['time'] <= ct]
                if len(c4h_slice) < 60: continue
                try:
                    sigs = compute_mtf_short_signals(candles_1h[:i+1], c4h_slice, pair)
                except: continue
                for sig in sigs:
                    if sig['confidence'] < 60: continue
                    process('MTF_Short', sig, candles_1h, i, False, 25)

        if pairs_processed % 50 == 0 or pairs_processed == len(all_pairs):
            log(f"  {pairs_processed}/{len(all_pairs)} pairs | {total_saved} signals saved")

    # ── Print strategy results ────────────────────────────────────────────────
    log(f"\n{'='*65}")
    log("BACKTEST RESULTS (before ML filter)")
    log(f"{'='*65}")
    log(f"{'STRATEGY':<22} {'SAVED':>6} {'WINS':>6} {'LOSSES':>7} {'WR':>7}")
    log("-"*55)
    grand_saved = grand_wins = grand_losses = 0
    for strat, r in results.items():
        s = r['saved']; w = r['wins']; l = r['losses']
        wr = w/(w+l)*100 if w+l > 0 else 0
        grand_saved += s; grand_wins += w; grand_losses += l
        log(f"  {strat:<20} {s:>6} {w:>6} {l:>7} {wr:>6.1f}%")
    overall_wr = grand_wins/(grand_wins+grand_losses)*100 if grand_wins+grand_losses > 0 else 0
    log(f"  {'TOTAL':<20} {grand_saved:>6} {grand_wins:>6} {grand_losses:>7} {overall_wr:>6.1f}%")

    if grand_saved < 50:
        log(f"\n⚠️  Only {grand_saved} signals — need 50+ for ML to train.")
        log("   Not enough data in 44-day cache. ML will stay untrained.")
        return

    # ── Retrain ML model ──────────────────────────────────────────────────────
    log(f"\n{'='*65}")
    log("RETRAINING ML MODEL")
    log(f"{'='*65}")

    from ml_scorer import train_model, get_ml_stats
    trained = train_model()
    stats   = get_ml_stats()
    samples = stats.get('training_samples', 0)
    oob     = stats.get('oob_score', 0.0)
    if trained:
        log(f"✅ ML trained on {samples} samples  OOB accuracy={oob:.3f}")
    else:
        log(f"❌ ML training failed (need 50+ samples, have {samples})")
        return

    # ── Compare ML vs no-ML ───────────────────────────────────────────────────
    log(f"\n{'='*65}")
    log("ML vs NO-ML COMPARISON")
    log(f"{'='*65}")

    from ml_scorer import is_signal_approved

    conn = sqlite3.connect(str(DB_PATH))
    cur  = conn.cursor()
    cur.execute("""
        SELECT indicators, entry, stop_loss, take_profit, risk_reward,
               confidence, tier, timeframe, type, status, reasons, source, id,
               pair, candle_time
        FROM signals
        WHERE source='backtest' AND status IN ('WIN','LOSS') AND confidence >= 60
    """)
    all_sigs = cur.fetchall()
    conn.close()

    no_ml_wins = no_ml_losses = 0
    ml_wins    = ml_losses    = 0
    ml_blocked = 0

    strat_ml    = defaultdict(lambda: {'w':0,'l':0,'blocked':0})
    strat_no_ml = defaultdict(lambda: {'w':0,'l':0})

    ML_THRESH = {'4h': 0.60, '6h': 0.60, '1h': 0.56, '15m': 0.56}

    for row in all_sigs:
        ind_raw, entry, sl, tp, rr, conf, tier, tf, stype, outcome, reasons_raw, source, sid, pair, ct = row
        try:   ind     = json.loads(ind_raw) if ind_raw else {}
        except: ind    = {}
        try:   reasons = json.loads(reasons_raw) if reasons_raw else []
        except: reasons = []

        sig = {
            'id': sid, 'pair': pair, 'timeframe': tf, 'type': stype,
            'tier': tier, 'confidence': conf, 'entry': entry,
            'stopLoss': sl, 'takeProfit': tp, 'riskReward': rr,
            'candleTime': ct, 'timestamp': int(time.time()*1000),
            'indicators': ind, 'reasons': reasons,
        }

        # Detect strategy name
        strat = ind.get('setup_type', ind.get('strategy', 'UNKNOWN'))

        # No-ML result
        is_win = outcome == 'WIN'
        if is_win: no_ml_wins   += 1; strat_no_ml[strat]['w'] += 1
        else:      no_ml_losses += 1; strat_no_ml[strat]['l'] += 1

        # ML-filtered result
        thresh = ML_THRESH.get(tf, 0.56)
        try:
            _, ml_score, _ = is_signal_approved(sig)
        except:
            ml_score = 0.5

        if ml_score >= thresh:
            if is_win: ml_wins   += 1; strat_ml[strat]['w'] += 1
            else:      ml_losses += 1; strat_ml[strat]['l'] += 1
        else:
            ml_blocked += 1
            strat_ml[strat]['blocked'] += 1

    total_no_ml = no_ml_wins + no_ml_losses
    total_ml    = ml_wins + ml_losses
    no_ml_wr    = no_ml_wins / max(total_no_ml, 1) * 100
    ml_wr       = ml_wins    / max(total_ml,    1) * 100

    log(f"\n{'':>30} {'NO ML':>12} {'WITH ML':>12}")
    log(f"  {'Total signals':<28} {total_no_ml:>12} {total_ml:>12}")
    log(f"  {'Wins':<28} {no_ml_wins:>12} {ml_wins:>12}")
    log(f"  {'Losses':<28} {no_ml_losses:>12} {ml_losses:>12}")
    log(f"  {'Win Rate':<28} {no_ml_wr:>11.1f}% {ml_wr:>11.1f}%")
    log(f"  {'ML blocked':<28} {'—':>12} {ml_blocked:>12}")
    log(f"  {'Block rate':<28} {'—':>12} {ml_blocked/max(total_no_ml,1)*100:>11.0f}%")

    improvement = ml_wr - no_ml_wr
    flag = "✅ ML IMPROVES" if improvement > 1 else ("⚠️ MARGINAL" if improvement > 0 else "❌ ML HURTS")
    log(f"\n  {flag}: WR {no_ml_wr:.1f}% → {ml_wr:.1f}% ({improvement:+.1f}%)")

    # Per-strategy breakdown
    all_strats = sorted(set(list(strat_ml.keys()) + list(strat_no_ml.keys())))
    if all_strats:
        log(f"\n  {'STRATEGY':<30} {'NO_ML_WR':>10} {'ML_WR':>10} {'BLOCKED':>9}")
        log("  " + "-"*62)
        for strat in all_strats:
            nm = strat_no_ml[strat]; ml = strat_ml[strat]
            nm_total = nm['w']+nm['l']; ml_total = ml['w']+ml['l']
            if nm_total < 3: continue
            nm_wr = nm['w']/nm_total*100 if nm_total else 0
            ml_wr_s = ml['w']/ml_total*100 if ml_total else 0
            diff = ml_wr_s - nm_wr
            flag2 = "✅" if diff > 1 else ("⚠️" if diff >= -1 else "❌")
            log(f"  {flag2} {strat:<29} {nm_wr:>9.1f}% {ml_wr_s:>9.1f}% {ml['blocked']:>9}")

    log(f"\n{'='*65}")
    log("DONE — ML model retrained and comparison complete")
    log(f"{'='*65}")
    log(f"Total backtest signals saved to DB: {grand_saved}")
    log(f"ML model OOB accuracy: {stats.get('oob_score', 0):.3f}")
    log(f"ML improvement: {improvement:+.1f}% WR")


if __name__ == '__main__':
    main()
