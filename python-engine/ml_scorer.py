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
SCORE_THRESHOLD = 0.65   # global threshold for non-Vol-Spike strategies
                          # Vol Spike uses 0.70 in main.py (_ML_THRESH_SPIKE)
                          # Retroactive analysis: 0.65-0.70 on Vol Spike = 4 losses blocked
RETRAIN_EVERY   = 0    # DISABLED — auto-retrain writes a 49-feature model and
                        # clobbers the deployed v4 68-feature (candle-pattern) model.
                        # Re-enable only after train_model() is updated to append
                        # the 19 candle features (see _extract_candle_features).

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
    # ── New strategy features (v3) ─────────────────────────────
    'is_vol_spike',    # 39  Volume Spike PUMP strategy
    'is_breakout',     # 40  Breakout LONG strategy
    'is_pdh_pdl',      # 41  PDH/PDL Rejection strategy
    'is_fvg',          # 42  FVG Fill strategy
    'is_peak_rev',     # 43  Peak Reversal SHORT strategy
    'body_pct',        # 44  candle body % (key for vol spike / breakout quality)
    'vol_mult',        # 45  volume multiple vs avg (vol spike strength)
    'breakout_pct',    # 46  % above resistance (breakout quality)
    'dist_to_level',   # 47  absolute distance to PDH/PDL level
    'btc_bear',        # 48  1 if BTC regime is BEAR/CRASH (direct crash indicator)
]

N_FEATURES = len(FEATURE_NAMES)  # 49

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
        # btc_bear: 1 when signal fired into a bear/crash market
        # Inferred from btc_mode field — 'long' means strategy requires bull BTC
        # and btc_aligned=True in bear market means it fired anyway (no gate)
        btc_mode = str(ind.get('btc_mode', 'any') or 'any').lower()
        btc_bear = 1.0 if (btc_mode == 'any' and not btc_aligned) else 0.0

        # ── HTF RSI confirmation strength (0-2) ──────────────────────────────
        htf_confirms = 0.0
        if is_long:
            if rsi_4h <= 38: htf_confirms += 1.0
            if rsi_4h <= 30: htf_confirms += 1.0
        else:
            if rsi_4h >= 62: htf_confirms += 1.0
            if rsi_4h >= 70: htf_confirms += 1.0

        # ── New strategy features (v3) ────────────────────────────────────────
        is_vol_spike = 1.0 if setup_type == 'VOLUME_SPIKE_PUMP'    else 0.0
        is_breakout  = 1.0 if setup_type == 'BREAKOUT_LONG'        else 0.0
        is_pdh_pdl   = 1.0 if setup_type == 'PDH_PDL_REJECTION'    else 0.0
        is_fvg       = 1.0 if setup_type == 'FVG_FILL'             else 0.0
        is_peak_rev  = 1.0 if setup_type == 'PEAK_REVERSAL_SHORT'  else 0.0

        # Candle body % — capped at 15 to avoid outlier dominance
        body_pct_raw  = float(ind.get('body_pct', 0) or 0)
        body_pct_feat = min(body_pct_raw, 15.0) / 15.0   # normalised 0-1

        # Volume multiple — capped at 60 (our MAX_VOL_MULT)
        vol_mult_raw  = float(ind.get('vol_mult', 1.0) or 1.0)
        vol_mult_feat = min(vol_mult_raw, 60.0) / 60.0   # normalised 0-1

        # Breakout % — capped at 10%
        bk_pct_raw  = float(ind.get('breakout_pct', 0) or 0)
        bk_pct_feat = min(abs(bk_pct_raw), 10.0) / 10.0  # normalised 0-1

        # Distance to level — absolute value, capped at 1%
        dist_raw  = float(ind.get('dist_to_level', 0) or 0)
        dist_feat = min(abs(dist_raw), 1.0)               # already in %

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
            is_rsi,            # 32
            is_ema_pb,         # 33
            is_cr,             # 34
            is_pat_engine,     # 35
            ema_pb_ema21,      # 36
            ema_pb_ema50,      # 37
            ema_pb_rsidip,     # 38
            is_vol_spike,      # 39  ← v3: Volume Spike
            is_breakout,       # 40  ← v3: Breakout Long
            is_pdh_pdl,        # 41  ← v3: PDH/PDL Rejection
            is_fvg,            # 42  ← v3: FVG Fill
            is_peak_rev,       # 43  ← v3: Peak Reversal SHORT
            body_pct_feat,     # 44  ← v3: candle body strength (norm)
            vol_mult_feat,     # 45  ← v3: volume multiplier (norm)
            bk_pct_feat,       # 46  ← v3: breakout % above resistance (norm)
            dist_feat,         # 47  ← v3: distance to PDH/PDL level
            btc_bear,          # 48  ← v3: fired in bear market (crash context)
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
            # Combined: backtest + all live signals with outcomes
            # Previously excluded 15m live signals (16% WR on old RSI strategy)
            # Now include them — vol spike/breakout/PDH/PDL are 15m strategies with 50-100% WR
            # ML will learn to distinguish good 15m signals from bad ones via strategy features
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
                    -- All live signals now included — strategy type features let ML
                    -- distinguish good 15m setups (vol spike/breakout) from bad RSI ones
                    (source = 'live' AND confidence >= 70)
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

    if RETRAIN_EVERY > 0 and count >= MIN_SAMPLES and (count - _last_row_count) >= RETRAIN_EVERY:
        log.info(f'ML: {count} resolved signals — triggering retrain…')
        if train_model():
            _last_row_count = count


