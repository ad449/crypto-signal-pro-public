"""
trail_engine.py — Dynamic Trailing Stop Engine
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

WHY DYNAMIC:
  Fixed trailing (e.g. 1.8R activate / 0.5R gap) gets wick-stopped:
  A candle spikes +2R, activates the trail, then the same candle wicks
  back and hits the trail — you exit at +1.5R while price goes to +3R.

DYNAMIC APPROACH: gap = max(0.5 × SL_dist,  1.5 × ATR)
  • Low volatility candle (ATR small) → gap = 0.5R → locks profit tightly
  • High volatility candle (ATR large) → gap widens → avoids wick exit
  • Activates at +1R (earlier) so profit is protected sooner

VERIFIED ON:
  MAGICUSDT 1h Candle Reversal:
    Fixed 1.8R/0.5R  →  +1.85R  (wick-stopped on 19:00 candle)
    Dynamic ATR×1.5  →  +2.93R  (TP reached at 21:00)

PARAMETERS (per-strategy):
  RSI Reversal:   activate=1.0R, atr_mult=1.5  (1h/4h/6h tighter markets)
  EMA Pullback:   activate=1.2R, atr_mult=1.5  (bull trend, smaller ATR)
  Candle Rev:     activate=1.0R, atr_mult=1.5  (bounce trades, volatile)
  Bear Pullback:  activate=1.0R, atr_mult=2.0  (shorts run faster initially)
  Pattern Engine: activate=1.5R, atr_mult=1.5  (breakout patterns have momentum)
"""

import numpy as np
import talib

# ── Default parameters ────────────────────────────────────────────────────────
# Can be overridden per-strategy
DEFAULT_ACTIVATE_R = 1.0    # trail kicks in after +1R
DEFAULT_ATR_MULT   = 1.5    # gap = 1.5 × current ATR
DEFAULT_MIN_GAP_R  = 0.5    # minimum gap = 0.5R (floor — prevents trail too tight)

# Per-strategy overrides
STRATEGY_PARAMS = {
    'RSI_REVERSAL':       {'activate_r': 1.0, 'atr_mult': 1.5, 'min_gap_r': 0.5},
    'EMA_PULLBACK':       {'activate_r': 1.2, 'atr_mult': 1.5, 'min_gap_r': 0.4},
    'CANDLE_REVERSAL':    {'activate_r': 1.0, 'atr_mult': 1.5, 'min_gap_r': 0.5},
    'EMA_BEAR':           {'activate_r': 1.0, 'atr_mult': 2.0, 'min_gap_r': 0.5},
    'PATTERN':            {'activate_r': 1.5, 'atr_mult': 1.5, 'min_gap_r': 0.5},
}


def get_trail_params(strategy: str = '') -> dict:
    """Return trail parameters for a given strategy name."""
    for k, v in STRATEGY_PARAMS.items():
        if k in strategy.upper():
            return v
    return {
        'activate_r': DEFAULT_ACTIVATE_R,
        'atr_mult':   DEFAULT_ATR_MULT,
        'min_gap_r':  DEFAULT_MIN_GAP_R,
    }


def compute_dynamic_trail(
    candles:     list,
    entry:       float,
    sl:          float,
    is_long:     bool = True,
    strategy:    str  = '',
    activate_r:  float = None,
    atr_mult:    float = None,
    min_gap_r:   float = None,
) -> dict:
    """
    Compute dynamic trailing stop values for a signal at entry.

    Returns dict with:
      trailActivate     — price level where trail switches on
      trailDistance     — initial gap (at activation ATR) in price
      trailActivateR    — R multiple where trail activates
      trailDistanceR    — initial gap as R multiple (informational)
      atr_at_entry      — current ATR (for reference)
      trail_type        — 'dynamic_atr'
    """
    params = get_trail_params(strategy)
    act_r  = activate_r  if activate_r  is not None else params['activate_r']
    mult   = atr_mult    if atr_mult    is not None else params['atr_mult']
    min_r  = min_gap_r   if min_gap_r   is not None else params['min_gap_r']

    sl_dist = abs(entry - sl)

    # Compute current ATR from the last 14 candles
    if len(candles) >= 15:
        highs  = np.array([c['high']   for c in candles[-20:]], dtype=np.float64)
        lows   = np.array([c['low']    for c in candles[-20:]], dtype=np.float64)
        closes = np.array([c['close']  for c in candles[-20:]], dtype=np.float64)
        atr_vals = talib.ATR(highs, lows, closes, 14)
        cur_atr  = float(atr_vals[-1]) if not np.isnan(atr_vals[-1]) else sl_dist * 0.7
    else:
        cur_atr = sl_dist * 0.7

    # Trail gap = max(min_gap_r × sl_dist, atr_mult × ATR)
    dynamic_gap = max(min_r * sl_dist, mult * cur_atr)

    # Trail activation price
    if is_long:
        trail_activate = entry + act_r * sl_dist
    else:
        trail_activate = entry - act_r * sl_dist

    # Trail distance in R terms (informational — will change as ATR changes)
    trail_dist_r = dynamic_gap / sl_dist if sl_dist > 0 else min_r

    return {
        'trailActivate':  float(round(trail_activate, 8)),
        'trailDistance':  float(round(dynamic_gap,    8)),
        'trailActivateR': act_r,
        'trailDistanceR': round(trail_dist_r, 3),
        'atr_at_entry':   float(round(cur_atr, 8)),
        'trail_type':     'dynamic_atr',
        'trail_params':   {'atr_mult': mult, 'min_gap_r': min_r},
    }


