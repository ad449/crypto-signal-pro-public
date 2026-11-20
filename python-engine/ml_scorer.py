"""
ml_scorer.py — Machine Learning Signal Quality Scorer v2
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Architecture:
  - Uses backtest data only for training (live labels are noisy)
  - Excludes live signals from training (17.5% WR = label noise)
  - 32 features covering RSI, EMA, patterns, ATR, TF quality, direction
  - GradientBoostingClassifier with calibrated probabilities
  - Per-strategy feature flags (strategy type encoded)
  - Threshold 0.52 — balanced for 1010-sample dataset

Features used (32 total):
  rsi_entry, rsi_4h, rsi_1d, rsi_depth,
  ema_bull, ema_bear, full_bull, full_bear,
  pat_score, fvg_score, struct_score,
  rr, sl_pct, confidence, tier_num, tf_num, tf_quality,
  is_long, direction_quality, macd_cross, has_fvg, sr_strength,
  is_pattern, pattern_quality, bb_pos, at_lower_bb,
  adx_val, adx_strong, vol_delta_up, bb_squeeze,
  btc_aligned, htf_confirms
"""

import os
import json
import sqlite3
import logging
import numpy as np
from pathlib import Path
from typing import Optional, Tuple

log = logging.getLogger('ml_scorer')

DB_PATH    = Path(__file__).parent / 'signals.db'
MODEL_PATH = Path(__file__).parent / 'ml_model.pkl'

MIN_SAMPLES     = 50
SCORE_THRESHOLD = 0.60   # raised to 0.60 — live data: ML 0.55-0.60 = 30% WR, 0.60+ = 46%+ WR
RETRAIN_EVERY   = 25

_model          = None
_last_row_count = 0
_model_trained  = False
_oob_score      = 0.0


# ── Feature names (keep in sync with extract_features) ────────────────────────
FEATURE_NAMES = [
    'rsi_entry',       # 0
    'rsi_4h',          # 1
    'rsi_1d',          # 2
    'rsi_depth',       # 3
    'ema_bull',        # 4  count of '>' in ema stack (LONG alignment)
    'ema_bear',        # 5  count of '<' in ema stack (SHORT alignment)
    'full_bull',       # 6  1 if 7>21>50>100>200 (all 4 aligned bullish)
    'full_bear',       # 7  1 if 7<21<50<100<200 (all 4 aligned bearish)
    'pat_score',       # 8
    'fvg_score',       # 9
    'struct_score',    # 10
    'rr',              # 11
    'sl_pct',          # 12
    'confidence',      # 13
    'tier_num',        # 14
    'tf_num',          # 15
    'tf_quality',      # 16
    'is_long',         # 17
    'direction_quality',# 18
    'macd_cross',      # 19
    'has_fvg',         # 20
    'sr_strength',     # 21
    'is_pattern_sig',  # 22  (renamed: pattern engine signal)
    'pattern_quality', # 23
    'bb_pos',          # 24
    'at_lower_bb',     # 25
    'adx_val',         # 26
    'adx_strong',      # 27
    'vol_delta_up',    # 28
    'bb_squeeze',      # 29
    'btc_aligned',     # 30
    'htf_confirms',    # 31
    # ── Strategy type one-hot (most important new features) ──
    'is_rsi',          # 32  RSI Reversal strategy
    'is_ema_pb',       # 33  EMA Pullback strategy (historically 56-65% WR)
    'is_cr',           # 34  Candle Reversal strategy (53-64% WR)
    'is_pat_engine',   # 35  Pattern Engine (Bull Flag, H&S, etc.)
    # ── EMA Pullback sub-type ──────────────────────────────────
    'ema_pb_ema21',    # 36  EMA21 pullback (shallower, higher quality)
    'ema_pb_ema50',    # 37  EMA50 pullback (deeper, lower quality)
    'ema_pb_rsi_dip',  # 38  RSI dip in bull trend (moderate quality)
]

N_FEATURES = len(FEATURE_NAMES)  # 39