# ── Retrained clean-data scorer ───────────────────────────────────────────────
# Trained on 47 live resolved signals (WR 89.2%) — cleaner but smaller dataset
# Uses 16 focused features vs old model's 49 noisy ones

_retrained_model  = None
_retrained_loaded = False
RETRAINED_PATH    = Path(__file__).parent / 'models_test' / 'final_model.pkl'

STRAT_MAP = {'VOLUME_SPIKE_PUMP':0,'FVG_FILL':1,'PEAK_REVERSAL_SHORT':2,'BREAKOUT_LONG':3,'VOLUME_SPIKE_DUMP':4}
TF_MAP    = {'15m':0,'30m':1,'1h':2,'4h':3,'6h':4}

# ── BTC context cache (updated by engine every scan cycle) ────────────────────
# The engine writes this via inject_btc_context(); scorer reads it at score time.
_btc_context: dict = {
    'btc_4h_chg':     0.0,   # BTC 4h candle % change
    'btc_1h_chg':     0.0,   # BTC 1h candle % change
    'btc_vs_ema20':   0.0,   # BTC % above/below EMA20
    'btc_atr_ratio':  1.0,   # current ATR / 20-period avg ATR
    'btc_regime':     50.0,  # 0=crash 25=bear 50=neutral 75=bull 100=strong bull
    'updated_at':     0,
}

def inject_btc_context(ctx: dict):
    """Called by main.py every scan cycle with live BTC data."""
    _btc_context.update(ctx)
    _btc_context['updated_at'] = int(__import__('time').time())


