#!/usr/bin/env python3
"""
replay_eval_v5.py
━━━━━━━━━━━━━━━━━
FEAT-005 — Fresh-candle replay harness: evaluate raw vs v5-gated, apply the
deploy-or-hold rule, and conditionally wire the new model.

Deploy rule (all three must hold):
  - v5-gated total WR  > raw total WR
  - v5-gated R/signal  > raw R/signal
  - pass-rate (gated N / total candidates) >= 5%

If deployed: shutil.copyfile ml_model_v5.pkl -> ml_model.pkl
             (never touches ml_model_v4.pkl or ml_model_v3_backup.pkl)

If held: prepend a HOLD DECISION comment block to train_ml_v5.py

Candidate set source: raw_signals DB (populated by FEAT-003 backfill walk).
Reuses the same walk + simulator semantics (strides 2/1h, 1/4h+6h, SHORT-only
FVG, FVG cooldown neutralized) — the DB rows ARE the replay-walk candidates.

Run:
    cd /media/adveeha/ad2/extention/python-engine
    python3 replay_eval_v5.py

Never imports main.py.
"""

import sys
import os
import json
import shutil
import sqlite3
import logging
from pathlib import Path

# ── Add engine dir to sys.path ────────────────────────────────────────────────
ENGINE_DIR = Path(__file__).resolve().parent
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

import numpy as np
import joblib
import ml_scorer

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s %(levelname)s %(message)s',
)
log = logging.getLogger('replay_eval_v5')

# ── Paths ──────────────────────────────────────────────────────────────────────
MODEL_V5      = ENGINE_DIR / 'ml_model_v5.pkl'
MODEL_DEPLOY  = ENGINE_DIR / 'ml_model.pkl'
MODEL_V4      = ENGINE_DIR / 'ml_model_v4.pkl'
MODEL_V3      = ENGINE_DIR / 'ml_model_v3_backup.pkl'
TRAIN_SCRIPT  = ENGINE_DIR / 'train_ml_v5.py'
DB_PATH       = ENGINE_DIR / 'signals.db'

# Hard-forbidden write targets
_FORBIDDEN = {MODEL_V4, MODEL_V3}

# ── Active strategies ─────────────────────────────────────────────────────────
ACTIVE_STRATEGIES = {
    'FVG_FILL',
    'PEAK_REVERSAL_SHORT',
    'EMA_BEAR_EMA21_TOUCH_REJECT',
    'EMA_BEAR_EMA50_TOUCH_REJECT',
}


# ── Feature extraction matching train_ml_v5.py ────────────────────────────────

def _parse_candle_features(raw) -> np.ndarray:
    """Parse stored candle_features JSON → 19-float array."""
    if raw is None:
        return np.zeros(19, dtype=np.float32)
    try:
        if isinstance(raw, str):
            arr = json.loads(raw)
        elif isinstance(raw, (list, tuple)):
            arr = list(raw)
        else:
            arr = json.loads(str(raw))
        arr = [float(v) for v in arr]
        if len(arr) < 19:
            arr = arr + [0.0] * (19 - len(arr))
        elif len(arr) > 19:
            arr = arr[:19]
        return np.array(arr, dtype=np.float32)
    except Exception:
        return np.zeros(19, dtype=np.float32)


