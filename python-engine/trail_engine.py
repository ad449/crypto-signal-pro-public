"""
trail_engine.py — Dynamic Step-Up Trailing Stop Engine
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

CONCEPT: Step-Up Trailing (requested by user)
  Instead of a fixed activation point, the trail moves in STEPS:

  +0.8R profit  → Move SL to breakeven (entry)        lock: 0R
  +1.5R profit  → Move SL to +0.5R                    lock: 0.5R
  +2.0R profit  → Move SL to +1.0R                    lock: 1.0R
  +2.5R profit  → Move SL to +1.5R                    lock: 1.5R
  +3.0R profit  → Move SL to +2.0R                    lock: 2.0R
  ... continues until TP hit

  This means:
  - You NEVER lose money once +0.8R is reached
  - You lock in MORE profit as price moves further
  - The gap stays at 0.5R per step (not a percentage — fixed R distance)

COMPARED TO:
  Fixed trail (1.8R activate, 0.5R gap):  MAGIC would have closed at +1.85R
  Step-up trail:                           MAGIC would have closed at ??? (backtest below)
"""

import numpy as np
from typing import Optional

# ── Step-up trail steps ───────────────────────────────────────────────────────
# (profit_R_threshold, new_SL_at_R)
# When price reaches profit_R_threshold, move SL to lock in new_SL_at_R
STEP_UP_TRAIL = [
    (0.8,  0.0),   # +0.8R hit → move SL to breakeven (0R)      — never lose
    (1.5,  0.5),   # +1.5R hit → move SL to +0.5R               — lock half TP
    (2.0,  1.0),   # +2.0R hit → move SL to +1.0R
    (2.5,  1.5),   # +2.5R hit → move SL to +1.5R
    (3.0,  2.0),   # +3.0R hit → move SL to +2.0R
    (3.5,  2.5),   # +3.5R hit → move SL to +2.5R
    (4.0,  3.0),   # +4.0R hit → move SL to +3.0R
    (5.0,  4.0),   # +5.0R hit → move SL to +4.0R
    (6.0,  5.0),   # +6.0R hit → move SL to +5.0R
    (7.0,  6.0),   # +7.0R hit → move SL to +6.0R
    (8.0,  7.0),   # +8.0R hit → move SL to +7.0R
    (10.0, 8.5),   # +10R hit  → move SL to +8.5R
    (12.0,10.5),   # +12R hit  → move SL to +10.5R
    (15.0,13.0),   # +15R hit  → move SL to +13.0R
    (20.0,18.0),   # +20R hit  → move SL to +18.0R   (WOOUSDT territory)
]

# ── ATR-based dynamic gap (for non-step approaches) ───────────────────────────
STRATEGY_PARAMS = {
    'RSI_REVERSAL':    {'activate_r': 1.0, 'atr_mult': 1.5, 'min_gap_r': 0.5},
    'EMA_PULLBACK':    {'activate_r': 1.2, 'atr_mult': 1.5, 'min_gap_r': 0.4},
    'CANDLE_REVERSAL': {'activate_r': 1.0, 'atr_mult': 1.5, 'min_gap_r': 0.5},
    'EMA_BEAR':        {'activate_r': 1.0, 'atr_mult': 2.0, 'min_gap_r': 0.5},
    'PATTERN':         {'activate_r': 1.5, 'atr_mult': 1.5, 'min_gap_r': 0.5},
}


def get_trail_params(strategy: str = '') -> dict:
    for k, v in STRATEGY_PARAMS.items():
        if k in strategy.upper():
            return v
    return {'activate_r': 1.0, 'atr_mult': 1.5, 'min_gap_r': 0.5}


# ── Step-up simulation ────────────────────────────────────────────────────────