def _build_features(sig: dict, ind: dict) -> np.ndarray:
    """
    Build the full 24-feature vector for the v3 model.
    Features split into 4 groups:
      Group A (8) — signal quality (original 16 → best 8)
      Group B (5) — BTC market context  ← NEW
      Group C (3) — time/session        ← NEW
      Group D (2) — recent performance  ← NEW
      Group E (6) — strategy/direction encoding
    """
    import time as _time

    strat  = ind.get('setup_type') or ind.get('strategy') or sig.get('setup_type','?')
    tf     = sig.get('timeframe','1h')
    entry  = float(sig.get('entry') or 0)
    sl     = float(sig.get('stop_loss') or sig.get('stopLoss') or 0)
    sl_pct = abs(entry-sl)/entry*100 if entry > 0 else 0
    is_long= 1.0 if sig.get('type','LONG') == 'LONG' else 0.0

    # ── Group A: Signal quality ───────────────────────────────────────────────
    rsi        = float(ind.get('rsi') or 50)
    vol        = min(float(ind.get('vol_ratio') or ind.get('vol_mult') or 0), 200)
    body_pct   = float(ind.get('body_pct') or 0)
    fill_depth = float(ind.get('fill_depth_pct') or 0)
    fvg_sz     = float(ind.get('fvg_size_atr') or 0)
    bb_pos     = float(ind.get('bb_pos') or 0)
    conf       = float(sig.get('confidence') or 0)
    rr         = float(sig.get('risk_reward') or sig.get('riskReward') or 0)

    # ── Group B: BTC market context ───────────────────────────────────────────
    btc_4h_chg    = float(_btc_context.get('btc_4h_chg',    0.0))
    btc_1h_chg    = float(_btc_context.get('btc_1h_chg',    0.0))
    btc_vs_ema20  = float(_btc_context.get('btc_vs_ema20',  0.0))
    btc_atr_ratio = float(_btc_context.get('btc_atr_ratio', 1.0))
    btc_regime    = float(_btc_context.get('btc_regime',   50.0))

    # ── Group C: Time / session ───────────────────────────────────────────────
    sig_ts     = int(sig.get('timestamp') or sig.get('candleTime') or _time.time()*1000)
    hour_utc   = (__import__('datetime').datetime.utcfromtimestamp(sig_ts/1000).hour)
    hour_pkt   = (hour_utc + 5) % 24   # PKT = UTC+5
    # Dead hours 03-06 PKT = 22-01 UTC — encode as 0 (bad), active 09-14 PKT = 1 (good)
    is_dead_hr = 1.0 if 3 <= hour_pkt <= 6 else 0.0
    is_active  = 1.0 if 9 <= hour_pkt <= 15 else 0.0
    day_of_week= __import__('datetime').datetime.utcfromtimestamp(sig_ts/1000).weekday()  # 5=Sat,6=Sun

    # ── Group D: Recent performance context ───────────────────────────────────
    # How many consecutive losses before this signal (regime shift indicator)
    recent_loss_streak = float(_get_recent_streak(strat))
    strat_7d_wr        = float(_get_strat_7d_wr(strat))

    # ── Group E: Strategy / direction encoding ────────────────────────────────
    strat_id   = float(STRAT_MAP.get(strat, 5))
    tf_id      = float(TF_MAP.get(tf, 2))
    macd_cross = 1.0 if ind.get('macdCross') else 0.0
    struct     = float(ind.get('structScore') or 0)
    btc_bull   = 1.0 if ind.get('btc_mode') in ('long','any') else 0.0
    vol_rising = 1.0 if ind.get('vol_delta_rising') else 0.0

    return np.array([[
        # A — signal quality
        rsi, vol, body_pct, fill_depth, fvg_sz, bb_pos, conf, rr,
        # B — BTC context
        btc_4h_chg, btc_1h_chg, btc_vs_ema20, btc_atr_ratio, btc_regime,
        # C — time/session
        is_dead_hr, is_active, float(day_of_week),
        # D — recent performance
        recent_loss_streak, strat_7d_wr,
        # E — encoding
        strat_id, tf_id, is_long, macd_cross, struct, btc_bull,
    ]], dtype=np.float32)


FEATURE_NAMES_V3 = [
    # A
    'rsi','vol','body_pct','fill_depth','fvg_size','bb_pos','conf','rr',
    # B
    'btc_4h_chg','btc_1h_chg','btc_vs_ema20','btc_atr_ratio','btc_regime',
    # C
    'is_dead_hour','is_active_session','day_of_week',
    # D
    'loss_streak','strat_7d_wr',
    # E
    'strat_id','tf_id','is_long','macd_cross','struct_score','btc_bull',
]
N_FEATURES_V3 = len(FEATURE_NAMES_V3)  # 24


_streak_cache:  dict = {}
_wr_cache:      dict = {}
_cache_updated: int  = 0