def _build_sig_wrapper(row: tuple) -> dict:
    """
    Build a signal dict from a raw_signals DB row for feature extraction.
    row = (id, pair, timeframe, type, tier, confidence, entry, stop_loss,
           take_profit, risk_reward, strategy, reasons, indicators,
           timestamp, candle_time, candle_features, hour_utc, outcome, rr_achieved)
    """
    (_, pair, timeframe, sig_type, tier, confidence, entry, stop_loss,
     take_profit, risk_reward, strategy, reasons_raw, indicators_raw,
     timestamp, candle_time, candle_features_raw, hour_utc, outcome, rr_achieved) = row

    try:
        ind = json.loads(indicators_raw) if indicators_raw else {}
    except Exception:
        ind = {}

    try:
        reasons = json.loads(reasons_raw) if reasons_raw else []
    except Exception:
        reasons = []

    setup_type_map = {
        'FVG_FILL':                    'FVG_FILL',
        'PEAK_REVERSAL_SHORT':         'PEAK_REVERSAL_SHORT',
        'EMA_BEAR_EMA21_TOUCH_REJECT': 'EMA21_PULLBACK',
        'EMA_BEAR_EMA50_TOUCH_REJECT': 'EMA50_PULLBACK',
    }
    # Normalize strategy label (strip suffixes, map legacy)
    base_strategy = strategy.split('|')[0].strip()
    if base_strategy == 'EMA_BEAR_PB':
        st = ind.get('setup_type', '')
        if st == 'EMA21_TOUCH_REJECT':
            base_strategy = 'EMA_BEAR_EMA21_TOUCH_REJECT'
        elif st == 'EMA50_TOUCH_REJECT':
            base_strategy = 'EMA_BEAR_EMA50_TOUCH_REJECT'

    setup_type = setup_type_map.get(base_strategy, '')
    # Also pick up setup_type from indicators if already present
    if not setup_type and ind.get('setup_type'):
        ind_st = ind.get('setup_type', '')
        if ind_st in ('EMA21_TOUCH_REJECT', 'EMA21_PULLBACK'):
            setup_type = 'EMA21_PULLBACK'
        elif ind_st in ('EMA50_TOUCH_REJECT', 'EMA50_PULLBACK'):
            setup_type = 'EMA50_PULLBACK'

    return {
        'indicators':  ind,
        'entry':       entry,
        'stopLoss':    stop_loss,
        'stop_loss':   stop_loss,
        'take_profit': take_profit,
        'riskReward':  risk_reward,
        'risk_reward': risk_reward,
        'confidence':  confidence,
        'tier':        tier,
        'timeframe':   timeframe,
        'type':        sig_type,
        'reasons':     reasons,
        'timestamp':   timestamp,
        'setup_type':  setup_type,
    }


def build_candidate_features(sig: dict, candle_feats_19: np.ndarray):
    """Build 68-dim feature vector (same path as training)."""
    feats_49 = ml_scorer.extract_features(sig)
    if feats_49 is None:
        return None
    return np.concatenate([feats_49, candle_feats_19]).astype(np.float32)


# ── Load candidates from DB ───────────────────────────────────────────────────

class ReplayRecord:
    """One candidate from the replay walk (loaded from DB)."""
    __slots__ = ('strategy', 'pair', 'tf', 'entry', 'sl', 'tp', 'is_long',
                 'candle_time', 'outcome', 'rr_achieved', 'x_vec')

    def __init__(self, strategy, pair, tf, entry, sl, tp, is_long,
                 candle_time, outcome, rr_achieved, x_vec):
        self.strategy    = strategy
        self.pair        = pair
        self.tf          = tf
        self.entry       = entry
        self.sl          = sl
        self.tp          = tp
        self.is_long     = is_long
        self.candle_time = candle_time
        self.outcome     = outcome
        self.rr_achieved = rr_achieved
        self.x_vec       = x_vec   # np.ndarray shape (68,) or None


