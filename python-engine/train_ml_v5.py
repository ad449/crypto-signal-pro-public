#!/usr/bin/env python3
"""
train_ml_v5.py
━━━━━━━━━━━━━━
FEAT-004 — Candidate-level walk-forward v5 trainer with validation band search.

Loads WIN/LOSS rows from raw_signals (the candidate-level dataset produced by
FEAT-003), builds 68-feature vectors (49 indicator + 19 candle), trains the same
Pipeline/VotingClassifier shape as v4 on the first 70% (time-sorted), searches
threshold bands on the remaining 30%, then refits on all data and writes
python-engine/ml_model_v5.pkl.

Run:
    cd /media/adveeha/ad2/extention/python-engine
    python3 train_ml_v5.py

Never writes ml_model.pkl, ml_model_v4.pkl, or ml_model_v3_backup.pkl.
Never modifies ml_scorer.RETRAIN_EVERY.
"""

import sys
import os
import json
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

from sklearn.ensemble import (
    GradientBoostingClassifier,
    RandomForestClassifier,
    VotingClassifier,
)
from sklearn.preprocessing import StandardScaler
from sklearn.pipeline import Pipeline
from sklearn.calibration import CalibratedClassifierCV
from sklearn.metrics import roc_auc_score
from sklearn.model_selection import TimeSeriesSplit

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s %(levelname)s %(message)s',
)
log = logging.getLogger('train_v5')

# ── Paths ──────────────────────────────────────────────────────────────────────
DB_PATH    = ENGINE_DIR / 'signals.db'
MODEL_OUT  = ENGINE_DIR / 'ml_model_v5.pkl'

# Guard: refuse to overwrite these files even by accident
_FORBIDDEN = {
    ENGINE_DIR / 'ml_model.pkl',
    ENGINE_DIR / 'ml_model_v4.pkl',
    ENGINE_DIR / 'ml_model_v3_backup.pkl',
}
for _f in _FORBIDDEN:
    if str(MODEL_OUT.resolve()) == str(_f.resolve()):
        raise RuntimeError(f"BUG: MODEL_OUT resolves to forbidden path {_f}")

# ── Active training strategies ────────────────────────────────────────────────
# EMA_BEAR_PB is a legacy label that maps to EMA_BEAR_EMA21_TOUCH_REJECT
ACTIVE_STRATEGIES = {
    'FVG_FILL',                       # SHORT rows only
    'PEAK_REVERSAL_SHORT',
    'EMA_BEAR_EMA21_TOUCH_REJECT',
    'EMA_BEAR_EMA50_TOUCH_REJECT',
}

# EMA_BEAR_PB legacy rows map to EMA21 sub-type
_LEGACY_MAP = {
    'EMA_BEAR_PB': 'EMA_BEAR_EMA21_TOUCH_REJECT',
}

# Exclude these labels (noise / out-of-scope)
_EXCLUDE_PATTERN = (
    'RSI_REVERSAL', 'PATTERN', 'PDH', 'BB', 'PUMP',
    'FVG_FILL_LONG_OFF',
)

# 19 candle feature names (matches ml_scorer._extract_candle_features order)
CANDLE_FEATURE_NAMES = [
    'cdl_hammer', 'cdl_inv_hammer', 'cdl_engulf', 'cdl_doji',
    'cdl_shooting', 'cdl_morning', 'cdl_evening', 'cdl_harami',
    'upper_wick', 'lower_wick', 'body_ratio',
    'mom3', 'mom5', 'n_hh', 'n_ll',
    'vol_trend', 'dist_ema21', 'dist_ema50', 'bb_squeeze_delta',
]
assert len(CANDLE_FEATURE_NAMES) == 19, "Candle feature name count mismatch"

FULL_FEATURE_NAMES = ml_scorer.FEATURE_NAMES + CANDLE_FEATURE_NAMES
assert len(FULL_FEATURE_NAMES) == 68, f"Full feature count mismatch: {len(FULL_FEATURE_NAMES)}"