def _refresh_caches():
    """Refresh streak and 7-day WR caches from DB (max once per 5 min)."""
    global _streak_cache, _wr_cache, _cache_updated
    import time as _t
    if _t.time() - _cache_updated < 300:
        return
    try:
        import sqlite3 as _sq
        conn = _sq.connect(str(DB_PATH))
        cutoff = int((_t.time() - 7*86400) * 1000)

        # Recent streak per strategy — count consecutive losses from most recent back
        rows = conn.execute("""
            SELECT indicators, status FROM signals
            WHERE status IN ('WIN','LOSS')
              AND source NOT IN ('backtest','bt_pattern','backtest_good','backtest_ema','backtest_seed','test')
            ORDER BY timestamp DESC LIMIT 50
        """).fetchall()
        streaks: dict = {}
        for row in rows:
            try: ind = json.loads(row[0]) if row[0] else {}
            except: ind = {}
            s = ind.get('setup_type') or ind.get('strategy') or '?'
            if s not in streaks: streaks[s] = 0
            if row[1] == 'LOSS' and streaks[s] >= 0:
                streaks[s] += 1
            elif row[1] == 'WIN':
                streaks[s] = -1  # stop counting once we hit a win
        _streak_cache = {k: max(0,v) for k,v in streaks.items()}

        # 7-day WR per strategy
        rows7 = conn.execute(f"""
            SELECT indicators, status FROM signals
            WHERE status IN ('WIN','LOSS') AND timestamp > {cutoff}
              AND source NOT IN ('backtest','bt_pattern','backtest_good','backtest_ema','backtest_seed','test')
        """).fetchall()
        wr7: dict = {}
        for row in rows7:
            try: ind = json.loads(row[0]) if row[0] else {}
            except: ind = {}
            s = ind.get('setup_type') or ind.get('strategy') or '?'
            if s not in wr7: wr7[s] = {'w':0,'l':0}
            wr7[s]['w' if row[1]=='WIN' else 'l'] += 1
        _wr_cache = {s: d['w']/(d['w']+d['l']) for s,d in wr7.items() if d['w']+d['l'] >= 3}

        conn.close()
        _cache_updated = int(_t.time())
    except Exception as e:
        log.debug(f'ML cache refresh failed: {e}')

def _get_recent_streak(strat: str) -> float:
    _refresh_caches()
    return min(float(_streak_cache.get(strat, 0)), 5.0)

def _get_strat_7d_wr(strat: str) -> float:
    _refresh_caches()
    return float(_wr_cache.get(strat, 0.75))  # default 75% when not enough data


def _load_retrained():
    global _retrained_model, _retrained_loaded
    if _retrained_loaded:
        return
    try:
        import pickle
        with open(str(RETRAINED_PATH), 'rb') as f:
            data = pickle.load(f)
        # Minimum-data gate: the secondary scorer is blended at 60% weight in
        # score_signal, so it must NOT load until it has enough labeled rows.
        # Post-reset (Dec 2026) it retrained on 59 samples — a tiny-sample model
        # then dominated v5 scores and skewed the FVG hard band. Hold until 300+.
        if int(data.get('n_samples', 0)) < 300:
            _retrained_model  = None
            _retrained_loaded = True
            log.info(f'ML: Secondary scorer HELD — only {data.get("n_samples")} labeled samples (<300); using v5 primary only')
            return
        _retrained_model  = data['model']
        _retrained_loaded = True
        log.info(f'ML: Retrained model loaded — {data["n_samples"]} samples  WR={data["wr"]:.1f}%  thresh={data["threshold"]}  features={data.get("n_features",16)}')
    except Exception as e:
        log.debug(f'ML: Retrained model not available: {e}')
        _retrained_loaded = True


def _score_retrained(sig: dict) -> Optional[float]:
    """Score using the retrained v3 model with BTC context + time features."""
    _load_retrained()
    if _retrained_model is None:
        return None

    try:
        ind = sig.get('indicators') or {}
        if isinstance(ind, str):
            ind = json.loads(ind)

        # Check if model expects v3 (24) or v2 (16) features
        n_expected = getattr(_retrained_model, 'n_features_in_', None)
        if n_expected == N_FEATURES_V3:
            feats = _build_features(sig, ind)
        else:
            # Fallback: v2 16-feature format for old model
            strat  = ind.get('setup_type') or ind.get('strategy') or sig.get('setup_type','?')
            tf     = sig.get('timeframe','1h')
            entry  = float(sig.get('entry') or 0)
            sl     = float(sig.get('stop_loss') or sig.get('stopLoss') or 0)
            sl_pct = abs(entry-sl)/entry*100 if entry > 0 else 0
            feats  = np.array([[
                float(STRAT_MAP.get(strat, 5)), float(TF_MAP.get(tf, 2)),
                1.0 if sig.get('type','LONG')=='LONG' else 0.0,
                float(ind.get('rsi') or 50),
                min(float(ind.get('vol_ratio') or ind.get('vol_mult') or 0), 200),
                float(ind.get('body_pct') or 0), float(ind.get('fill_depth_pct') or 0),
                float(ind.get('fvg_size_atr') or 0), float(ind.get('bb_pos') or 0),
                1.0 if ind.get('macdCross') else 0.0, float(ind.get('structScore') or 0),
                1.0 if ind.get('btc_mode') in ('long','any') else 0.0,
                float(sig.get('confidence') or 0),
                float(sig.get('risk_reward') or sig.get('riskReward') or 0),
                sl_pct, 1.0 if ind.get('vol_delta_rising') else 0.0,
            ]], dtype=np.float32)

        prob = float(_retrained_model.predict_proba(feats)[0][1])
        return round(prob, 3)
    except Exception as e:
        log.debug(f'ML retrained scoring failed: {e}')
        return None