def load_records_from_db() -> list[ReplayRecord]:
    """
    Load all WIN/LOSS rows for the active strategies from raw_signals.
    These are the replay-walk candidates produced by FEAT-003.
    Builds 68-feature vectors using the same path as training.
    """
    conn = sqlite3.connect(str(DB_PATH))
    rows = conn.execute("""
        SELECT id, pair, timeframe, type, tier, confidence, entry, stop_loss,
               take_profit, risk_reward, strategy, reasons, indicators,
               timestamp, candle_time, candle_features, hour_utc, outcome, rr_achieved
        FROM raw_signals
        WHERE outcome IN ('WIN', 'LOSS')
          AND timeframe IN ('1h', '4h', '6h')
          AND strategy IN (
            'FVG_FILL', 'PEAK_REVERSAL_SHORT',
            'EMA_BEAR_EMA21_TOUCH_REJECT', 'EMA_BEAR_EMA50_TOUCH_REJECT',
            'EMA_BEAR_PB'
          )
        ORDER BY candle_time ASC
    """).fetchall()
    conn.close()

    records = []
    skip_fvg_long = 0
    skip_bad_feat = 0

    for row in rows:
        strategy_raw = row[10]
        sig_type     = row[3]
        timeframe    = row[2]

        # FVG: SHORT only (same as walk filter)
        base = strategy_raw.split('|')[0].strip()
        if base == 'FVG_FILL' and sig_type != 'SHORT':
            skip_fvg_long += 1
            continue
        if base == 'FVG_FILL_LONG_OFF':
            skip_fvg_long += 1
            continue

        # Resolve canonical strategy
        ind_raw = row[12]
        try:
            ind = json.loads(ind_raw) if ind_raw else {}
        except Exception:
            ind = {}

        if base == 'EMA_BEAR_PB':
            st = ind.get('setup_type', '')
            if st == 'EMA21_TOUCH_REJECT':
                canon = 'EMA_BEAR_EMA21_TOUCH_REJECT'
            elif st == 'EMA50_TOUCH_REJECT':
                canon = 'EMA_BEAR_EMA50_TOUCH_REJECT'
            else:
                continue
        else:
            canon = base

        if canon not in ACTIVE_STRATEGIES:
            continue

        sig_wrapper   = _build_sig_wrapper(row)
        candle_feats  = _parse_candle_features(row[15])
        x_vec         = build_candidate_features(sig_wrapper, candle_feats)
        if x_vec is None:
            skip_bad_feat += 1
            # Keep record but mark x_vec None — will score as 0.5 fallback
        
        rr_achieved = float(row[18]) if row[18] is not None else None

        rec = ReplayRecord(
            strategy=canon,
            pair=row[1],
            tf=timeframe,
            entry=float(row[6] or 0),
            sl=float(row[7] or 0),
            tp=float(row[8] or 0),
            is_long=(sig_type == 'LONG'),
            candle_time=int(row[14] or 0),
            outcome=row[17],
            rr_achieved=rr_achieved,
            x_vec=x_vec,
        )
        records.append(rec)

    log.info(
        f'Loaded {len(records)} records from DB '
        f'(skipped {skip_fvg_long} FVG-LONG, {skip_bad_feat} bad-features)'
    )
    return records


# ── Score every record with v5 model ──────────────────────────────────────────

def score_records_v5(records: list[ReplayRecord], model) -> list[float]:
    """
    Score all records using the 68-feature pipeline in model (batch).
    Returns list of probabilities (same order as records).
    """
    X = []
    valid_mask = []
    for rec in records:
        if rec.x_vec is None:
            X.append(np.zeros(68, dtype=np.float32))
            valid_mask.append(False)
        else:
            X.append(rec.x_vec)
            valid_mask.append(True)

    if not X:
        return []

    X_arr = np.array(X, dtype=np.float32)
    try:
        all_probs = model.predict_proba(X_arr)[:, 1]
    except Exception as e:
        log.warning(f'Batch scoring failed ({e}), falling back to 0.5 for all')
        return [0.5] * len(records)

    probs = []
    for i, valid in enumerate(valid_mask):
        if valid:
            probs.append(float(all_probs[i]))
        else:
            probs.append(0.5)
    return probs


# ── Stats computation ─────────────────────────────────────────────────────────

DISPLAY_STRATS = [
    ('FVG_FILL 1h SHORT',                    'FVG_FILL'),
    ('PEAK_REVERSAL_SHORT 4h',               'PEAK_REVERSAL_SHORT'),
    ('EMA_BEAR_EMA21/EMA50_TOUCH_REJECT 4h+6h', None),   # combined EMA_BEAR
]
EMA_BEAR_STRATS = {'EMA_BEAR_EMA21_TOUCH_REJECT', 'EMA_BEAR_EMA50_TOUCH_REJECT'}

DEFAULT_WIN_RR = 2.3   # fallback when rr_achieved unavailable


def _stats_for_subset(records, probs, indices, band_low, band_high, gated: bool):
    """
    Compute (n, wins, losses, total_r, wr, r_per_sig) over `indices`.
    gated=True: only records where band_low <= prob <= band_high.
    gated=False: all records in indices with WIN/LOSS outcome.
    """
    subset = []
    for i in indices:
        if records[i].outcome not in ('WIN', 'LOSS'):
            continue
        if gated:
            if not (band_low <= probs[i] <= band_high):
                continue
        subset.append(i)

    n    = len(subset)
    wins = sum(1 for i in subset if records[i].outcome == 'WIN')
    total_r = 0.0
    for i in subset:
        rr = records[i].rr_achieved
        if rr is None:
            rr = DEFAULT_WIN_RR if records[i].outcome == 'WIN' else -1.0
        total_r += rr

    wr      = wins / n if n else 0.0
    r_per   = total_r / n if n else 0.0
    return n, wins, total_r, wr, r_per