def simulate_stepup_trail(
    candles_forward: list,
    entry:    float,
    sl:       float,
    tp:       float,
    is_long:  bool,
    steps:    list = None,
) -> dict:
    """
    Simulate step-up trailing stop on forward candles.

    Steps: list of (profit_R_threshold, lock_R) tuples.
    At each step: when peak profit reaches threshold, SL moves to lock_R above entry.

    Returns:
        status:        WIN | LOSS | OPEN
        rr_achieved:   R multiple at close
        exit_reason:   TP | TSL | SL | OPEN
        steps_hit:     list of steps activated
        peak_r:        maximum R profit reached
        trail_active:  was any step activated?
    """
    if steps is None:
        steps = STEP_UP_TRAIL

    sl_dist = abs(entry - sl)
    if sl_dist == 0 or not candles_forward:
        return {'status':'OPEN','rr_achieved':0,'exit_reason':'OPEN',
                'steps_hit':[],'peak_r':0,'trail_active':False}

    tsl           = sl       # current trailing SL level
    peak          = entry    # best price seen
    steps_hit     = []       # which steps have fired
    next_step_idx = 0        # index into steps list

    for c in candles_forward:
        # Update peak
        if is_long:
            if c['high'] > peak: peak = c['high']
        else:
            if c['low']  < peak: peak = c['low']

        # Current profit in R
        peak_r = (peak - entry) / sl_dist if is_long else (entry - peak) / sl_dist

        # Check if we should advance to next step
        while next_step_idx < len(steps):
            thresh_r, lock_r = steps[next_step_idx]
            if peak_r >= thresh_r:
                # Move SL to lock_r above entry
                new_tsl = (entry + lock_r * sl_dist) if is_long else (entry - lock_r * sl_dist)
                if is_long  and new_tsl > tsl: tsl = new_tsl
                if not is_long and new_tsl < tsl: tsl = new_tsl
                steps_hit.append((thresh_r, lock_r, round(peak_r, 2)))
                next_step_idx += 1
            else:
                break

        eff_sl = max(tsl, sl) if is_long else min(tsl, sl)
        hit_tp = (c['high'] >= tp) if is_long else (c['low']  <= tp)
        hit_sl = (c['low']  <= eff_sl) if is_long else (c['high'] >= eff_sl)

        if hit_tp and hit_sl:
            # Same candle — check open to determine order
            if (is_long and c['open'] >= tp) or (not is_long and c['open'] <= tp):
                rr = round(abs(tp - entry) / sl_dist, 2)
                return {'status':'WIN','rr_achieved':rr,'exit_reason':'TP',
                        'steps_hit':steps_hit,'peak_r':round(peak_r,2),'trail_active':len(steps_hit)>0}
            rr = (eff_sl-entry)/sl_dist if is_long else (entry-eff_sl)/sl_dist
            st = 'WIN' if rr > 0 else 'LOSS'
            return {'status':st,'rr_achieved':round(rr,2),
                    'exit_reason':'TSL' if steps_hit else 'SL',
                    'steps_hit':steps_hit,'peak_r':round(peak_r,2),'trail_active':len(steps_hit)>0}

        if hit_tp:
            rr = round(abs(tp - entry) / sl_dist, 2)
            return {'status':'WIN','rr_achieved':rr,'exit_reason':'TP',
                    'steps_hit':steps_hit,'peak_r':round(peak_r,2),'trail_active':len(steps_hit)>0}

        if hit_sl:
            rr = (eff_sl-entry)/sl_dist if is_long else (entry-eff_sl)/sl_dist
            st = 'WIN' if rr > 0 else 'LOSS'
            return {'status':st,'rr_achieved':round(rr,2),
                    'exit_reason':'TSL' if steps_hit else 'SL',
                    'steps_hit':steps_hit,'peak_r':round(peak_r,2),'trail_active':len(steps_hit)>0}

    # Still open
    cur   = candles_forward[-1]['close']
    cur_r = (cur-entry)/sl_dist if is_long else (entry-cur)/sl_dist
    return {'status':'OPEN','rr_achieved':round(cur_r,2),'exit_reason':'OPEN',
            'steps_hit':steps_hit,'peak_r':round(peak_r,2),'trail_active':len(steps_hit)>0}


# ── ATR-based dynamic trail (original) ───────────────────────────────────────

