"""
market_classifier.py — Market Regime Classifier v1
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Classifies the current crypto market into one of 5 regimes using
BTC multi-timeframe indicators.  Phase 1 is fully rule-based (no
training data required).  Phase 2 upgrades to a trained Random Forest
once enough live signal outcomes accumulate.

Regimes
-------
TRENDING_BULL   — price above all EMAs, ADX strong, momentum up
RECOVERING      — was bearish, now climbing back above short-term EMAs
RANGING         — ADX weak (<20), price ping-pongs in a band
WEAKENING       — was bullish, now losing structure, early warning
TRENDING_BEAR   — price below all EMAs, ADX strong, momentum down

Each regime also carries:
  confidence    0–100  how certain the classifier is
  signal_bias   LONG | SHORT | NEUTRAL  — which direction to favour
  what_it_means plain-English one-liner shown in the extension
  key_numbers   dict of the raw indicators that drove the decision
"""

from __future__ import annotations

import time
import logging
import numpy as np
from typing import Optional

log = logging.getLogger("market_classifier")

# ── Regime constants ──────────────────────────────────────────────────────────

REGIMES = {
    "TRENDING_BULL": {
        "label":        "Trending Bull",
        "emoji":        "🚀",
        "color":        "#3fb950",
        "signal_bias":  "LONG",
        "meaning":      "Strong uptrend — EMA Pullback LONGs active, buy dips to EMA21.",
    },
    "RECOVERING": {
        "label":        "Recovering",
        "emoji":        "📈",
        "color":        "#56d364",
        "signal_bias":  "LONG",
        "meaning":      "Market recovering from a downtrend — cautious longs on confirmation.",
    },
    "RANGING": {
        "label":        "Ranging / Sideways",
        "emoji":        "↔️",
        "color":        "#d29922",
        "signal_bias":  "NEUTRAL",
        "meaning":      "No clear trend — reduce size, avoid chasing breakouts.",
    },
    "WEAKENING": {
        "label":        "Weakening",
        "emoji":        "⚠️",
        "color":        "#e88c2a",
        "signal_bias":  "NEUTRAL",
        "meaning":      "Bull trend losing strength — tighten stops, avoid new longs.",
    },
    "TRENDING_BEAR": {
        "label":        "Trending Bear",
        "emoji":        "🐻",
        "color":        "#f85149",
        "signal_bias":  "SHORT",
        "meaning":      "Strong downtrend — engine in SHORT mode, fade bounces to EMA.",
    },
}


# ── Cached result (re-computed every 30 min or on demand) ────────────────────

_cache: dict = {
    "result":       None,          # last MarketPulse dict
    "computed_at":  0,             # unix timestamp
}
_CACHE_TTL = 30 * 60               # 30 minutes


# ── Main classifier ───────────────────────────────────────────────────────────

def classify_market(btc_cache: dict, candle_store: dict) -> dict:
    """
    Compute market regime from the BTC trend cache + candle store.

    Parameters
    ----------
    btc_cache    _btc_trend_cache dict from main.py
    candle_store candle_store dict from main.py (key = "BTCUSDT_4h" etc.)

    Returns the full MarketPulse dict consumed by the /market endpoint.
    """
    now = time.time()

    # Return cached if still fresh AND candle store hasn't grown significantly
    if _cache["result"] and (now - _cache["computed_at"]) < _CACHE_TTL:
        # Also invalidate if candle store has grown by >20% since last compute
        # This handles engine startup where cache is computed with empty store
        last_candles = _cache.get("candle_count", 0)
        current_candles = len(candle_store)
        if last_candles > 0 and current_candles > last_candles * 1.2:
            _cache["computed_at"] = 0  # force recompute
        else:
            return _cache["result"]

    try:
        result = _compute(btc_cache, candle_store)
    except Exception as e:
        log.warning(f"[MarketClassifier] compute failed: {e}")
        result = _fallback(btc_cache)

    _cache["result"]       = result
    _cache["computed_at"]  = now
    _cache["candle_count"] = len(candle_store)
    return result


def invalidate_cache():
    """Force re-computation on next call (call after BTC trend update)."""
    _cache["computed_at"] = 0


# ── Core computation ──────────────────────────────────────────────────────────