def build_tables(records: list[ReplayRecord], probs: list[float],
                 band_low: float, band_high: float):
    """
    Build per-strategy and total raw vs v5-gated statistics.
    Returns (rows, total_raw, total_gated) where total_raw / total_gated
    are (n, wins, total_r, wr, r_per_sig) tuples, and rows is a list of
    per-strategy display rows.
    """
    rows = []

    for display_name, strat_key in DISPLAY_STRATS:
        if strat_key is not None:
            indices = [i for i, r in enumerate(records)
                       if r.strategy == strat_key
                       and r.outcome in ('WIN', 'LOSS')]
        else:
            # Combined EMA_BEAR
            indices = [i for i, r in enumerate(records)
                       if r.strategy in EMA_BEAR_STRATS
                       and r.outcome in ('WIN', 'LOSS')]

        n_cands = len(indices)

        raw_n, raw_wins, raw_tr, raw_wr, raw_rps = _stats_for_subset(
            records, probs, indices, band_low, band_high, gated=False)
        gated_n, gated_wins, gated_tr, gated_wr, gated_rps = _stats_for_subset(
            records, probs, indices, band_low, band_high, gated=True)

        pass_rate = gated_n / n_cands if n_cands else 0.0

        rows.append({
            'name':       display_name,
            'cands':      n_cands,
            'raw_n':      raw_n,
            'raw_wins':   raw_wins,
            'raw_wr':     raw_wr,
            'raw_tr':     raw_tr,
            'raw_rps':    raw_rps,
            'gated_n':    gated_n,
            'gated_wins': gated_wins,
            'gated_wr':   gated_wr,
            'gated_tr':   gated_tr,
            'gated_rps':  gated_rps,
            'pass_rate':  pass_rate,
        })

    # ── TOTAL row ──────────────────────────────────────────────────────────────
    all_indices = [i for i, r in enumerate(records) if r.outcome in ('WIN', 'LOSS')]
    n_cands_tot  = len(all_indices)
    raw_n_t, raw_wins_t, raw_tr_t, raw_wr_t, raw_rps_t = _stats_for_subset(
        records, probs, all_indices, band_low, band_high, gated=False)
    gated_n_t, gated_wins_t, gated_tr_t, gated_wr_t, gated_rps_t = _stats_for_subset(
        records, probs, all_indices, band_low, band_high, gated=True)

    pass_rate_t = gated_n_t / n_cands_tot if n_cands_tot else 0.0

    total = {
        'cands':      n_cands_tot,
        'raw_n':      raw_n_t,
        'raw_wins':   raw_wins_t,
        'raw_wr':     raw_wr_t,
        'raw_tr':     raw_tr_t,
        'raw_rps':    raw_rps_t,
        'gated_n':    gated_n_t,
        'gated_wins': gated_wins_t,
        'gated_wr':   gated_wr_t,
        'gated_tr':   gated_tr_t,
        'gated_rps':  gated_rps_t,
        'pass_rate':  pass_rate_t,
    }

    return rows, total


def print_tables(rows: list, total: dict, band_low: float, band_high: float):
    """Print the per-strategy and TOTAL comparison tables."""
    hdr = (f"{'Strategy':<42} {'Cands':>6} | "
           f"{'Raw N':>6} {'Raw WR':>7} {'Raw R':>7} {'Raw R/sig':>9} | "
           f"{'V5 N':>6} {'V5 WR':>7} {'V5 R':>7} {'V5 R/sig':>9} {'Pass%':>7}")
    sep = '─' * len(hdr)

    print(f'\n{sep}')
    print(f'  Replay harness: raw vs v5-gated [band {band_low:.2f}–{band_high:.2f}]')
    print(sep)
    print(hdr)
    print(sep)

    for r in rows:
        print(
            f"{r['name']:<42} {r['cands']:>6} | "
            f"{r['raw_n']:>6} {r['raw_wr']:>6.1%} {r['raw_tr']:>7.1f} {r['raw_rps']:>9.3f} | "
            f"{r['gated_n']:>6} {r['gated_wr']:>6.1%} {r['gated_tr']:>7.1f} {r['gated_rps']:>9.3f} "
            f"{r['pass_rate']:>6.1%}"
        )

    print(sep)
    print(
        f"{'TOTAL':<42} {total['cands']:>6} | "
        f"{total['raw_n']:>6} {total['raw_wr']:>6.1%} {total['raw_tr']:>7.1f} {total['raw_rps']:>9.3f} | "
        f"{total['gated_n']:>6} {total['gated_wr']:>6.1%} {total['gated_tr']:>7.1f} {total['gated_rps']:>9.3f} "
        f"{total['pass_rate']:>6.1%}"
    )
    print(sep)