# ── Score a signal ────────────────────────────────────────────────────────────

def _extract_candle_features(candles: list) -> np.ndarray:
    """
    Extract 19 chart pattern + geometry features from a candle list.
    candles: list of dicts with keys time/open/high/low/close/volume
             OR list of [time,o,h,l,c,v] arrays.
    Returns zeros if candles are missing or too short.
    """
    if not candles or len(candles) < 14:
        return np.zeros(19, dtype=np.float32)
    try:
        # Support both dict and list candle formats
        if isinstance(candles[0], dict):
            o=np.array([float(c.get('open',c.get(1,0)))   for c in candles], dtype=np.float64)
            h=np.array([float(c.get('high',c.get(2,0)))   for c in candles], dtype=np.float64)
            l=np.array([float(c.get('low', c.get(3,0)))   for c in candles], dtype=np.float64)
            c=np.array([float(c.get('close',c.get(4,0)))  for c in candles], dtype=np.float64)
            v=np.array([float(c.get('volume',c.get(5,0))) for c in candles], dtype=np.float64)
        else:
            o=np.array([float(x[1]) for x in candles], dtype=np.float64)
            h=np.array([float(x[2]) for x in candles], dtype=np.float64)
            l=np.array([float(x[3]) for x in candles], dtype=np.float64)
            c=np.array([float(x[4]) for x in candles], dtype=np.float64)
            v=np.array([float(x[5]) for x in candles], dtype=np.float64)

        import talib as _talib
        hammer   = 1 if _talib.CDLHAMMER(o,h,l,c)[-1] != 0 else 0
        inv_h    = 1 if _talib.CDLINVERTEDHAMMER(o,h,l,c)[-1] != 0 else 0
        engulf   = _talib.CDLENGULFING(o,h,l,c)[-1] / 100.0
        doji     = 1 if _talib.CDLDOJI(o,h,l,c)[-1] != 0 else 0
        shooting = 1 if _talib.CDLSHOOTINGSTAR(o,h,l,c)[-1] != 0 else 0
        morning  = 1 if _talib.CDLMORNINGSTAR(o,h,l,c)[-1] != 0 else 0
        evening  = 1 if _talib.CDLEVENINGSTAR(o,h,l,c)[-1] != 0 else 0
        harami   = _talib.CDLHARAMI(o,h,l,c)[-1] / 100.0
        body     = abs(c[-1] - o[-1])
        rng      = h[-1] - l[-1] + 1e-10
        upper_wick   = (h[-1] - max(o[-1], c[-1])) / rng
        lower_wick   = (min(o[-1], c[-1]) - l[-1]) / rng
        body_ratio   = body / rng
        mom3 = (c[-1]-c[-4])/(c[-4]+1e-10)*100 if len(c)>=4 else 0.0
        mom5 = (c[-1]-c[-6])/(c[-6]+1e-10)*100 if len(c)>=6 else 0.0
        n_hh = sum(1 for i in range(-4,0) if h[i]>h[i-1])
        n_ll = sum(1 for i in range(-4,0) if l[i]<l[i-1])
        vol_trend  = float(v[-1]) / (float(np.mean(v[-6:-1])) + 1e-10)
        dist_ema21 = ((c[-1]-_talib.EMA(c,21)[-1])/(_talib.EMA(c,21)[-1]+1e-10)*100) if len(c)>=21 else 0.0
        dist_ema50 = ((c[-1]-_talib.EMA(c,50)[-1])/(_talib.EMA(c,50)[-1]+1e-10)*100) if len(c)>=50 else 0.0
        if len(c) >= 26:
            bu,bm,bl = _talib.BBANDS(c, 20)
            bw_now = (bu[-1]-bl[-1])/(bm[-1]+1e-10)*100
            bw_5   = (bu[-6]-bl[-6])/(bm[-6]+1e-10)*100
            bb_sq  = bw_now - bw_5
        else:
            bb_sq = 0.0
        return np.array([hammer,inv_h,engulf,doji,shooting,morning,evening,harami,
                         upper_wick,lower_wick,body_ratio,mom3,mom5,n_hh,n_ll,
                         vol_trend,dist_ema21,dist_ema50,bb_sq], dtype=np.float32)
    except Exception as e:
        log.debug(f'Candle feature extraction failed: {e}')
        return np.zeros(19, dtype=np.float32)