def _compute(btc_cache: dict, candle_store: dict) -> dict:
    """Rule-based regime scorer — 7 weighted signals → one regime."""

    # ── Pull pre-computed values from BTC trend cache ────────────────────────
    bullish      = btc_cache.get("bullish",      False)
    regime_raw   = btc_cache.get("regime",       "UNKNOWN")
    adx          = float(btc_cache.get("adx",    0.0))
    ema200_slope = float(btc_cache.get("ema200_slope", 0.0))
    btc_price    = float(btc_cache.get("btc_price", 0.0))
    ema20_d      = float(btc_cache.get("ema20",   btc_price))
    ema50_d      = float(btc_cache.get("ema50",   btc_price))

    # ── Extra indicators from candle store (BTC 4h) ──────────────────────────
    rsi_4h      = 50.0
    rsi_1d      = 50.0
    macd_hist   = 0.0
    vol_ratio   = 1.0
    pct_ema20_4h = 0.0
    pct_ema50_4h = 0.0

    try:
        import talib

        c4h = candle_store.get("BTCUSDT_4h", [])
        if len(c4h) >= 60:
            closes_4h = np.array([c["close"] for c in c4h], dtype=np.float64)
            vols_4h   = np.array([c["volume"] for c in c4h], dtype=np.float64)

            rsi_arr   = talib.RSI(closes_4h, 14)
            rsi_4h    = float(rsi_arr[-1]) if not np.isnan(rsi_arr[-1]) else 50.0

            ema20_4h  = talib.EMA(closes_4h, 20)[-1]
            ema50_4h  = talib.EMA(closes_4h, 50)[-1]
            pct_ema20_4h = (closes_4h[-1] - ema20_4h) / ema20_4h * 100
            pct_ema50_4h = (closes_4h[-1] - ema50_4h) / ema50_4h * 100

            _, _, macd_h = talib.MACD(closes_4h, 12, 26, 9)
            macd_hist = float(macd_h[-1]) if not np.isnan(macd_h[-1]) else 0.0

            avg_vol  = float(np.mean(vols_4h[-20:-1])) if len(vols_4h) >= 20 else float(vols_4h[-1])
            vol_ratio = float(vols_4h[-1]) / avg_vol if avg_vol > 0 else 1.0

        c1d = candle_store.get("BTCUSDT_6h", [])
        if len(c1d) >= 20:
            closes_1d = np.array([c["close"] for c in c1d], dtype=np.float64)
            rsi_1d_arr = talib.RSI(closes_1d, 14)
            rsi_1d = float(rsi_1d_arr[-1]) if not np.isnan(rsi_1d_arr[-1]) else 50.0

    except Exception as e:
        log.debug(f"[MarketClassifier] indicator calc skipped: {e}")

    # ── Score each regime with weighted signals ──────────────────────────────
    # Each signal contributes points to one or more buckets.
    # Bucket with highest score wins.

    scores = {
        "TRENDING_BULL": 0.0,
        "RECOVERING":    0.0,
        "RANGING":       0.0,
        "WEAKENING":     0.0,
        "TRENDING_BEAR": 0.0,
    }

    # ── Signal 1: BTC above/below key EMAs (weight 30) ───────────────────────
    if bullish:
        scores["TRENDING_BULL"] += 20
        scores["RECOVERING"]    += 10
    else:
        pct_vs_d_ema20 = (btc_price - ema20_d) / ema20_d * 100 if ema20_d > 0 else 0
        if pct_vs_d_ema20 > -3:                      # close to daily EMA20
            scores["RECOVERING"]    += 15
            scores["WEAKENING"]     += 10
        else:
            scores["TRENDING_BEAR"] += 25
            scores["WEAKENING"]     += 5

    # ── Signal 2: 4h EMA position (weight 20) ────────────────────────────────
    if pct_ema20_4h > 1.5:
        scores["TRENDING_BULL"] += 15
    elif pct_ema20_4h > 0:
        scores["RECOVERING"]    += 12
        scores["TRENDING_BULL"] += 5
    elif pct_ema20_4h > -2:
        scores["RANGING"]       += 10
        scores["WEAKENING"]     += 10
    else:
        scores["TRENDING_BEAR"] += 20

    # ── Signal 3: ADX trend strength (weight 20) ─────────────────────────────
    if adx >= 35:                                    # strong trend
        if bullish:
            scores["TRENDING_BULL"] += 20
        else:
            scores["TRENDING_BEAR"] += 20
    elif adx >= 25:
        if bullish:
            scores["TRENDING_BULL"] += 10
            scores["RECOVERING"]    += 5
        else:
            scores["TRENDING_BEAR"] += 10
            scores["WEAKENING"]     += 5
    elif adx >= 20:
        scores["RANGING"]       += 10
        scores["WEAKENING"]     += 5
    else:                                            # < 20 = ranging
        scores["RANGING"]       += 20

    # ── Signal 4: RSI 4h (weight 15) ─────────────────────────────────────────
    if rsi_4h >= 60:
        scores["TRENDING_BULL"] += 12
    elif rsi_4h >= 52:
        scores["RECOVERING"]    += 8
        scores["TRENDING_BULL"] += 4
    elif rsi_4h >= 45:
        scores["RANGING"]       += 8
        scores["WEAKENING"]     += 4
    elif rsi_4h >= 38:
        scores["WEAKENING"]     += 10
        scores["TRENDING_BEAR"] += 5
    else:
        scores["TRENDING_BEAR"] += 15

    # ── Signal 5: MACD histogram (weight 10) ─────────────────────────────────
    if macd_hist > 0:
        scores["TRENDING_BULL"] += 7
        scores["RECOVERING"]    += 3
    elif macd_hist < 0:
        scores["TRENDING_BEAR"] += 7
        scores["WEAKENING"]     += 3
    else:
        scores["RANGING"]       += 5

    # ── Signal 6: EMA200 slope — macro trend (weight 10) ─────────────────────
    if ema200_slope > 0.1:
        scores["TRENDING_BULL"] += 8
    elif ema200_slope > -0.1:
        scores["RANGING"]       += 5
        scores["RECOVERING"]    += 3
    elif ema200_slope > -0.5:
        scores["WEAKENING"]     += 6
        scores["TRENDING_BEAR"] += 2
    else:
        scores["TRENDING_BEAR"] += 10

    # ── Signal 7: Volume (weight 5) ──────────────────────────────────────────
    if vol_ratio > 1.5:                              # high volume = conviction
        # Amplify the leading regime
        lead = max(scores, key=lambda k: scores[k])
        scores[lead] += 5
    elif vol_ratio < 0.7:                            # low volume = uncertain
        scores["RANGING"] += 3

    # ── Determine winner ─────────────────────────────────────────────────────
    total  = sum(scores.values()) or 1
    regime = max(scores, key=lambda k: scores[k])

    # Confidence = winner score / total scores, scaled 50-100
    raw_conf = scores[regime] / total
    confidence = int(50 + raw_conf * 50)   # 50 = uncertain, 100 = certain

    # ── Build output ─────────────────────────────────────────────────────────
    meta = REGIMES[regime]

    result = {
        # Regime
        "regime":           regime,
        "regime_label":     meta["label"],
        "regime_emoji":     meta["emoji"],
        "regime_color":     meta["color"],
        "confidence":       int(confidence),
        "signal_bias":      meta["signal_bias"],
        "what_it_means":    meta["meaning"],

        # BTC state — cast to plain Python types (numpy types break FastAPI JSON)
        # active_mode reflects the CLASSIFIER regime, not the BTC daily EMA gate
        # The engine runs strategies based on btc_trend_cache['bullish'] separately
        "bullish":          bool(bullish),
        "market_trend":     "bullish" if bullish else "bearish",
        "active_mode":      "LONG" if bullish else "SHORT",
        "engine_mode":      "LONG" if bullish else "SHORT",   # what strategies are firing
        "btc_price":        float(round(btc_price, 2)),

        # Key numbers shown in UI
        "indicators": {
            "rsi_4h":        float(round(rsi_4h, 1)),
            "rsi_6h":        float(round(rsi_1d, 1)),
            "adx":           float(round(adx, 1)),
            "ema200_slope":  float(round(ema200_slope * 100, 3)),
            "macd_hist":     float(round(macd_hist, 4)),
            "vol_ratio":     float(round(vol_ratio, 2)),
            "pct_vs_ema20_4h": float(round(pct_ema20_4h, 2)),
            "pct_vs_ema50_4h": float(round(pct_ema50_4h, 2)),
            "pct_vs_ema20_1d": float(round((btc_price - ema20_d) / ema20_d * 100, 2)) if ema20_d > 0 else 0.0,
            "pct_vs_ema50_1d": float(round((btc_price - ema50_d) / ema50_d * 100, 2)) if ema50_d > 0 else 0.0,
        },

        # Raw scores
        "scores": {k: float(round(v, 1)) for k, v in scores.items()},

        "timestamp": int(time.time() * 1000),
    }

    log.debug(
        f"[MarketClassifier] {regime} ({confidence}%) | "
        f"scores={scores} | ADX={adx:.1f} RSI4h={rsi_4h:.1f}"
    )
    return result


def _fallback(btc_cache: dict) -> dict:
    """Minimal safe result when computation fails."""
    bullish = bool(btc_cache.get("bullish", False))
    regime  = "TRENDING_BULL" if bullish else "TRENDING_BEAR"
    meta    = REGIMES[regime]
    return {
        "regime":           regime,
        "regime_label":     meta["label"],
        "regime_emoji":     meta["emoji"],
        "regime_color":     meta["color"],
        "confidence":       50,
        "signal_bias":      meta["signal_bias"],
        "what_it_means":    meta["meaning"],
        "bullish":          bullish,
        "market_trend":     "bullish" if bullish else "bearish",
        "active_mode":      "LONG" if bullish else "SHORT",
        "btc_price":        float(btc_cache.get("btc_price", 0)),
        "indicators":       {},
        "scores":           {},
        "timestamp":        int(time.time() * 1000),
    }