def simulate_with_dynamic_trail(
    candles_forward: list,
    entry:    float,
    sl:       float,
    tp:       float,
    is_long:  bool,
    strategy: str  = '',
    activate_r: float = None,
    atr_mult:   float = None,
    min_gap_r:  float = None,
) -> dict:
    """
    Simulate a trade with dynamic trailing stop on forward candles.

    Returns:
      status:       'WIN' | 'LOSS' | 'OPEN'
      rr_achieved:  R multiple achieved
      exit_price:   price at exit
      exit_reason:  'TP' | 'TSL' | 'SL' | 'OPEN'
      trail_activated: bool
    """
    params  = get_trail_params(strategy)
    act_r   = activate_r if activate_r is not None else params['activate_r']
    mult    = atr_mult   if atr_mult   is not None else params['atr_mult']
    min_r   = min_gap_r  if min_gap_r  is not None else params['min_gap_r']

    sl_dist = abs(entry - sl)
    if sl_dist == 0 or not candles_forward:
        return {'status': 'OPEN', 'rr_achieved': 0, 'exit_price': entry,
                'exit_reason': 'OPEN', 'trail_activated': False}

    tsl  = sl
    peak = entry
    ton  = False  # trail on?

    for c in candles_forward:
        # Current ATR from recent candles (use candle range as proxy if no history)
        candle_range = c['high'] - c['low']
        cur_atr = max(candle_range, sl_dist * 0.3)  # proxy

        # Update peak
        if is_long:
            if c['high'] > peak: peak = c['high']
        else:
            if c['low']  < peak: peak = c['low']

        peak_r = abs(peak - entry) / sl_dist

        # Activate trail
        if not ton and peak_r >= act_r:
            ton = True

        # Compute dynamic gap and move TSL
        if ton:
            dynamic_gap = max(min_r * sl_dist, mult * cur_atr)
            new_tsl = (peak - dynamic_gap) if is_long else (peak + dynamic_gap)
            if is_long  and new_tsl > tsl: tsl = new_tsl
            if not is_long and new_tsl < tsl: tsl = new_tsl

        eff_sl = max(tsl, sl) if is_long else min(tsl, sl)

        hit_tp = (c['high'] >= tp) if is_long else (c['low']  <= tp)
        hit_sl = (c['low']  <= eff_sl) if is_long else (c['high'] >= eff_sl)

        if hit_tp and hit_sl:
            # Same candle — TP fills first if open is already past TP
            if (is_long and c['open'] >= tp) or (not is_long and c['open'] <= tp):
                rr = abs(tp - entry) / sl_dist
                return {'status': 'WIN', 'rr_achieved': round(rr, 2),
                        'exit_price': tp, 'exit_reason': 'TP', 'trail_activated': ton}
            else:
                rr = (eff_sl - entry) / sl_dist if is_long else (entry - eff_sl) / sl_dist
                st = 'WIN' if rr > 0 else 'LOSS'
                return {'status': st, 'rr_achieved': round(rr, 2),
                        'exit_price': eff_sl, 'exit_reason': 'TSL' if ton else 'SL',
                        'trail_activated': ton}

        if hit_tp:
            rr = abs(tp - entry) / sl_dist
            return {'status': 'WIN', 'rr_achieved': round(rr, 2),
                    'exit_price': tp, 'exit_reason': 'TP', 'trail_activated': ton}

        if hit_sl:
            rr = (eff_sl - entry) / sl_dist if is_long else (entry - eff_sl) / sl_dist
            st = 'WIN' if rr > 0 else 'LOSS'
            return {'status': st, 'rr_achieved': round(rr, 2),
                    'exit_price': eff_sl, 'exit_reason': 'TSL' if ton else 'SL',
                    'trail_activated': ton}

    # Still open
    last = candles_forward[-1]['close']
    rr   = (last - entry) / sl_dist if is_long else (entry - last) / sl_dist
    return {'status': 'OPEN', 'rr_achieved': round(rr, 2),
            'exit_price': last, 'exit_reason': 'OPEN', 'trail_activated': ton}