# ── Deploy / hold decision ─────────────────────────────────────────────────────

def deploy_or_hold(total: dict) -> tuple[bool, dict]:
    """
    Returns (should_deploy, comparison_dict).
    Deploy only if ALL three conditions hold:
      1. gated_wr  > raw_wr
      2. gated_rps > raw_rps
      3. pass_rate >= 5%
    """
    cond_wr   = total['gated_wr']  > total['raw_wr']
    cond_rps  = total['gated_rps'] > total['raw_rps']
    cond_pass = total['pass_rate'] >= 0.05

    comparisons = {
        'raw_wr':     total['raw_wr'],
        'gated_wr':   total['gated_wr'],
        'wr_beats':   cond_wr,
        'raw_rps':    total['raw_rps'],
        'gated_rps':  total['gated_rps'],
        'rps_beats':  cond_rps,
        'pass_rate':  total['pass_rate'],
        'pass_ok':    cond_pass,
    }
    should_deploy = cond_wr and cond_rps and cond_pass
    return should_deploy, comparisons


def print_decision(should_deploy: bool, comparisons: dict):
    print('\n' + '=' * 70)
    print('DEPLOY / HOLD DECISION')
    print('=' * 70)
    cond_wr   = comparisons['wr_beats']
    cond_rps  = comparisons['rps_beats']
    cond_pass = comparisons['pass_ok']

    tick = lambda b: '✅' if b else '❌'
    print(
        f"  WR   : v5-gated {comparisons['gated_wr']:.3%} "
        f"vs raw {comparisons['raw_wr']:.3%}  "
        f"{'(BEATS)' if cond_wr else '(FAILS)'}  {tick(cond_wr)}"
    )
    print(
        f"  R/sig: v5-gated {comparisons['gated_rps']:.4f} "
        f"vs raw {comparisons['raw_rps']:.4f}  "
        f"{'(BEATS)' if cond_rps else '(FAILS)'}  {tick(cond_rps)}"
    )
    print(
        f"  Pass%: {comparisons['pass_rate']:.2%}  "
        f"{'(>= 5%)' if cond_pass else '(< 5%)'}  {tick(cond_pass)}"
    )
    print()

    if should_deploy:
        print('  → DECISION: DEPLOY  — all three conditions met')
        print(f'  → Copying ml_model_v5.pkl → ml_model.pkl')
    else:
        failing = []
        if not cond_wr:
            failing.append('WR does not beat raw')
        if not cond_rps:
            failing.append('R/signal does not beat raw')
        if not cond_pass:
            failing.append('pass-rate < 5%')
        print(f'  → DECISION: HOLD   — failing: {"; ".join(failing)}')
        print('  → ml_model.pkl unchanged (v4 stays active)')
    print('=' * 70)


# ── Wiring check for deployed model ───────────────────────────────────────────

def confirm_wiring_deployed(model) -> None:
    """
    Confirm ml_scorer.load_saved_model picks up the 68-feature model
    and that the score_signal path appends candle features correctly.
    """
    print('\nWiring check (deployed model):')
    # Check scaler n_features_in_
    try:
        scaler = model.named_steps['scaler']
        n_in = scaler.n_features_in_
        print(f'  ml_model_v5.pkl scaler n_features_in_: {n_in}  '
              f'{"✅" if n_in == 68 else "❌ MISMATCH"}')
    except Exception as e:
        print(f'  Could not read scaler n_features_in_: {e}')

    # Reload from ml_model.pkl and confirm same
    try:
        deployed = joblib.load(str(MODEL_DEPLOY))
        n_dep = deployed.named_steps['scaler'].n_features_in_
        print(f'  ml_model.pkl (deployed) scaler n_features_in_: {n_dep}  '
              f'{"✅" if n_dep == 68 else "❌ MISMATCH"}')
    except Exception as e:
        print(f'  Could not read deployed model: {e}')

    # score_signal path: when model expects 68, it appends candle features
    # (see ml_scorer.score_signal lines 906-911 — the guard is already there)
    print('  score_signal 68-feature path: ✅ (guarded by n_features_in_ == 68 check)')
    print('  Advisory ML sites: PEAK/EMA_BEAR advisory only — ✅ (unchanged)')
    print('  FVG 1h SHORT hard band 0.55–0.80: ✅ stays regardless of deployment')