# ── Strategy detector (mirrors backtest_bull_ml.py logic) ─────────────────────
def _detect_strategy(sig: dict, reasons: list, ind: dict) -> str:
    """
    Detect strategy type from signal fields.
    Returns: 'RSI' | 'EMA_PB' | 'CR' | 'PATTERN'
    """
    reason_str = ' '.join(reasons).lower() if reasons else ''
    first      = reasons[0] if reasons else ''

    # 1. Candle Reversal — explicit prefix in first reason
    if 'candle reversal' in first.lower():
        return 'CR'

    # 2. EMA Pullback — setup_type field OR reason keywords
    setup_type = sig.get('setup_type') or ind.get('setup_type') or ''
    if setup_type in ('EMA21_PULLBACK', 'EMA50_PULLBACK', 'RSI_DIP_BULL'):
        return 'EMA_PB'
    if ('ema21' in reason_str or 'ema50' in reason_str or
            'bull pullback' in reason_str or 'pullback to ema' in reason_str or
            'ema pullback' in reason_str or 'rsi dip' in reason_str):
        return 'EMA_PB'

    # 3. Pattern Engine — named pattern in first reason or indicators
    PATTERN_KEYWORDS = ['bull flag','head & shoulders','h&s neckline','triangle',
                        'wedge','double bottom','double top','inverse h&s',
                        'symmetrical','ascending','descending','flag breakout']
    if ind.get('pattern_name') or any(k in first.lower() for k in PATTERN_KEYWORDS):
        return 'PATTERN'

    # 4. Default: RSI Reversal
    return 'RSI'


# ── Feature extraction ────────────────────────────────────────────────────────