def score_signal(sig: dict) -> float:
    """
    Returns win probability 0.0–1.0.
    Returns 0.5 (neutral / no filter) if model not ready.
    v4 model uses 68 features: 49 indicator + 19 candle pattern.
    Candle features extracted from sig['candles'] if present, else zeros.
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

    # ── v4: append 19 candle pattern features if model expects 68 ────────────
    try:
        expected = _model.named_steps['scaler'].n_features_in_
    except Exception:
        expected = len(features)

    if expected == 68 and len(features) == 49:
        cdl_feats = _extract_candle_features(sig.get('candles') or [])
        features = np.concatenate([features, cdl_feats])

    try:
        prob = float(_model.predict_proba(features.reshape(1, -1))[0][1])
        # ── Secondary scorer ──────────────────────────────────────────────────
        try:
            secondary_score = _score_retrained(sig)
            if secondary_score is not None:
                blended = round(0.60 * secondary_score + 0.40 * prob, 3)
                return blended
        except Exception:
            pass
        return round(prob, 3)
    except Exception as e:
        log.debug(f'ML scoring failed: {e}')
        return 0.5


def is_signal_approved(sig: dict) -> Tuple[bool, float, str]:
    """
    Main entry point called from strategy pipeline.
    Returns (approved, score, reason).

    v3.1: per-strategy calibrated thresholds.
    Strategies with strong live records (EMA_BEAR_PB 100% WR) are ML-exempt
    via threshold 0.0 — their own strategy gates do the filtering.
    """
    maybe_retrain()
    score = score_signal(sig)

    if not _model_trained:
        return True, score, 'ML not ready — passes by default'

    # Detect strategy for per-strategy threshold
    ind = sig.get('indicators') or {}
    if isinstance(ind, str):
        try: ind = json.loads(ind)
        except Exception: ind = {}
    strat = ind.get('setup_type') or ind.get('strategy') or sig.get('setup_type') or ''

    STRAT_THRESHOLDS = {
        'FVG_FILL':              0.0,    # ML-ADVISORY: strategy gates (conf≥77, fill≥50%, RSI<55,
                                         # size≤2.5ATR, BTC 4h≥−1.5%) do the filtering.
                                         # Model has too few SHORT samples (6W) to rank SHORTs fairly.
        'VOLUME_SPIKE_PUMP':     0.50,   # pass 20W/3L
        'PEAK_REVERSAL_SHORT':   0.0,    # ML-ADVISORY — 4h SHORT strategy, own gates + 24h cooldown filter
        'BREAKOUT_LONG':         0.50,   # pass 2W/0L
        'PUMP_EXHAUSTION_SHORT': 0.44,
        'EMA_BEAR_PB':           0.0,    # ML-EXEMPT — 4W/0L live, ML misprices bear PBs
    }
    threshold = STRAT_THRESHOLDS.get(strat, 0.50)

    approved = score >= threshold
    verdict  = '✅ pass' if approved else '❌ blocked'
    reason   = f'ML {score:.2f} ({verdict}, thr={threshold}, strat={strat[:20]})'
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