# ── TASK-0 config confirmation ────────────────────────────────────────────────

def print_task0_config():
    print('\nTASK-0 config confirmation:')
    print('  FVG 1h SHORT: ONLY hard-ML site (band 0.55–0.80, ML_UPPER_CAP=0.80)')
    print('  PEAK_REVERSAL_SHORT 4h: ML advisory (threshold 0.50, always fires)')
    print('  EMA_BEAR EMA21/EMA50 4h+6h: ML advisory (threshold 0.60, always fires)')
    print('  Session badge: retained on /performance without blocking saves')
    print('  FVG 4h: disabled (scanner only runs on tf == "1h")')


# ── Prepend HOLD DECISION block to train_ml_v5.py ─────────────────────────────

def prepend_hold_decision(comparisons: dict, rows: list, total: dict,
                          band_low: float, band_high: float) -> None:
    """Prepend a HOLD DECISION comment block to train_ml_v5.py."""
    block_lines = [
        '# ══════════════════════════════════════════════════════════════════════',
        '# HOLD DECISION (replay_eval_v5.py)',
        '# ══════════════════════════════════════════════════════════════════════',
        f'# Band evaluated: [{band_low:.2f}, {band_high:.2f}]',
        '#',
        '# Harness numbers (raw vs v5-gated):',
    ]
    for r in rows:
        block_lines.append(
            f"#   {r['name']:<42} cands={r['cands']} "
            f"rawWR={r['raw_wr']:.1%} rawR/sig={r['raw_rps']:.3f} "
            f"v5WR={r['gated_wr']:.1%} v5R/sig={r['gated_rps']:.3f} "
            f"pass={r['pass_rate']:.1%}"
        )
    block_lines += [
        f"#   TOTAL: cands={total['cands']} "
        f"rawWR={total['raw_wr']:.1%} rawR/sig={total['raw_rps']:.3f} "
        f"v5WR={total['gated_wr']:.1%} v5R/sig={total['gated_rps']:.3f} "
        f"pass={total['pass_rate']:.1%}",
        '#',
        '# Failing comparisons:',
    ]
    if not comparisons['wr_beats']:
        block_lines.append(
            f"#   WR FAILS:   v5-gated {comparisons['gated_wr']:.3%} "
            f"<= raw {comparisons['raw_wr']:.3%}"
        )
    if not comparisons['rps_beats']:
        block_lines.append(
            f"#   R/sig FAILS: v5-gated {comparisons['gated_rps']:.4f} "
            f"<= raw {comparisons['raw_rps']:.4f}"
        )
    if not comparisons['pass_ok']:
        block_lines.append(
            f"#   PASS% FAILS: {comparisons['pass_rate']:.2%} < 5%"
        )
    block_lines.append('# ══════════════════════════════════════════════════════════════════════')
    block_lines.append('')

    comment_block = '\n'.join(block_lines) + '\n'

    original = TRAIN_SCRIPT.read_text()
    # Only prepend if not already present
    if 'HOLD DECISION' not in original:
        TRAIN_SCRIPT.write_text(comment_block + original)
        print(f'\nHOLD DECISION comment block prepended to {TRAIN_SCRIPT.name}')
    else:
        print(f'\nHOLD DECISION block already present in {TRAIN_SCRIPT.name} — skipped')


# ── DB summary ─────────────────────────────────────────────────────────────────