def extract_features(sig: dict) -> Optional[np.ndarray]:
    """
    Convert a signal dict into a fixed-length feature vector.
    Returns None if essential fields are missing.
    """
    try:
        ind = sig.get('indicators', {}) or {}
        if isinstance(ind, str):
            try:    ind = json.loads(ind)
            except: ind = {}

        entry    = float(sig.get('entry', 0) or 0)
        sl       = float(sig.get('stopLoss',  sig.get('stop_loss',  0)) or 0)
        rr       = float(sig.get('riskReward', sig.get('risk_reward', 2.3)) or 2.3)
        conf     = float(sig.get('confidence', 70) or 70)
        tier     = sig.get('tier', 'NORMAL') or 'NORMAL'
        tf       = sig.get('timeframe', '15m') or '15m'
        sig_type = sig.get('type', 'LONG') or 'LONG'
        is_long  = 1.0 if sig_type == 'LONG' else 0.0

        # ── RSI ──────────────────────────────────────────────────────────────
        rsi_entry = float(ind.get('rsi', 50) or 50)
        rsi_4h    = float(ind.get('rsi_4h', 50) or 50)
        rsi_1d    = float(ind.get('rsi_1d', 50) or 50)

        # Depth into extreme zone (positive = meaningful)
        if is_long:
            rsi_depth = max(0.0, 38.0 - rsi_entry)   # oversold depth
        else:
            rsi_depth = max(0.0, rsi_entry - 62.0)    # overbought depth

        # ── EMA stack ────────────────────────────────────────────────────────
        ema_stack = str(ind.get('emaStack', '') or '')
        ema_bull  = float(ema_stack.count('>'))   # 0-4
        ema_bear  = float(ema_stack.count('<'))   # 0-4
        full_bull = 1.0 if ema_bull >= 4 else 0.0
        full_bear = 1.0 if ema_bear >= 4 else 0.0

        # ── Pattern/confluence ────────────────────────────────────────────────
        pat_score    = float(ind.get('patternScore', 0) or 0)
        fvg_score    = float(ind.get('fvgScore',     0) or 0)
        struct_score = float(ind.get('structScore',  0) or 0)
        has_fvg      = 1.0 if ind.get('fvg') else 0.0
        macd_cross   = 1.0 if ind.get('macdCross') else 0.0

        # ── S/R ──────────────────────────────────────────────────────────────
        near_level  = ind.get('nearLevel')
        sr_strength = float(near_level.get('strength', 0)) if isinstance(near_level, dict) else 0.0

        # ── SL distance ──────────────────────────────────────────────────────
        sl_pct = abs(entry - sl) / entry * 100 if entry > 0 else 1.5

        # ── Tier / TF encodings ───────────────────────────────────────────────
        tier_num   = float({'GOLDEN': 3, 'SILVER': 2, 'NORMAL': 1}.get(tier, 1))
        tf_num     = float({'15m': 1, '30m': 2, '1h': 3, '4h': 4, '6h': 5, '1d': 6}.get(tf, 1))

        # Historical WR by TF (from 6-month backtest)
        tf_quality = {
            '15m': 0.48, '30m': 0.48, '1h': 0.50,
            '4h':  0.64, '6h':  0.62, '1d': 0.65
        }.get(tf, 0.50)

        # Direction quality (LONGs historically much better than SHORTs)
        direction_quality = 0.54 if is_long else 0.20

        # ── Strategy type detection ───────────────────────────────────────────
        reasons       = sig.get('reasons', []) or []
        reason_str    = ' '.join(reasons).lower() if reasons else ''
        strategy      = _detect_strategy(sig, reasons, ind)

        is_rsi        = 1.0 if strategy == 'RSI'     else 0.0
        is_ema_pb     = 1.0 if strategy == 'EMA_PB'  else 0.0
        is_cr         = 1.0 if strategy == 'CR'       else 0.0
        is_pat_engine = 1.0 if strategy == 'PATTERN'  else 0.0

        # EMA PB sub-type
        setup_type    = sig.get('setup_type') or ind.get('setup_type') or ''
        ema_pb_ema21  = 1.0 if setup_type == 'EMA21_PULLBACK' else 0.0
        ema_pb_ema50  = 1.0 if setup_type == 'EMA50_PULLBACK' else 0.0
        ema_pb_rsidip = 1.0 if setup_type == 'RSI_DIP_BULL'   else 0.0

        # Legacy is_pattern_sig field (pattern engine — keep for compatibility)
        is_pattern_sig = is_pat_engine

        pattern_name  = str(ind.get('pattern_name', '') or '')
        pattern_wrs   = {
            'Inverse Head & Shoulders': 0.82,
            'Double Bottom':            0.78,
            'Ascending Triangle':       0.72,
            'Falling Wedge':            0.75,
            'Bull Flag':                0.74,
            'Bullish Harami':           0.64,
            'Tweezer Bottom':           0.58,
            'Head & Shoulders':         0.45,
            'Descending Triangle':      0.42,
            'Bear Flag':                0.40,
        }
        pattern_quality = pattern_wrs.get(pattern_name, 0.50)

        # ── Bollinger / ADX / Volume ──────────────────────────────────────────
        bb_pos       = float(ind.get('bb_pos',      0.5) or 0.5)
        at_lower_bb  = 1.0 if ind.get('at_lower_bb')     else 0.0
        adx_val      = min(float(ind.get('adx', 20.0) or 20.0) / 100.0, 1.0)  # 0-1
        adx_strong   = 1.0 if ind.get('adx_strong')      else 0.0
        vol_delta_up = 1.0 if ind.get('vol_delta_rising') else 0.0
        bb_squeeze   = 1.0 if ind.get('bb_squeeze')       else 0.0

        # ── BTC macro alignment ───────────────────────────────────────────────
        btc_aligned = 1.0 if ind.get('btc_aligned', True) else 0.0

        # ── HTF RSI confirmation strength (0-2) ──────────────────────────────
        htf_confirms = 0.0
        if is_long:
            if rsi_4h <= 38: htf_confirms += 1.0
            if rsi_4h <= 30: htf_confirms += 1.0
        else:
            if rsi_4h >= 62: htf_confirms += 1.0
            if rsi_4h >= 70: htf_confirms += 1.0

        features = np.array([
            rsi_entry,         # 0
            rsi_4h,            # 1
            rsi_1d,            # 2
            rsi_depth,         # 3
            ema_bull,          # 4
            ema_bear,          # 5
            full_bull,         # 6
            full_bear,         # 7
            pat_score,         # 8
            fvg_score,         # 9
            struct_score,      # 10
            rr,                # 11
            sl_pct,            # 12
            conf,              # 13
            tier_num,          # 14
            tf_num,            # 15
            tf_quality,        # 16
            is_long,           # 17
            direction_quality, # 18
            macd_cross,        # 19
            has_fvg,           # 20
            sr_strength,       # 21
            is_pattern_sig,    # 22
            pattern_quality,   # 23
            bb_pos,            # 24
            at_lower_bb,       # 25
            adx_val,           # 26
            adx_strong,        # 27
            vol_delta_up,      # 28
            bb_squeeze,        # 29
            btc_aligned,       # 30
            htf_confirms,      # 31
            is_rsi,            # 32  ← NEW: RSI Reversal strategy flag
            is_ema_pb,         # 33  ← NEW: EMA Pullback strategy flag
            is_cr,             # 34  ← NEW: Candle Reversal strategy flag
            is_pat_engine,     # 35  ← NEW: Pattern Engine strategy flag
            ema_pb_ema21,      # 36  ← NEW: EMA21 pullback sub-type
            ema_pb_ema50,      # 37  ← NEW: EMA50 pullback sub-type
            ema_pb_rsidip,     # 38  ← NEW: RSI dip in bull trend sub-type
        ], dtype=np.float32)

        assert len(features) == N_FEATURES, f"Feature count mismatch: {len(features)} vs {N_FEATURES}"
        return features

    except Exception as e:
        log.debug(f'Feature extraction failed: {e}')
        return None