# ── Strategy suffix normalisation ──────────────────────────────────────────────
def _normalize_strategy(raw_strategy: str) -> str | None:
    """
    Strip session/pattern suffixes (|SESSION_BLOCKED_HHUTC etc.), apply legacy
    mapping, exclude noise labels, and return the canonical strategy name or
    None if the row should be excluded.
    """
    # Strip suffixes added by non-ML blockers
    s = raw_strategy.split('|')[0].strip()

    # Legacy mapping
    s = _LEGACY_MAP.get(s, s)

    # Exclude noise labels
    for excl in _EXCLUDE_PATTERN:
        if excl in s:
            return None

    return s if s in ACTIVE_STRATEGIES else None


# ── Build feature wrapper matching ml_scorer.load_training_data format ─────────
def _build_sig_wrapper(row: tuple) -> dict:
    """
    row = (id, pair, timeframe, type, tier, confidence, entry, stop_loss,
           take_profit, risk_reward, strategy, reasons, indicators, timestamp,
           candle_time, candle_features, hour_utc, outcome)
    """
    (_, pair, timeframe, sig_type, tier, confidence, entry, stop_loss,
     take_profit, risk_reward, strategy, reasons_raw, indicators_raw,
     timestamp, candle_time, candle_features_raw, hour_utc, outcome) = row

    try:
        ind = json.loads(indicators_raw) if indicators_raw else {}
    except Exception:
        ind = {}

    try:
        reasons = json.loads(reasons_raw) if reasons_raw else []
    except Exception:
        reasons = []

    # setup_type derived from canonical strategy name
    canon = _normalize_strategy(strategy)
    setup_type_map = {
        'FVG_FILL':                    'FVG_FILL',
        'PEAK_REVERSAL_SHORT':         'PEAK_REVERSAL_SHORT',
        'EMA_BEAR_EMA21_TOUCH_REJECT': 'EMA21_PULLBACK',
        'EMA_BEAR_EMA50_TOUCH_REJECT': 'EMA50_PULLBACK',
    }
    setup_type = setup_type_map.get(canon, '')

    sig_wrapper = {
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
    return sig_wrapper


# ── Parse stored candle_features JSON → 19-float array ────────────────────────
def _parse_candle_features(raw) -> np.ndarray:
    if raw is None:
        return np.zeros(19, dtype=np.float32)
    try:
        if isinstance(raw, str):
            arr = json.loads(raw)
        elif isinstance(raw, (list, tuple)):
            arr = list(raw)
        else:
            arr = json.loads(str(raw))
        # Pad or truncate to exactly 19
        arr = [float(v) for v in arr]
        if len(arr) < 19:
            arr = arr + [0.0] * (19 - len(arr))
        elif len(arr) > 19:
            arr = arr[:19]
        return np.array(arr, dtype=np.float32)
    except Exception:
        return np.zeros(19, dtype=np.float32)


# ── Load dataset from raw_signals ─────────────────────────────────────────────
def load_dataset():
    """
    Returns:
        X           np.ndarray (N, 68)
        y           np.ndarray (N,)   1=WIN 0=LOSS
        candle_times list of int      for time-ordering
        rr_vals     list of float     rr_achieved per row
        strat_labels list of str      canonical strategy per row
        open_count  int               rows with outcome='OPEN'
        per_strategy_counts dict      {strategy: {'WIN':n,'LOSS':n}}
    """
    conn = sqlite3.connect(str(DB_PATH))

    # Count OPEN rows (informational only)
    open_count = conn.execute(
        "SELECT COUNT(*) FROM raw_signals WHERE outcome = 'OPEN'"
    ).fetchone()[0]

    # Load all candidate rows with WIN or LOSS outcome
    rows = conn.execute("""
        SELECT id, pair, timeframe, type, tier, confidence, entry, stop_loss,
               take_profit, risk_reward, strategy, reasons, indicators,
               timestamp, candle_time, candle_features, hour_utc, outcome
        FROM raw_signals
        WHERE outcome IN ('WIN', 'LOSS')
        ORDER BY candle_time ASC
    """).fetchall()
    conn.close()

    # Also get rr_achieved separately
    conn2 = sqlite3.connect(str(DB_PATH))
    rr_map = {}
    for rid, rra in conn2.execute(
        "SELECT id, rr_achieved FROM raw_signals WHERE outcome IN ('WIN','LOSS')"
    ).fetchall():
        rr_map[rid] = float(rra) if rra is not None else None
    conn2.close()

    X, y, candle_times, rr_vals, strat_labels = [], [], [], [], []
    per_strategy_counts: dict = {}
    skipped_excl = 0
    skipped_feat = 0
    skipped_tf   = 0

    for row in rows:
        raw_strategy = row[10]
        timeframe    = row[2]
        outcome      = row[17]
        row_id       = row[0]

        # Exclude 15m/WS rows as per spec
        if timeframe in ('15m', 'WS'):
            skipped_tf += 1
            continue

        canon = _normalize_strategy(raw_strategy)
        if canon is None:
            skipped_excl += 1
            continue

        # Build 49-feature indicator vector
        sig_wrapper = _build_sig_wrapper(row)
        feats_49 = ml_scorer.extract_features(sig_wrapper)
        if feats_49 is None:
            skipped_feat += 1
            continue

        # Parse stored candle_features (19 floats)
        candle_feats = _parse_candle_features(row[15])  # candle_features column

        # Concatenate to 68-dim vector
        x_vec = np.concatenate([feats_49, candle_feats]).astype(np.float32)
        assert len(x_vec) == 68, f"Feature vector length {len(x_vec)} != 68"

        label = 1 if outcome == 'WIN' else 0

        X.append(x_vec)
        y.append(label)
        candle_times.append(int(row[14]) if row[14] else 0)
        rr_vals.append(rr_map.get(row_id))
        strat_labels.append(canon)

        # Track per-strategy counts
        if canon not in per_strategy_counts:
            per_strategy_counts[canon] = {'WIN': 0, 'LOSS': 0}
        per_strategy_counts[canon][outcome] += 1

    log.info(
        f"Dataset: {len(X)} rows loaded  "
        f"(skipped: {skipped_tf} wrong-tf, {skipped_excl} excluded-label, "
        f"{skipped_feat} bad-features)"
    )

    return (
        np.array(X, dtype=np.float32),
        np.array(y, dtype=np.int32),
        candle_times,
        rr_vals,
        strat_labels,
        open_count,
        per_strategy_counts,
    )


# ── Build a fresh pipeline (same shape as v4, CalibratedCV as final step) ─────
def _build_pipeline():
    gb = GradientBoostingClassifier(
        n_estimators=200,
        learning_rate=0.05,
        max_depth=4,
        min_samples_leaf=5,
        subsample=0.8,
        max_features='sqrt',
        random_state=42,
    )
    rf = RandomForestClassifier(
        n_estimators=300,
        max_depth=5,
        min_samples_leaf=4,
        max_features='sqrt',
        class_weight='balanced',
        oob_score=True,
        random_state=42,
        n_jobs=-1,
    )
    ensemble = VotingClassifier(
        estimators=[('gb', gb), ('rf', rf)],
        voting='soft',
    )
    # CalibratedClassifierCV wraps the VotingClassifier as the final clf step,
    # so the top-level object remains a Pipeline with named_steps['scaler'].
    cal_clf = CalibratedClassifierCV(ensemble, cv=3, method='sigmoid')
    pipe = Pipeline([
        ('scaler', StandardScaler()),
        ('clf',    cal_clf),
    ])
    return pipe


# ── Simulation helper: R-per-signal from scores/labels/rr_achieved ────────────
def _band_stats(probs, labels, rr_achieved, low, high):
    """
    Returns (n_pass, wr, total_r, r_per_sig) for signals where
    low <= prob <= high.  Uses rr_achieved where available; falls back to
    +rr_achieved_mean for WINs and -1.0 for LOSSes.
    """
    idx = [i for i, p in enumerate(probs) if low <= p <= high]
    if not idx:
        return 0, 0.0, 0.0, 0.0
    wins   = sum(1 for i in idx if labels[i] == 1)
    losses = len(idx) - wins
    wr     = wins / len(idx) if idx else 0.0

    total_r = 0.0
    for i in idx:
        rr = rr_achieved[i]
        if rr is None:
            rr = 2.3 if labels[i] == 1 else -1.0
        total_r += rr

    r_per = total_r / len(idx) if idx else 0.0
    return len(idx), wr, total_r, r_per


# ── Main training routine ─────────────────────────────────────────────────────
def main():
    print("=" * 70)
    print("train_ml_v5.py — Candidate-level walk-forward v5 trainer")
    print("=" * 70)

    # 1. Load dataset
    X, y, candle_times, rr_vals, strat_labels, open_count, per_strategy_counts = \
        load_dataset()

    n_total = len(X)
    if n_total < 30:
        print(f"ERROR: Only {n_total} labeled rows — not enough to train (need >= 30)")
        sys.exit(1)

    wins   = int(y.sum())
    losses = n_total - wins
    raw_wr = wins / n_total

    print(f"\nPool: {n_total} rows — {wins} WIN / {losses} LOSS — raw WR {raw_wr:.1%}")
    print(f"OPEN rows (not trained on): {open_count}")
    print("\nPer-strategy counts:")
    total_train_check = 0
    for s in sorted(per_strategy_counts):
        d = per_strategy_counts[s]
        total = d['WIN'] + d['LOSS']
        total_train_check += total
        print(f"  {s:40s}  WIN={d['WIN']:4d}  LOSS={d['LOSS']:4d}  total={total:4d}")
    print(f"  {'TOTAL':40s}  total={total_train_check:4d}")

    # 2. Walk-forward split: first 70% train, last 30% validation (time-sorted)
    split_idx = int(n_total * 0.70)
    X_train, X_val  = X[:split_idx], X[split_idx:]
    y_train, y_val  = y[:split_idx], y[split_idx:]
    rr_train        = rr_vals[:split_idx]
    rr_val          = rr_vals[split_idx:]

    n_train = len(X_train)
    n_val   = len(X_val)
    print(f"\nWalk-forward split: {n_train} train / {n_val} validation")

    # Raw validation stats
    val_wins  = int(y_val.sum())
    val_loss  = n_val - val_wins
    raw_val_wr = val_wins / n_val if n_val else 0.0

    # Raw validation R-per-signal using rr_achieved
    raw_val_r_total = sum(
        (rr if rr is not None else (2.3 if y_val[i] == 1 else -1.0))
        for i, rr in enumerate(rr_val)
    )
    raw_val_r_per_sig = raw_val_r_total / n_val if n_val else 0.0

    print(f"  Val raw WR:          {raw_val_wr:.1%}  ({val_wins}W/{val_loss}L)")
    print(f"  Val raw R/signal:    {raw_val_r_per_sig:.3f}")

    # 3. Train on training slice
    print("\nTraining on first 70% slice …")
    cal_pipe = _build_pipeline()
    cal_pipe.fit(X_train, y_train)

    # Validation AUC
    val_probs = cal_pipe.predict_proba(X_val)[:, 1]
    val_auc   = roc_auc_score(y_val, val_probs)
    print(f"  Validation AUC:      {val_auc:.4f}")

    # 4. Threshold band search on validation set only
    print("\nThreshold band search (validation set) …")
    print(f"  {'band':14s}  {'pass N':>6}  {'WR':>6}  {'R/sig':>6}  {'total R':>7}")

    best = None  # (r_per_sig, wr, n_pass, low, high, total_r)
    MIN_PASS = 15

    lows  = [round(0.40 + 0.05 * i, 2) for i in range(7)]   # 0.40..0.70
    highs = [round(0.70 + 0.05 * i, 2) for i in range(6)]   # 0.70..0.95

    for low in lows:
        for high in highs:
            if high <= low:
                continue
            n_pass, wr, total_r, r_per = _band_stats(
                val_probs, y_val, rr_val, low, high
            )
            if n_pass < MIN_PASS:
                continue
            print(
                f"  [{low:.2f},{high:.2f}]       "
                f"{n_pass:>6}  {wr:>5.1%}  {r_per:>6.3f}  {total_r:>7.2f}"
            )
            # Choose band maximising R-per-fired-signal;
            # tie-break: higher WR, then wider pass count
            if (best is None
                    or r_per > best[0]
                    or (r_per == best[0] and wr > best[1])
                    or (r_per == best[0] and wr == best[1] and n_pass > best[2])):
                best = (r_per, wr, n_pass, low, high, total_r)

    if best is None:
        print(
            "\n  WARNING: No band met the >= 15 pass-signal threshold. "
            "Using fallback band [0.50, 0.95] with all validation signals."
        )
        n_pass, wr, total_r, r_per = _band_stats(
            val_probs, y_val, rr_val, 0.50, 0.95
        )
        best = (r_per, wr, n_pass, 0.50, 0.95, total_r)

    band_r_per, band_wr, band_pass_n, band_low, band_high, band_total_r = best

    print(f"\n{'─' * 70}")
    print(f"CHOSEN BAND: [{band_low:.2f}, {band_high:.2f}]")
    print(f"  Pass N:              {band_pass_n}")
    print(f"  Band WR:             {band_wr:.1%}")
    print(f"  Band R/signal:       {band_r_per:.3f}")
    print(f"  Band total R:        {band_total_r:.2f}")
    print(f"  vs raw val WR:       {raw_val_wr:.1%}")
    print(f"  vs raw val R/sig:    {raw_val_r_per_sig:.3f}")
    print(f"{'─' * 70}")

    # 5. Optional: 5-fold forward-chained CV (informational)
    print("\n5-fold forward-chained CV over full pool (informational) …")
    tscv = TimeSeriesSplit(n_splits=5)
    fold_aucs = []
    for fold_i, (tr_idx, va_idx) in enumerate(tscv.split(X)):
        cv_pipe = _build_pipeline()
        cv_pipe.fit(X[tr_idx], y[tr_idx])
        fold_probs = cv_pipe.predict_proba(X[va_idx])[:, 1]
        try:
            fa = roc_auc_score(y[va_idx], fold_probs)
        except Exception:
            fa = float('nan')
        fold_aucs.append(fa)
        print(f"  Fold {fold_i+1}: AUC = {fa:.4f}  (val_n={len(va_idx)})")
    fold_aucs_clean = [v for v in fold_aucs if not (v != v)]  # remove NaN
    if fold_aucs_clean:
        print(
            f"  Mean CV AUC = {np.mean(fold_aucs_clean):.4f} "
            f"± {np.std(fold_aucs_clean):.4f}"
        )

    # 6. Final refit on ALL labeled rows
    print("\nRefitting on all labeled rows …")
    final_pipe = _build_pipeline()
    final_pipe.fit(X, y)

    # OOB from the RF inside the final fit
    # Structure: Pipeline -> clf (CalibratedClassifierCV(VotingClassifier))
    # CalibratedClassifierCV stores calibrated_classifiers_ after fit;
    # each has a base_estimator that is VotingClassifier, whose estimators_[1]
    # is the RF.  Try multiple access paths.
    oob_score = 0.0
    try:
        cal_clf = final_pipe.named_steps['clf']
        # Try calibrated_classifiers_ first (sklearn >= 1.2)
        if hasattr(cal_clf, 'calibrated_classifiers_'):
            vc = cal_clf.calibrated_classifiers_[0].estimator
        else:
            vc = cal_clf.base_estimator
        rf_fitted = vc.estimators_[1]
        oob_score = float(getattr(rf_fitted, 'oob_score_', 0.0))
    except Exception:
        oob_score = 0.0

    print(f"  RF OOB score:        {oob_score:.4f}")

    # Attach metadata
    final_pipe._feature_names = FULL_FEATURE_NAMES
    final_pipe._oob_score     = oob_score
    final_pipe._val_stats     = {
        'n_train':           n_train,
        'n_val':             n_val,
        'auc':               float(val_auc),
        'raw_wr':            float(raw_val_wr),
        'raw_r_per_sig':     float(raw_val_r_per_sig),
        'band_low':          float(band_low),
        'band_high':         float(band_high),
        'band_pass_n':       int(band_pass_n),
        'band_wr':           float(band_wr),
        'band_r_per_sig':    float(band_r_per),
        'open_rows':         int(open_count),
        'per_strategy_counts': per_strategy_counts,
    }

    # 7. Save to ml_model_v5.pkl (never ml_model.pkl etc.)
    joblib.dump(final_pipe, str(MODEL_OUT))
    print(f"\nModel written → {MODEL_OUT}")
    print(f"  Feature names: {len(final_pipe._feature_names)}")
    print(f"  _val_stats keys: {sorted(final_pipe._val_stats)}")

    # Verify scaler n_features_in_
    try:
        scaler_step = final_pipe.named_steps['scaler']
        n_in = scaler_step.n_features_in_
        print(f"  Scaler n_features_in_: {n_in}")
        if n_in != 68:
            print(f"  WARNING: Expected 68, got {n_in}")
    except Exception as e:
        print(f"  Could not check scaler n_features_in_: {e}")

    print("\n✓ train_ml_v5.py complete.")


if __name__ == '__main__':
    main()