def compute_dynamic_trail(
    candles:    list,
    entry:      float,
    sl:         float,
    is_long:    bool   = True,
    strategy:   str    = '',
    activate_r: float  = None,
    atr_mult:   float  = None,
    min_gap_r:  float  = None,
) -> dict:
    """Compute ATR-based dynamic trail activation price and gap."""
    params = get_trail_params(strategy)
    act_r  = activate_r  if activate_r  is not None else params['activate_r']
    mult   = atr_mult    if atr_mult    is not None else params['atr_mult']
    min_r  = min_gap_r   if min_gap_r   is not None else params['min_gap_r']

    sl_dist = abs(entry - sl)

    if len(candles) >= 15:
        import talib
        highs  = np.array([c['high']  for c in candles[-20:]], dtype=np.float64)
        lows   = np.array([c['low']   for c in candles[-20:]], dtype=np.float64)
        closes = np.array([c['close'] for c in candles[-20:]], dtype=np.float64)
        atr_v  = talib.ATR(highs, lows, closes, 14)
        cur_atr = float(atr_v[-1]) if not np.isnan(atr_v[-1]) else sl_dist * 0.7
    else:
        cur_atr = sl_dist * 0.7

    dynamic_gap    = max(min_r * sl_dist, mult * cur_atr)
    trail_activate = entry + act_r * sl_dist if is_long else entry - act_r * sl_dist
    trail_dist_r   = dynamic_gap / sl_dist if sl_dist > 0 else min_r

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
    """Simulate ATR-based dynamic trailing stop."""
    params  = get_trail_params(strategy)
    act_r   = activate_r if activate_r is not None else params['activate_r']
    mult    = atr_mult   if atr_mult   is not None else params['atr_mult']
    min_r   = min_gap_r  if min_gap_r  is not None else params['min_gap_r']

    sl_dist = abs(entry - sl)
    if sl_dist == 0 or not candles_forward:
        return {'status':'OPEN','rr_achieved':0,'exit_price':entry,
                'exit_reason':'OPEN','trail_activated':False}

    tsl  = sl; peak = entry; ton = False

    for c in candles_forward:
        candle_range = c['high'] - c['low']
        cur_atr = max(candle_range, sl_dist * 0.3)

        if is_long:
            if c['high'] > peak: peak = c['high']
        else:
            if c['low']  < peak: peak = c['low']
        peak_r = abs(peak - entry) / sl_dist

        if not ton and peak_r >= act_r: ton = True
        if ton:
            dynamic_gap = max(min_r * sl_dist, mult * cur_atr)
            new_tsl = (peak - dynamic_gap) if is_long else (peak + dynamic_gap)
            if is_long  and new_tsl > tsl: tsl = new_tsl
            if not is_long and new_tsl < tsl: tsl = new_tsl

        eff_sl = max(tsl, sl) if is_long else min(tsl, sl)
        hit_tp = (c['high'] >= tp) if is_long else (c['low']  <= tp)
        hit_sl = (c['low']  <= eff_sl) if is_long else (c['high'] >= eff_sl)

        if hit_tp and hit_sl:
            if (is_long and c['open'] >= tp) or (not is_long and c['open'] <= tp):
                return {'status':'WIN','rr_achieved':round(abs(tp-entry)/sl_dist,2),
                        'exit_price':tp,'exit_reason':'TP','trail_activated':ton}
            rr = (eff_sl-entry)/sl_dist if is_long else (entry-eff_sl)/sl_dist
            return {'status':'WIN' if rr>0 else 'LOSS','rr_achieved':round(rr,2),
                    'exit_price':eff_sl,'exit_reason':'TSL' if ton else 'SL','trail_activated':ton}
        if hit_tp:
            return {'status':'WIN','rr_achieved':round(abs(tp-entry)/sl_dist,2),
                    'exit_price':tp,'exit_reason':'TP','trail_activated':ton}
        if hit_sl:
            rr = (eff_sl-entry)/sl_dist if is_long else (entry-eff_sl)/sl_dist
            return {'status':'WIN' if rr>0 else 'LOSS','rr_achieved':round(rr,2),
                    'exit_price':eff_sl,'exit_reason':'TSL' if ton else 'SL','trail_activated':ton}

    last = candles_forward[-1]['close']
    rr   = (last-entry)/sl_dist if is_long else (entry-last)/sl_dist
    return {'status':'OPEN','rr_achieved':round(rr,2),'exit_price':last,
            'exit_reason':'OPEN','trail_activated':ton}