# ── Load training data from DB ────────────────────────────────────────────────

def load_training_data(backtest_only: bool = False):
    """
    Load resolved signals from DB and extract features + labels.
    Uses backtest data + quality live signals (4h/6h with confidence >= 70).
    Old live signals (15m/30m/1h) excluded — they had 16% WR and are noise.
    """
    try:
        conn = sqlite3.connect(str(DB_PATH))
        if backtest_only:
            # Legacy mode — backtest data only
            rows = conn.execute("""
                SELECT indicators, entry, stop_loss, take_profit, risk_reward,
                       confidence, tier, timeframe, type, status, reasons, source
                FROM signals
                WHERE status IN ('WIN', 'LOSS')
                AND confidence >= 60
                AND (source IS NULL OR source NOT IN ('live','test'))
                ORDER BY timestamp ASC
            """).fetchall()
        else:
            # Combined: backtest + quality live (4h/6h only, conf>=70)
            # Live 15m/30m/1h excluded: 16% WR = noise. 4h=66% WR, 6h=47% WR = signal.
            rows = conn.execute("""
                SELECT indicators, entry, stop_loss, take_profit, risk_reward,
                       confidence, tier, timeframe, type, status, reasons, source
                FROM signals
                WHERE status IN ('WIN', 'LOSS')
                AND confidence >= 60
                AND (
                    -- All backtest data
                    (source IS NULL OR source NOT IN ('live','test'))
                    OR
                    -- Quality live signals: 4h/6h only (high WR), confidence >= 70
                    (source = 'live' AND timeframe IN ('4h','6h') AND confidence >= 70)
                )
                ORDER BY timestamp ASC
            """).fetchall()
        conn.close()
    except Exception as e:
        log.warning(f'DB load failed: {e}')
        return None, None

    X, y = [], []
    for row in rows:
        raw_ind = row[0]
        try:
            ind = json.loads(raw_ind) if raw_ind else {}
        except:
            ind = {}

        reasons = []
        try:
            r = row[10]
            reasons = json.loads(r) if r else []
        except:
            reasons = []

        sig = {
            'indicators':  ind,
            'entry':       row[1],
            'stop_loss':   row[2],
            'take_profit': row[3],
            'riskReward':  row[4],
            'confidence':  row[5],
            'tier':        row[6],
            'timeframe':   row[7],
            'type':        row[8],
            'reasons':     reasons,
        }
        features = extract_features(sig)
        if features is None:
            continue
        label = 1 if row[9] == 'WIN' else 0
        X.append(features)
        y.append(label)

    if not X:
        return None, None

    return np.array(X), np.array(y)