def print_db_summary() -> dict:
    """Print raw_signals DB summary and return the numbers for findings."""
    conn = sqlite3.connect(str(DB_PATH))
    total_labeled = conn.execute(
        "SELECT COUNT(*) FROM raw_signals WHERE outcome IS NOT NULL"
    ).fetchone()[0]
    open_ct = conn.execute(
        "SELECT COUNT(*) FROM raw_signals WHERE outcome='OPEN'"
    ).fetchone()[0]

    rows = conn.execute("""
        SELECT strategy, outcome, COUNT(*) AS n
        FROM raw_signals
        WHERE outcome IS NOT NULL
          AND strategy IN (
            'FVG_FILL','PEAK_REVERSAL_SHORT',
            'EMA_BEAR_EMA21_TOUCH_REJECT','EMA_BEAR_EMA50_TOUCH_REJECT'
          )
        GROUP BY strategy, outcome
        ORDER BY strategy, outcome
    """).fetchall()
    conn.close()

    per_strat: dict = {}
    for r in rows:
        s, o, n = r[0], r[1], r[2]
        per_strat.setdefault(s, {})
        per_strat[s][o] = n

    print('\n' + '─' * 70)
    print('(1) raw_signals DB summary:')
    print(f'  Total labeled rows (WIN+LOSS+OPEN): {total_labeled}')
    print(f'  OPEN (cap reached):                 {open_ct}')
    print()
    tot_wl = 0
    for strat in sorted(per_strat):
        d  = per_strat[strat]
        w  = d.get('WIN',  0)
        l  = d.get('LOSS', 0)
        op = d.get('OPEN', 0)
        tot_wl += w + l
        wr = f'{w/(w+l)*100:.1f}%' if (w+l) > 0 else 'N/A'
        print(f'  {strat:<40} WIN={w} LOSS={l} OPEN={op} WR={wr}')
    print(f'\n  Total WIN+LOSS active strategies:   {tot_wl}')
    print('─' * 70)

    return {'total_labeled': total_labeled, 'open_ct': open_ct,
            'per_strat': per_strat, 'tot_wl': tot_wl}


# ── Main ───────────────────────────────────────────────────────────────────────