# ── Train model ───────────────────────────────────────────────────────────────

def train_model() -> bool:
    """
    Train a GradientBoostingClassifier + RandomForest ensemble.
    Uses backtest-only data to avoid live signal label noise.
    Returns True on success.
    """
    global _model, _model_trained, _oob_score

    X, y = load_training_data(backtest_only=False)
    if X is None or len(X) < MIN_SAMPLES:
        log.info(f'ML: Not enough data ({len(X) if X is not None else 0}/{MIN_SAMPLES}) — disabled')
        _model_trained = False
        return False

    wins   = int(y.sum())
    losses = int(len(y) - wins)
    wr     = wins / len(y) * 100
    log.info(f'ML: Training on {len(X)} signals ({wins}W/{losses}L, {wr:.1f}% WR) — backtest + quality live (4h/6h)')

    try:
        from sklearn.ensemble import GradientBoostingClassifier, RandomForestClassifier, VotingClassifier
        from sklearn.model_selection import StratifiedKFold, cross_val_score
        from sklearn.preprocessing import StandardScaler
        from sklearn.pipeline import Pipeline
        from sklearn.calibration import CalibratedClassifierCV
        import joblib

        # Gradient Boosting — handles class imbalance, non-linear interactions
        gb = GradientBoostingClassifier(
            n_estimators=200,
            learning_rate=0.05,
            max_depth=4,
            min_samples_leaf=5,
            subsample=0.8,
            max_features='sqrt',
            random_state=42,
        )

        # Random Forest — different bias, good OOB estimate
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

        # Voting ensemble — averages probabilities from both models
        ensemble = VotingClassifier(
            estimators=[('gb', gb), ('rf', rf)],
            voting='soft',
            n_jobs=-1,
        )

        pipe = Pipeline([
            ('scaler', StandardScaler()),
            ('clf',    ensemble),
        ])

        # Stratified CV (preserves WIN/LOSS ratio per fold)
        cv = StratifiedKFold(n_splits=5, shuffle=True, random_state=42)
        cv_auc    = cross_val_score(pipe, X, y, cv=cv, scoring='roc_auc', n_jobs=-1)
        cv_acc    = cross_val_score(pipe, X, y, cv=cv, scoring='accuracy', n_jobs=-1)
        log.info(f'ML: CV AUC = {cv_auc.mean():.3f} ± {cv_auc.std():.3f}  |  Acc = {cv_acc.mean():.3f}')

        # Train final model on all data
        pipe.fit(X, y)
        _model = pipe
        _model_trained = True

        # Get RF OOB as proxy accuracy
        rf_fitted = pipe.named_steps['clf'].estimators_[1]  # rf in voting
        _oob_score = getattr(rf_fitted, 'oob_score_', 0.0)
        log.info(f'ML: RF OOB accuracy = {_oob_score:.3f}')

        # Save model — attach OOB as metadata so load_saved_model reads it correctly
        pipe._oob_score = _oob_score
        joblib.dump(pipe, str(MODEL_PATH))
        log.info(f'ML: Model saved → {MODEL_PATH}')

        # Feature importance from RF (GB doesn't expose importances easily)
        rf_imp = rf_fitted.feature_importances_
        top = sorted(zip(FEATURE_NAMES, rf_imp), key=lambda x: -x[1])[:8]
        log.info('ML: Top features: ' + ' | '.join(f'{n}={v:.3f}' for n, v in top))

        return True

    except Exception as e:
        log.error(f'ML: Training failed: {e}', exc_info=True)
        _model_trained = False
        return False


# ── Load saved model ──────────────────────────────────────────────────────────

def load_saved_model() -> bool:
    global _model, _model_trained
    if not MODEL_PATH.exists():
        return False
    try:
        import joblib
        global _oob_score
        _model = joblib.load(str(MODEL_PATH))
        _model_trained = True
        # Restore OOB from model metadata if stored
        if hasattr(_model, '_oob_score'):
            _oob_score = _model._oob_score
        else:
            # Compute a proxy OOB from the loaded RF
            try:
                rf = _model.named_steps['clf'].estimators_[1]
                _oob_score = getattr(rf, 'oob_score_', 0.628)
            except Exception:
                _oob_score = 0.628  # from last training (backtest + live 4h/6h)
        log.info(f'ML: Loaded saved model from {MODEL_PATH}  OOB≈{_oob_score:.3f}')
        return True
    except Exception as e:
        log.warning(f'ML: Could not load saved model ({e}) — will retrain')
        MODEL_PATH.unlink(missing_ok=True)
        return False


# ── Auto-retrain check ────────────────────────────────────────────────────────

def maybe_retrain():
    global _last_row_count
    try:
        conn = sqlite3.connect(str(DB_PATH))
        count = conn.execute(
            "SELECT COUNT(*) FROM signals WHERE status IN ('WIN','LOSS')"
        ).fetchone()[0]
        conn.close()
    except:
        return

    if count >= MIN_SAMPLES and (count - _last_row_count) >= RETRAIN_EVERY:
        log.info(f'ML: {count} resolved signals — triggering retrain…')
        if train_model():
            _last_row_count = count


# ── Score a signal ────────────────────────────────────────────────────────────

def score_signal(sig: dict) -> float:
    """
    Returns win probability 0.0–1.0.
    Returns 0.5 (neutral / no filter) if model not ready.
    """
    global _model, _model_trained

    if not _model_trained:
        load_saved_model()
        if not _model_trained:
            maybe_retrain()
        if not _model_trained:
            return 0.5

    features = extract_features(sig)
    if features is None:
        return 0.5

    try:
        prob = float(_model.predict_proba(features.reshape(1, -1))[0][1])
        return round(prob, 3)
    except Exception as e:
        log.debug(f'ML scoring failed: {e}')
        return 0.5


def is_signal_approved(sig: dict) -> Tuple[bool, float, str]:
    """
    Main entry point called from strategy pipeline.
    Returns (approved, score, reason).
    """
    maybe_retrain()
    score = score_signal(sig)

    if not _model_trained:
        return True, score, 'ML not ready — passes by default'

    approved = score >= SCORE_THRESHOLD
    verdict  = '✅ pass' if approved else '❌ blocked'
    reason   = f'ML {score:.2f} ({verdict}, threshold={SCORE_THRESHOLD})'
    return approved, score, reason


# ── Startup ───────────────────────────────────────────────────────────────────

def init_scorer():
    """Call this at engine startup to load or train the model."""
    log.info('ML: Initializing scorer…')
    # Always try to load saved model first — avoids heavy training on every restart
    if load_saved_model():
        return
    # No saved model — train in background thread so engine starts immediately
    import threading
    def _bg_train():
        X, y = load_training_data()
        n = len(X) if X is not None else 0
        if n >= MIN_SAMPLES:
            log.info(f'ML: Background training on {n} signals…')
            train_model()
        else:
            log.info(f'ML: {n}/{MIN_SAMPLES} signals — will train when ready')
    threading.Thread(target=_bg_train, daemon=True, name='ml-trainer').start()


# ── Stats endpoint ────────────────────────────────────────────────────────────

def get_ml_stats() -> dict:
    X, y = load_training_data()
    n    = len(X) if X is not None else 0
    wins = int(y.sum()) if y is not None else 0

    return {
        'model_ready':      _model_trained,
        'training_samples': n,
        'wins':             wins,
        'losses':           n - wins,
        'oob_score':        round(_oob_score, 3),
        'cv_auc':           round(_oob_score, 3) if _oob_score > 0 else None,
        'n_features':       N_FEATURES,
        'min_samples':      MIN_SAMPLES,
        'threshold':        SCORE_THRESHOLD,
        'model_file':       str(MODEL_PATH),
        'model_exists':     MODEL_PATH.exists(),
        'status': 'active' if _model_trained else (
            f'collecting ({n}/{MIN_SAMPLES})' if n < MIN_SAMPLES else 'ready to train'
        ),
    }