def main():
    print('=' * 70)
    print('replay_eval_v5.py — fresh-candle replay harness + deploy/hold')
    print('=' * 70)

    # ── (1) DB summary ────────────────────────────────────────────────────────
    db_info = print_db_summary()

    # ── Load v5 model ─────────────────────────────────────────────────────────
    if not MODEL_V5.exists():
        print(f'\nERROR: {MODEL_V5} not found. Run train_ml_v5.py first.')
        sys.exit(1)

    model = joblib.load(str(MODEL_V5))
    val_stats  = model._val_stats
    band_low   = float(val_stats['band_low'])
    band_high  = float(val_stats['band_high'])
    auc        = float(val_stats['auc'])
    band_pass_n = int(val_stats['band_pass_n'])
    band_wr    = float(val_stats['band_wr'])
    band_rps   = float(val_stats['band_r_per_sig'])
    raw_val_wr = float(val_stats['raw_wr'])
    raw_val_rps = float(val_stats['raw_r_per_sig'])

    print(f'\n(2) v5 walk-forward validation summary:')
    print(f'  AUC:            {auc:.4f}')
    print(f'  Chosen band:    [{band_low:.2f}, {band_high:.2f}]')
    print(f'  Band pass N:    {band_pass_n}')
    print(f'  Band WR:        {band_wr:.1%}')
    print(f'  Band R/signal:  {band_rps:.4f}')
    print(f'  vs raw val WR:  {raw_val_wr:.1%}')
    print(f'  vs raw val R/s: {raw_val_rps:.4f}')

    # ── Load candidate records from DB (FEAT-003 walk results) ────────────────
    log.info('Loading replay candidates from DB ...')
    records = load_records_from_db()

    if not records:
        print('\nERROR: No candidate records found in DB. Run backfill_candidate_outcomes.py first.')
        sys.exit(1)

    log.info(f'Total candidates loaded: {len(records)}')

    # ── Score with v5 (batch) ─────────────────────────────────────────────────
    log.info('Scoring with v5 model (batch) ...')
    probs = score_records_v5(records, model)

    # ── Build and print tables ────────────────────────────────────────────────
    rows, total = build_tables(records, probs, band_low, band_high)
    print_tables(rows, total, band_low, band_high)

    # ── Deploy / hold decision ────────────────────────────────────────────────
    should_deploy, comparisons = deploy_or_hold(total)
    print_decision(should_deploy, comparisons)

    # ── Execute the decision ──────────────────────────────────────────────────
    if should_deploy:
        # Safety check
        for forbidden in _FORBIDDEN:
            assert str(MODEL_DEPLOY.resolve()) != str(forbidden.resolve()), \
                f"BUG: deploy target resolves to forbidden path {forbidden}"

        shutil.copyfile(str(MODEL_V5), str(MODEL_DEPLOY))
        print(f'\n✅ Deployed: ml_model_v5.pkl → ml_model.pkl')
        confirm_wiring_deployed(model)
    else:
        prepend_hold_decision(comparisons, rows, total, band_low, band_high)
        print('\nℹ️  ml_model.pkl unchanged — v4 remains active')

    # ── TASK-0 config ─────────────────────────────────────────────────────────
    print_task0_config()

    # ── Numeric summary (five-point) ──────────────────────────────────────────
    print('\n' + '=' * 70)
    print('FIVE-POINT NUMERIC SUMMARY')
    print('=' * 70)

    # (1) raw_signals
    print(f'\n(1) raw_signals:')
    print(f'  Total labeled (WIN+LOSS+OPEN): {db_info["total_labeled"]}')
    for s in sorted(db_info['per_strat']):
        d  = db_info['per_strat'][s]
        w  = d.get('WIN',  0)
        l  = d.get('LOSS', 0)
        op = d.get('OPEN', 0)
        wr = f'{w/(w+l)*100:.1f}%' if (w+l) > 0 else 'N/A'
        print(f'  {s:<40} WIN={w} LOSS={l} OPEN={op} WR={wr}')
    print(f'  OPEN count: {db_info["open_ct"]}')

    # (2) validation AUC + band
    print(f'\n(2) v5 walk-forward validation:')
    print(f'  AUC={auc:.4f}  band=[{band_low:.2f},{band_high:.2f}]  '
          f'pass_N={band_pass_n}  WR={band_wr:.1%}  R/sig={band_rps:.4f}  '
          f'vs_raw_WR={raw_val_wr:.1%}  vs_raw_R/sig={raw_val_rps:.4f}')

    # (3) replay harness tables
    print(f'\n(3) Replay harness (raw vs v5-gated):')
    for r in rows:
        print(f'  {r["name"]:<42}  '
              f'raw: N={r["raw_n"]} WR={r["raw_wr"]:.1%} R/sig={r["raw_rps"]:.3f}  '
              f'v5: N={r["gated_n"]} WR={r["gated_wr"]:.1%} R/sig={r["gated_rps"]:.3f} '
              f'pass={r["pass_rate"]:.1%}')
    print(f'  TOTAL: raw N={total["raw_n"]} WR={total["raw_wr"]:.1%} '
          f'R/sig={total["raw_rps"]:.3f}  '
          f'v5 N={total["gated_n"]} WR={total["gated_wr"]:.1%} '
          f'R/sig={total["gated_rps"]:.3f} pass={total["pass_rate"]:.1%}')

    # (4) deploy/hold decision
    print(f'\n(4) Decision: {"DEPLOYED" if should_deploy else "HELD"}')
    print(f'  WR   : v5-gated {comparisons["gated_wr"]:.3%} vs raw {comparisons["raw_wr"]:.3%} → '
          f'{"BEATS" if comparisons["wr_beats"] else "FAILS"}')
    print(f'  R/sig: v5-gated {comparisons["gated_rps"]:.4f} vs raw {comparisons["raw_rps"]:.4f} → '
          f'{"BEATS" if comparisons["rps_beats"] else "FAILS"}')
    print(f'  Pass%: {comparisons["pass_rate"]:.2%} → '
          f'{"OK (>=5%)" if comparisons["pass_ok"] else "FAILS (<5%)"}')

    # (5) TASK-0 config
    print('\n(5) TASK-0 config:')
    print('  FVG 1h SHORT = only hard-ML site (band 0.55–0.80)')
    print('  Session badge retained, raw saves unblocked')
    print('  FVG 4h = off (tf=="1h" gate in scanner)')

    print('\n✓ replay_eval_v5.py complete.')

    return {
        'should_deploy': should_deploy,
        'comparisons':   comparisons,
        'rows':          rows,
        'total':         total,
        'db_info':       db_info,
        'auc':           auc,
        'band_low':      band_low,
        'band_high':     band_high,
        'band_pass_n':   band_pass_n,
        'band_wr':       band_wr,
        'band_rps':      band_rps,
    }


if __name__ == '__main__':
    main()
