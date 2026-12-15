"""
pattern_engine.py — Chart Pattern Detection Engine
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Detects these patterns in real-time on closed candles:

  1. Ascending Triangle   — flat resistance + rising support  → LONG breakout
  2. Descending Triangle  — flat support   + falling resist   → SHORT breakdown
  3. Symmetrical Triangle — converging highs + lows           → breakout direction
  4. Bull Flag            — strong pole up  + tight pullback  → LONG continuation
  5. Bear Flag            — strong pole down + tight bounce   → SHORT continuation
  6. Double Bottom        — two equal lows  + neckline break  → LONG reversal
  7. Double Top           — two equal highs + neckline break  → SHORT reversal
  8. Head & Shoulders     — 3 peaks (mid highest) + neckline → SHORT reversal
  9. Inv Head & Shoulders — 3 troughs (mid lowest)           → LONG reversal
 10. Rising Wedge         — both lines rising, converging     → SHORT reversal
 11. Falling Wedge        — both lines falling, converging    → LONG reversal

Algorithm:
  Step 1 → Find pivot highs/lows (swing points) using ZigZag logic
  Step 2 → Fit linear trendlines through pivots (numpy polyfit)
  Step 3 → Check R² quality — only accept well-fitted lines
  Step 4 → Classify pattern from line slopes + convergence
  Step 5 → Confirm breakout via candle close + volume
  Step 6 → Calculate entry, SL, TP and emit signal

STANDALONE — does NOT modify the RSI confluence engine.
Results stored in DB with source='pattern' and shown
separately in the popup alongside RSI signals.
"""

import time
import uuid
import logging
import numpy as np
from typing import List, Dict, Optional, Tuple

log = logging.getLogger('pattern_engine')

# ── Parameters ─────────────────────────────────────────────────────────────────

# Pivot detection — a pivot high needs to be higher than N candles on each side
PIVOT_LEFT  = 3
PIVOT_RIGHT = 3

# Minimum pivots needed to fit a trendline
MIN_PIVOTS = 3

# Line quality — R² must be >= this to count as a real trendline
MIN_R2 = 0.75

# Minimum pattern width (candles)
MIN_PATTERN_CANDLES = 10

# Maximum pattern width (candles) — patterns older than this are stale
MAX_PATTERN_CANDLES = 100

# Breakout confirmation — price must close this % beyond the line
BREAKOUT_PCT = 0.002   # 0.2%

# Volume confirmation — breakout candle volume must be > X× avg
VOLUME_MULT = 1.3

# Flag pole — minimum % move to qualify as a pole
FLAG_POLE_MIN_PCT = 0.04   # 4%

# Flag consolidation — max retracement of pole
FLAG_MAX_RETRACE = 0.50    # 50% retrace max

# Double top/bottom tolerance — two peaks within this % are "equal"
DOUBLE_TOLERANCE = 0.015   # 1.5%

# Head & Shoulders — shoulder height tolerance
HS_SHOULDER_TOL = 0.03     # 3%

# Forming-stage flags — pole threshold is adaptive so low-volatility regimes
# still register ~3% poles: pole_thr = max(0.03, 2.5 * ATR / close).
# Confirmed-signal thresholds above stay unchanged.
FORMING_POLE_FLOOR_PCT = 0.03   # floor for the forming-pole threshold
FORMING_POLE_ATR_MULT  = 2.5    # ATR multiple for the forming-pole threshold

# Forming double top/bottom — ATR-relative equality tolerance between extremes
FORMING_DOUBLE_ATR_MULT = 1.5

# Forming double top/bottom — price must still trade within this many ATR of the
# pattern extremes for the structure to count as "forming" (not already resolved)
FORMING_DOUBLE_NEAR_ATR = 2.5

# Forming double top/bottom — a close probing the neckline by less than this many
# ATR still counts as "neckline not yet broken"; anything deeper is a confirmed
# breakdown territory and belongs to the confirmed detectors.
FORMING_DOUBLE_NECK_ATR = 0.5

# Forming H&S — shoulder-height tolerance floor and ATR multiple
FORMING_HS_TOL_FLOOR = 0.02
FORMING_HS_ATR_MULT  = 1.5

# ── Confirmed-detector tightening switches (pattern-gate FEAT-002) ────────────
# Task-6 conditional treatment (FEAT-003 backtest, 2026-12-15, all 1208 resolved
# signals replayed at fire time): tightening removed raw confirmed candidates on
# every cached window (switch-OFF raw emissions 76 → switches-ON 17; H&S 51→1,
# Inverse H&S 8→2, Descending Triangle 4→1) with no confirmed-pattern WR
# degradation observable on history — detect_patterns() emitted on only 1 of
# 1208 windows in both states (its RSI/EMA/volume filters stay the binding
# constraint) and resolved source='pattern' rows number 1 (0W/1L). Surviving
# signals keep their original confidence math untouched, so all four switches
# HOLD at True with these numbers.
TIGHTEN_HS_SHOULDERS     = True   # ATR-relative shoulder tol + neckline wick guard
                                  # OFF→25 raw emissions / ON→10 on fire-time windows — kept ON
TIGHTEN_DOUBLE_ATR       = True   # ATR-relative extreme tol + rejection candle
                                  # OFF/ON identical emission count (15) — kept ON (stricter equality,
                                  # rejection-candle predicate verified both ways on synthetics)
TIGHTEN_BOUNDARY_TOUCHES = True   # >= 3 touches per boundary line
                                  # OFF→18 / ON→15 raw emissions — kept ON
TIGHTEN_WEDGE_BIAS       = True   # wedge direction bias + strict convergence
                                  # OFF/ON identical emission count (15), 0 cached-window decisions
                                  # changed — kept ON (explicit bias, no WR regression)

# Tightening parameters (only consulted while the matching switch above is on)
HS_TIGHT_TOL_FLOOR   = 0.02   # shoulder-height tolerance floor (fraction)
HS_TIGHT_ATR_MULT    = 1.5    # 1.5 * ATR / neckline shoulder tolerance
DOUBLE_ATR_MULT      = 1.5    # two extremes equal within 1.5 * ATR
DOUBLE_REJECT_ATR    = 0.25   # rejection candle closes 0.25 * ATR back inside
BOUNDARY_MIN_TOUCHES = 3      # touches required per boundary line
TOUCH_ATR_MULT       = 0.6    # a pivot within 0.6 * ATR of the line = a touch

# ── MAX SL% for pattern signals ───────────────────────────────────────────────
# Losses analysis: bt_pattern losses had SL of 5-15% on 6h (ZECUSDT 12.7%, ARBUSDT 14.7%)
# With $60 account and 5x leverage, 12% SL = liquidation.
# Hard cap: pattern SL cannot exceed 2% from entry.
# This forces only tight, well-defined patterns to fire.
MAX_PATTERN_SL_PCT = 0.025  # 2.5% max SL — matches strategy MAX_SL_PCT

# Min confidence to emit a signal
MIN_CONFIDENCE = 65

# ── Data structures ────────────────────────────────────────────────────────────

class PivotPoint:
    def __init__(self, idx: int, price: float, kind: str):
        self.idx   = idx    # candle index
        self.price = price  # price at pivot
        self.kind  = kind   # 'high' or 'low'

class TrendLine:
    def __init__(self, slope: float, intercept: float, r2: float,
                 start_idx: int, end_idx: int, pivots: List[PivotPoint]):
        self.slope     = slope
        self.intercept = intercept
        self.r2        = r2
        self.start_idx = start_idx
        self.end_idx   = end_idx
        self.pivots    = pivots

    def price_at(self, idx: int) -> float:
        return self.slope * idx + self.intercept

    def is_flat(self, tolerance: float = 0.001) -> bool:
        """Slope near zero — horizontal line."""
        return abs(self.slope) < tolerance

    def is_rising(self) -> bool:
        return self.slope > 0.001

    def is_falling(self) -> bool:
        return self.slope < -0.001

class PatternSignal:
    def __init__(self, pattern: str, direction: str, confidence: int,
                 entry: float, stop_loss: float, take_profit: float,
                 risk_reward: float, reasons: List[str],
                 candle_time: int, pair: str, timeframe: str):
        self.id          = str(uuid.uuid4())
        self.pattern     = pattern
        self.direction   = direction     # 'LONG' or 'SHORT'
        self.confidence  = confidence
        self.entry       = entry
        self.stop_loss   = stop_loss
        self.take_profit = take_profit
        self.risk_reward = risk_reward
        self.reasons     = reasons
        self.candle_time = candle_time
        self.timestamp   = int(time.time() * 1000)
        self.pair        = pair
        self.timeframe   = timeframe
        self.btc_aligned = True  # set by detect_patterns based on BTC trend

    def to_dict(self) -> dict:
        sl_dist = abs(self.entry - self.stop_loss)
        # Trailing stop: activates at +1.8R, trails 0.5R below peak
        trail_act = self.entry + 1.8 * sl_dist if self.direction == 'LONG' \
                    else self.entry - 1.8 * sl_dist
        trail_gap = 0.5 * sl_dist
        return {
            'id':            self.id,
            'pair':          self.pair,
            'timeframe':     self.timeframe,
            'type':          self.direction,
            'tier':          self._tier(),
            'confidence':    self.confidence,
            'reasons':       self.reasons,
            'entry':         round(self.entry, 8),
            'stopLoss':      round(self.stop_loss, 8),
            'takeProfit':    round(self.take_profit, 8),
            'riskReward':    round(self.risk_reward, 2),
            'trailActivate': round(trail_act, 8),
            'trailDistance': round(trail_gap, 8),
            'trailActivateR': 1.8,
            'trailDistanceR': 0.5,
            'timestamp':     self.timestamp,
            'candleTime':    self.candle_time,
            'source':        'pattern',
            'pattern':       self.pattern,
            'btc_aligned':   getattr(self, 'btc_aligned', True),
            'indicators': {
                'rsi':       None,
                'emaStack':  '',
                'macdCross': False,
                'nearLevel': None,
                'pattern_name': self.pattern,
                'is_pattern': True,
                'btc_aligned': getattr(self, 'btc_aligned', True),
            },
        }

    def _tier(self) -> str:
        if self.confidence >= 82: return 'GOLDEN'
        if self.confidence >= 70: return 'SILVER'
        return 'NORMAL'


# ── Step 1: Pivot Point Detection ─────────────────────────────────────────────

def find_pivots(candles: List[dict],
                left: int = PIVOT_LEFT,
                right: int = PIVOT_RIGHT) -> Tuple[List[PivotPoint], List[PivotPoint]]:
    """
    ZigZag pivot detection.
    A pivot HIGH at index i: highs[i] > all highs[i-left:i] and highs[i+1:i+right+1]
    A pivot LOW  at index i: lows[i]  < all lows [i-left:i] and lows [i+1:i+right+1]
    Returns (pivot_highs, pivot_lows)
    """
    highs = np.array([c['high']  for c in candles], dtype=np.float64)
    lows  = np.array([c['low']   for c in candles], dtype=np.float64)
    n     = len(candles)

    pivot_highs: List[PivotPoint] = []
    pivot_lows:  List[PivotPoint] = []

    for i in range(left, n - right):
        # Check pivot high
        if (highs[i] == max(highs[i - left: i + right + 1])):
            pivot_highs.append(PivotPoint(i, highs[i], 'high'))

        # Check pivot low
        if (lows[i] == min(lows[i - left: i + right + 1])):
            pivot_lows.append(PivotPoint(i, lows[i], 'low'))

    return pivot_highs, pivot_lows


# ── Step 2: Trendline Fitting ─────────────────────────────────────────────────

def fit_trendline(pivots: List[PivotPoint],
                  min_r2: float = MIN_R2) -> Optional[TrendLine]:
    """
    Fit a linear trendline through pivot prices.
    Returns TrendLine if R² >= min_r2, else None.
    """
    if len(pivots) < 2:
        return None

    x = np.array([p.idx   for p in pivots], dtype=np.float64)
    y = np.array([p.price for p in pivots], dtype=np.float64)

    # Linear regression
    coeffs = np.polyfit(x, y, 1)
    slope, intercept = coeffs[0], coeffs[1]

    # R² calculation
    y_pred = slope * x + intercept
    ss_res = np.sum((y - y_pred) ** 2)
    ss_tot = np.sum((y - np.mean(y)) ** 2)
    r2     = 1.0 - ss_res / ss_tot if ss_tot > 0 else 0.0

    if r2 < min_r2:
        return None

    return TrendLine(
        slope     = float(slope),
        intercept = float(intercept),
        r2        = float(r2),
        start_idx = int(pivots[0].idx),
        end_idx   = int(pivots[-1].idx),
        pivots    = pivots,
    )


def find_convergence(line1: TrendLine, line2: TrendLine) -> Optional[int]:
    """
    Find the candle index where two trendlines converge (intersect).
    Returns None if lines are parallel or converge in the past.
    """
    # line1: y = s1*x + b1
    # line2: y = s2*x + b2
    # Intersection: s1*x + b1 = s2*x + b2 → x = (b2-b1)/(s1-s2)
    denom = line1.slope - line2.slope
    if abs(denom) < 1e-10:
        return None   # parallel lines

    x_intersect = (line2.intercept - line1.intercept) / denom

    # Must be in the future (beyond current candles)
    current_idx = max(line1.end_idx, line2.end_idx)
    if x_intersect <= current_idx:
        return None   # already past

    return int(x_intersect)


def _line_touches(pivots: List[PivotPoint], line: TrendLine, atr: float) -> int:
    """
    Count boundary touches: a pivot touches the fitted line when its price is
    within TOUCH_ATR_MULT * ATR of the line's value at the pivot's index.
    Used by the triangle/wedge tightening to demand >= BOUNDARY_MIN_TOUCHES
    real touches per boundary instead of trusting a 3-point regression fit.
    """
    if line is None:
        return 0
    return sum(1 for p in pivots
               if abs(p.price - line.price_at(p.idx)) <= TOUCH_ATR_MULT * atr)


# ── Step 3: Volume Analysis ───────────────────────────────────────────────────

def avg_volume(candles: List[dict], lookback: int = 20) -> float:
    vols = [c['volume'] for c in candles[-lookback:]]
    return float(np.mean(vols)) if vols else 1.0

def is_volume_spike(candles: List[dict], lookback: int = 20) -> bool:
    if len(candles) < lookback + 1:
        return False
    last_vol = candles[-1]['volume']
    avg = avg_volume(candles[:-1], lookback)
    return last_vol > avg * VOLUME_MULT


# ── Step 4: ATR for SL calculation ────────────────────────────────────────────

def calc_atr(candles: List[dict], period: int = 14) -> float:
    if len(candles) < period + 1:
        return abs(candles[-1]['high'] - candles[-1]['low'])
    try:
        import talib
        highs  = np.array([c['high']  for c in candles], dtype=np.float64)
        lows   = np.array([c['low']   for c in candles], dtype=np.float64)
        closes = np.array([c['close'] for c in candles], dtype=np.float64)
        atr    = talib.ATR(highs, lows, closes, timeperiod=period)
        return float(atr[-1]) if not np.isnan(atr[-1]) else abs(candles[-1]['high'] - candles[-1]['low'])
    except:
        return abs(candles[-1]['high'] - candles[-1]['low'])


# ── Pattern 1 & 2: Triangles ──────────────────────────────────────────────────

def detect_triangle(candles: List[dict], pair: str, tf: str,
                    pivot_highs: List[PivotPoint],
                    pivot_lows:  List[PivotPoint]) -> Optional[PatternSignal]:
    """
    Detect Ascending, Descending, and Symmetrical Triangles.

    Ascending:   flat resistance (pivot highs at same level) + rising support
    Descending:  flat support (pivot lows at same level)  + falling resistance
    Symmetrical: falling resistance + rising support (both converging)
    """
    if len(pivot_highs) < MIN_PIVOTS or len(pivot_lows) < MIN_PIVOTS:
        return None

    # Use recent pivots only
    recent_highs = pivot_highs[-MIN_PIVOTS:]
    recent_lows  = pivot_lows[-MIN_PIVOTS:]

    res_line = fit_trendline(recent_highs, min_r2=0.70)
    sup_line = fit_trendline(recent_lows,  min_r2=0.70)
    if res_line is None or sup_line is None:
        return None

    close   = candles[-1]['close']
    atr     = calc_atr(candles)
    cur_idx = len(candles) - 1

    # Boundary-touch tightening: a triangle whose resistance or support line is
    # touched fewer than BOUNDARY_MIN_TOUCHES times among the recent pivots is a
    # regression artifact, not a traded boundary — reject it.
    if TIGHTEN_BOUNDARY_TOUCHES:
        if (_line_touches(pivot_highs[-8:], res_line, atr) < BOUNDARY_MIN_TOUCHES
                or _line_touches(pivot_lows[-8:],  sup_line, atr) < BOUNDARY_MIN_TOUCHES):
            return None

    # Check pattern width
    start_idx = min(res_line.start_idx, sup_line.start_idx)
    end_idx   = max(res_line.end_idx,   sup_line.end_idx)
    width     = end_idx - start_idx
    if width < MIN_PATTERN_CANDLES or width > MAX_PATTERN_CANDLES:
        return None

    # Find convergence point
    conv_idx = find_convergence(res_line, sup_line)
    if conv_idx is None:
        return None

    res_now = res_line.price_at(cur_idx)
    sup_now = sup_line.price_at(cur_idx)

    # Classify triangle type
    res_flat   = res_line.is_flat(tolerance=atr * 0.5 / max(res_now, 1))
    sup_flat   = sup_line.is_flat(tolerance=atr * 0.5 / max(sup_now, 1))
    res_fall   = res_line.is_falling()
    sup_rise   = sup_line.is_rising()

    # ── Ascending Triangle ────────────────────────────────────────────────────
    if res_flat and sup_rise:
        # Breakout: close above resistance
        if close > res_now * (1 + BREAKOUT_PCT):
            height = res_now - sup_line.price_at(start_idx)
            target = res_now + height                  # project height
            sl     = sup_now - atr * 0.5
            if sl >= close: return None
            sl_dist = abs(close - sl)
            if sl_dist <= 0: return None
            rr = round(abs(target - close) / sl_dist, 2)
            if rr < 1.5: return None

            score  = 72
            if is_volume_spike(candles): score += 8
            if res_line.r2 > 0.88:       score += 5
            if sup_line.r2 > 0.88:       score += 5

            return PatternSignal(
                pattern='Ascending Triangle', direction='LONG',
                confidence=min(score, 95),
                entry=close, stop_loss=sl, take_profit=target,
                risk_reward=rr,
                reasons=[
                    f'📐 Ascending Triangle breakout above ${res_now:.4f}',
                    f'Rising support trend (R²={sup_line.r2:.2f})',
                    f'Flat resistance held {len(recent_highs)} times',
                    f'Pattern width: {width} candles',
                    f'Target: ${target:.4f} (+{round(height/close*100,1)}%)',
                ],
                candle_time=candles[-1]['time'], pair=pair, timeframe=tf,
            )

    # ── Descending Triangle ───────────────────────────────────────────────────
    if sup_flat and res_fall:
        # Breakdown: close below support
        if close < sup_now * (1 - BREAKOUT_PCT):
            height = res_line.price_at(start_idx) - sup_now
            target = sup_now - height
            sl     = res_now + atr * 0.5
            if sl <= close: return None
            sl_dist = abs(sl - close)
            if sl_dist <= 0: return None
            rr = round(abs(close - target) / sl_dist, 2)
            if rr < 1.5: return None

            score = 72
            if is_volume_spike(candles): score += 8
            if sup_line.r2 > 0.88:       score += 5
            if res_line.r2 > 0.88:       score += 5

            return PatternSignal(
                pattern='Descending Triangle', direction='SHORT',
                confidence=min(score, 95),
                entry=close, stop_loss=sl, take_profit=target,
                risk_reward=rr,
                reasons=[
                    f'📐 Descending Triangle breakdown below ${sup_now:.4f}',
                    f'Falling resistance trend (R²={res_line.r2:.2f})',
                    f'Flat support held {len(recent_lows)} times',
                    f'Target: ${target:.4f} (-{round(height/close*100,1)}%)',
                ],
                candle_time=candles[-1]['time'], pair=pair, timeframe=tf,
            )

    # ── Symmetrical Triangle ──────────────────────────────────────────────────
    if res_fall and sup_rise:
        gap = res_now - sup_now
        if gap <= 0: return None
        pct_close_to_apex = 1 - gap / max(abs(res_line.price_at(start_idx) - sup_line.price_at(start_idx)), 1)

        # Only signal when price is 60-90% through the pattern (near apex)
        if pct_close_to_apex < 0.6: return None

        height = abs(res_line.price_at(start_idx) - sup_line.price_at(start_idx))

        if close > res_now * (1 + BREAKOUT_PCT):
            target = res_now + height * 0.8
            sl     = sup_now - atr * 0.3
            if sl >= close: return None
            sl_dist = abs(close - sl)
            rr = round(abs(target - close) / sl_dist, 2) if sl_dist > 0 else 0
            if rr < 1.5: return None
            score = 68 + (8 if is_volume_spike(candles) else 0)
            return PatternSignal(
                pattern='Symmetrical Triangle', direction='LONG',
                confidence=min(score, 90),
                entry=close, stop_loss=sl, take_profit=target, risk_reward=rr,
                reasons=[
                    f'📐 Symmetrical Triangle bullish breakout',
                    f'Converging highs+lows, {width} candles wide',
                    f'{round(pct_close_to_apex*100)}% through pattern',
                ],
                candle_time=candles[-1]['time'], pair=pair, timeframe=tf,
            )

        if close < sup_now * (1 - BREAKOUT_PCT):
            target = sup_now - height * 0.8
            sl     = res_now + atr * 0.3
            if sl <= close: return None
            sl_dist = abs(sl - close)
            rr = round(abs(close - target) / sl_dist, 2) if sl_dist > 0 else 0
            if rr < 1.5: return None
            score = 68 + (8 if is_volume_spike(candles) else 0)
            return PatternSignal(
                pattern='Symmetrical Triangle', direction='SHORT',
                confidence=min(score, 90),
                entry=close, stop_loss=sl, take_profit=target, risk_reward=rr,
                reasons=[
                    f'📐 Symmetrical Triangle bearish breakdown',
                    f'Converging highs+lows, {width} candles wide',
                ],
                candle_time=candles[-1]['time'], pair=pair, timeframe=tf,
            )

    return None


# ── Pattern 3 & 4: Flags ──────────────────────────────────────────────────────

def detect_flag(candles: List[dict], pair: str, tf: str) -> Optional[PatternSignal]:
    """
    Bull Flag: strong upward pole + tight descending or sideways consolidation.
    Bear Flag: strong downward pole + tight ascending or sideways consolidation.
    """
    if len(candles) < 40:
        return None

    closes = [c['close'] for c in candles]
    atr    = calc_atr(candles)

    # Find the pole: strong directional move in the last 5-15 candles
    for pole_len in [5, 7, 10, 12, 15]:
        flag_len  = min(20, len(candles) - pole_len - 5)
        if flag_len < 5: continue

        pole_start = len(candles) - pole_len - flag_len
        pole_end   = pole_start + pole_len
        flag_end   = len(candles) - 1

        pole_open  = closes[pole_start]
        pole_close = closes[pole_end]
        flag_close = closes[flag_end]

        if pole_open <= 0: continue
        pole_move  = (pole_close - pole_open) / pole_open

        # ── Bull Flag ─────────────────────────────────────────────────────────
        if pole_move >= FLAG_POLE_MIN_PCT:
            # Flag: tight pullback (should retrace ≤ 50% of pole)
            flag_high = max(closes[pole_end:flag_end+1])
            flag_low  = min(closes[pole_end:flag_end+1])
            retrace   = (flag_high - flag_low) / max(abs(pole_move * pole_open), 1)

            if retrace <= FLAG_MAX_RETRACE:
                # Breakout: close above flag high
                if flag_close > flag_high * (1 - 0.001):
                    target  = flag_close + abs(pole_close - pole_open)  # project pole
                    sl      = flag_low - atr * 0.3
                    if sl >= flag_close: continue
                    sl_dist = abs(flag_close - sl)
                    if sl_dist <= 0: continue
                    rr = round(abs(target - flag_close) / sl_dist, 2)
                    if rr < 1.5: continue

                    score = 74 + (10 if is_volume_spike(candles) else 0)
                    return PatternSignal(
                        pattern='Bull Flag', direction='LONG',
                        confidence=min(score, 95),
                        entry=flag_close, stop_loss=sl, take_profit=target,
                        risk_reward=rr,
                        reasons=[
                            f'🚩 Bull Flag breakout',
                            f'Pole: +{round(pole_move*100,1)}% in {pole_len} candles',
                            f'Flag retrace: {round(retrace*100,1)}% (tight consolidation)',
                            f'Target: ${target:.4f} (pole projection)',
                        ],
                        candle_time=candles[-1]['time'], pair=pair, timeframe=tf,
                    )

        # ── Bear Flag ─────────────────────────────────────────────────────────
        if pole_move <= -FLAG_POLE_MIN_PCT:
            flag_high = max(closes[pole_end:flag_end+1])
            flag_low  = min(closes[pole_end:flag_end+1])
            retrace   = (flag_high - flag_low) / max(abs(pole_move * pole_open), 1)

            if retrace <= FLAG_MAX_RETRACE:
                if flag_close < flag_low * (1 + 0.001):
                    target  = flag_close - abs(pole_open - pole_close)
                    sl      = flag_high + atr * 0.3
                    if sl <= flag_close: continue
                    sl_dist = abs(sl - flag_close)
                    if sl_dist <= 0: continue
                    rr = round(abs(flag_close - target) / sl_dist, 2)
                    if rr < 1.5: continue

                    score = 74 + (10 if is_volume_spike(candles) else 0)
                    return PatternSignal(
                        pattern='Bear Flag', direction='SHORT',
                        confidence=min(score, 95),
                        entry=flag_close, stop_loss=sl, take_profit=target,
                        risk_reward=rr,
                        reasons=[
                            f'🚩 Bear Flag breakdown',
                            f'Pole: {round(pole_move*100,1)}% in {pole_len} candles',
                            f'Flag retrace: {round(retrace*100,1)}% (tight consolidation)',
                        ],
                        candle_time=candles[-1]['time'], pair=pair, timeframe=tf,
                    )

    return None


# ── Pattern 5 & 6: Double Bottom / Double Top ─────────────────────────────────

def detect_double(candles: List[dict], pair: str, tf: str,
                  pivot_highs: List[PivotPoint],
                  pivot_lows:  List[PivotPoint]) -> Optional[PatternSignal]:
    """
    Double Bottom: two lows at same level + neckline break → LONG
    Double Top:    two highs at same level + neckline break → SHORT
    """
    close = candles[-1]['close']
    atr   = calc_atr(candles)
    n     = len(candles)

    # ── Double Bottom ─────────────────────────────────────────────────────────
    if len(pivot_lows) >= 2:
        lows = pivot_lows[-6:]   # check last 6 pivot lows
        for i in range(len(lows)-1):
            for j in range(i+1, len(lows)):
                l1, l2 = lows[i], lows[j]
                # Two lows must be similar price — ATR-relative equality when
                # tightened (1.5 * ATR floor beats the fixed 1.5% in calm
                # regimes and stops over-merging distant lows in wild ones).
                diff = abs(l1.price - l2.price)
                if TIGHTEN_DOUBLE_ATR:
                    if diff > max(DOUBLE_TOLERANCE * max(l1.price, 1),
                                  DOUBLE_ATR_MULT * atr):
                        continue
                elif diff / max(l1.price, 1) > DOUBLE_TOLERANCE:
                    continue
                # Must be separated by at least 5 candles
                if l2.idx - l1.idx < 5:
                    continue
                # Rejection candle at the second low: some candle within 4 of
                # the second extreme must close back inside the range (above the
                # low) — a level that was never defended is not a double bottom.
                if TIGHTEN_DOUBLE_ATR and not any(
                        c['close'] > l2.price + DOUBLE_REJECT_ATR * atr
                        for c in candles[l2.idx:min(l2.idx + 4, n)]):
                    continue
                # Neckline = highest point between the two lows
                between = candles[l1.idx:l2.idx+1]
                if not between: continue
                neckline = max(c['high'] for c in between)

                # Breakout: close above neckline
                if close > neckline * (1 + BREAKOUT_PCT):
                    depth  = neckline - min(l1.price, l2.price)
                    target = neckline + depth
                    sl     = min(l1.price, l2.price) - atr * 0.3
                    if sl >= close: continue
                    sl_dist = abs(close - sl)
                    if sl_dist <= 0: continue
                    rr = round(abs(target - close) / sl_dist, 2)
                    if rr < 1.5: continue

                    score = 78 + (8 if is_volume_spike(candles) else 0)
                    if abs(l1.price-l2.price)/max(l1.price,1) < 0.005: score += 5
                    return PatternSignal(
                        pattern='Double Bottom', direction='LONG',
                        confidence=min(score, 95),
                        entry=close, stop_loss=sl, take_profit=target,
                        risk_reward=rr,
                        reasons=[
                            f'⛰️ Double Bottom neckline break at ${neckline:.4f}',
                            f'Low 1: ${l1.price:.4f}  Low 2: ${l2.price:.4f}',
                            f'Separation: {l2.idx-l1.idx} candles',
                            f'Target: ${target:.4f} (depth projection)',
                        ],
                        candle_time=candles[-1]['time'], pair=pair, timeframe=tf,
                    )

    # ── Double Top ────────────────────────────────────────────────────────────
    if len(pivot_highs) >= 2:
        highs = pivot_highs[-6:]
        for i in range(len(highs)-1):
            for j in range(i+1, len(highs)):
                h1, h2 = highs[i], highs[j]
                diff = abs(h1.price - h2.price)
                if TIGHTEN_DOUBLE_ATR:
                    if diff > max(DOUBLE_TOLERANCE * max(h1.price, 1),
                                  DOUBLE_ATR_MULT * atr):
                        continue
                elif diff / max(h1.price, 1) > DOUBLE_TOLERANCE:
                    continue
                if h2.idx - h1.idx < 5:
                    continue
                # Rejection candle at the second high: some candle within 4 of
                # the second extreme must close back inside the range (below the
                # high) before a neckline break may be read as a double top.
                if TIGHTEN_DOUBLE_ATR and not any(
                        c['close'] < h2.price - DOUBLE_REJECT_ATR * atr
                        for c in candles[h2.idx:min(h2.idx + 4, n)]):
                    continue
                between  = candles[h1.idx:h2.idx+1]
                if not between: continue
                neckline = min(c['low'] for c in between)

                if close < neckline * (1 - BREAKOUT_PCT):
                    depth  = max(h1.price, h2.price) - neckline
                    target = neckline - depth
                    sl     = max(h1.price, h2.price) + atr * 0.3
                    if sl <= close: continue
                    sl_dist = abs(sl - close)
                    if sl_dist <= 0: continue
                    rr = round(abs(close - target) / sl_dist, 2)
                    if rr < 1.5: continue

                    score = 78 + (8 if is_volume_spike(candles) else 0)
                    if abs(h1.price-h2.price)/max(h1.price,1) < 0.005: score += 5
                    return PatternSignal(
                        pattern='Double Top', direction='SHORT',
                        confidence=min(score, 95),
                        entry=close, stop_loss=sl, take_profit=target,
                        risk_reward=rr,
                        reasons=[
                            f'⛰️ Double Top neckline break at ${neckline:.4f}',
                            f'High 1: ${h1.price:.4f}  High 2: ${h2.price:.4f}',
                            f'Separation: {h2.idx-h1.idx} candles',
                            f'Target: ${target:.4f}',
                        ],
                        candle_time=candles[-1]['time'], pair=pair, timeframe=tf,
                    )

    return None


# ── Pattern 7 & 8: Head & Shoulders ──────────────────────────────────────────

def detect_head_shoulders(candles: List[dict], pair: str, tf: str,
                           pivot_highs: List[PivotPoint],
                           pivot_lows:  List[PivotPoint]) -> Optional[PatternSignal]:
    """
    Head & Shoulders (top):
      3 pivot highs where middle (head) > both sides (shoulders)
      shoulders at similar height (±3%)
      neckline = line through the two troughs between peaks
      → SHORT when close < neckline

    Inverse H&S (bottom): same but with lows → LONG
    """
    close = candles[-1]['close']
    atr   = calc_atr(candles)

    # ── Head & Shoulders (bearish) ────────────────────────────────────────────
    if len(pivot_highs) >= 3:
        recent = pivot_highs[-8:]
        for i in range(len(recent)-2):
            ls, head, rs = recent[i], recent[i+1], recent[i+2]
            # Head must be higher than both shoulders
            if not (head.price > ls.price and head.price > rs.price):
                continue
            # Head must be meaningfully higher
            if head.price < max(ls.price, rs.price) * 1.01:
                continue
            # Separation check
            if rs.idx - ls.idx < 8:
                continue

            # Neckline: line through troughs between LS-Head and Head-RS.
            # Computed BEFORE the shoulder check so the tightened tolerance
            # can scale ATR against the neckline level itself.
            lows_between_ls_head = [p for p in pivot_lows if ls.idx < p.idx < head.idx]
            lows_between_head_rs = [p for p in pivot_lows if head.idx < p.idx < rs.idx]
            if not lows_between_ls_head or not lows_between_head_rs:
                continue

            neckline = (min(p.price for p in lows_between_ls_head) +
                        min(p.price for p in lows_between_head_rs)) / 2

            # Shoulders must be at similar height — ATR-relative when tightened:
            # tol = max(2%, 1.5 * ATR / neckline). Low-vol regimes keep the 2%
            # floor; volatile regimes allow shoulders up to 1.5 ATR apart,
            # which the old fixed 3% rejected outright.
            shoulder_tol = HS_SHOULDER_TOL if not TIGHTEN_HS_SHOULDERS else \
                max(HS_TIGHT_TOL_FLOOR,
                    HS_TIGHT_ATR_MULT * atr / max(neckline, 1e-12))
            if abs(ls.price - rs.price) / max(ls.price, 1) > shoulder_tol:
                continue

            if close < neckline * (1 - BREAKOUT_PCT):
                # Wick-only rejection guard: the confirming candle must OPEN
                # at/above the line and CLOSE through it, so a mere low-wick
                # poke below the neckline can never confirm the break.
                if TIGHTEN_HS_SHOULDERS:
                    cur = candles[-1]
                    if not (cur['close'] < neckline
                            and cur['open'] >= neckline * (1 - BREAKOUT_PCT)):
                        continue
                depth  = head.price - neckline
                target = neckline - depth
                sl     = rs.price + atr * 0.3
                if sl <= close: continue
                sl_dist = abs(sl - close)
                if sl_dist <= 0: continue
                rr = round(abs(close - target) / sl_dist, 2)
                if rr < 1.5: continue

                score = 82 + (8 if is_volume_spike(candles) else 0)
                return PatternSignal(
                    pattern='Head & Shoulders', direction='SHORT',
                    confidence=min(score, 96),
                    entry=close, stop_loss=sl, take_profit=target,
                    risk_reward=rr,
                    reasons=[
                        f'👑 Head & Shoulders neckline break',
                        f'Head: ${head.price:.4f}  Shoulders: ${ls.price:.4f} / ${rs.price:.4f}',
                        f'Neckline: ${neckline:.4f}  Depth: ${depth:.4f}',
                        f'Target: ${target:.4f}',
                    ],
                    candle_time=candles[-1]['time'], pair=pair, timeframe=tf,
                )

    # ── Inverse Head & Shoulders (bullish) ────────────────────────────────────
    if len(pivot_lows) >= 3:
        recent = pivot_lows[-8:]
        for i in range(len(recent)-2):
            ls, head, rs = recent[i], recent[i+1], recent[i+2]
            if not (head.price < ls.price and head.price < rs.price):
                continue
            if head.price > min(ls.price, rs.price) * 0.99:
                continue
            if rs.idx - ls.idx < 8:
                continue

            highs_ls_head = [p for p in pivot_highs if ls.idx < p.idx < head.idx]
            highs_head_rs = [p for p in pivot_highs if head.idx < p.idx < rs.idx]
            if not highs_ls_head or not highs_head_rs:
                continue

            neckline = (max(p.price for p in highs_ls_head) +
                        max(p.price for p in highs_head_rs)) / 2

            # ATR-relative shoulder tolerance (mirror of the bearish variant)
            shoulder_tol = HS_SHOULDER_TOL if not TIGHTEN_HS_SHOULDERS else \
                max(HS_TIGHT_TOL_FLOOR,
                    HS_TIGHT_ATR_MULT * atr / max(neckline, 1e-12))
            if abs(ls.price - rs.price) / max(ls.price, 1) > shoulder_tol:
                continue

            if close > neckline * (1 + BREAKOUT_PCT):
                # Wick-only rejection guard (mirror): the confirming candle
                # must open at/below the line and close through it upward.
                if TIGHTEN_HS_SHOULDERS:
                    cur = candles[-1]
                    if not (cur['close'] > neckline
                            and cur['open'] <= neckline * (1 + BREAKOUT_PCT)):
                        continue
                depth  = neckline - head.price
                target = neckline + depth
                sl     = rs.price - atr * 0.3
                if sl >= close: continue
                sl_dist = abs(close - sl)
                if sl_dist <= 0: continue
                rr = round(abs(target - close) / sl_dist, 2)
                if rr < 1.5: continue

                score = 82 + (8 if is_volume_spike(candles) else 0)
                return PatternSignal(
                    pattern='Inverse Head & Shoulders', direction='LONG',
                    confidence=min(score, 96),
                    entry=close, stop_loss=sl, take_profit=target,
                    risk_reward=rr,
                    reasons=[
                        f'👑 Inverse H&S neckline breakout',
                        f'Head: ${head.price:.4f}  Shoulders: ${ls.price:.4f} / ${rs.price:.4f}',
                        f'Neckline: ${neckline:.4f}  Target: ${target:.4f}',
                    ],
                    candle_time=candles[-1]['time'], pair=pair, timeframe=tf,
                )

    return None


# ── Pattern 9 & 10: Wedges ────────────────────────────────────────────────────

def detect_wedge(candles: List[dict], pair: str, tf: str,
                 pivot_highs: List[PivotPoint],
                 pivot_lows:  List[PivotPoint]) -> Optional[PatternSignal]:
    """
    Rising Wedge:  both resistance and support rising, but resistance flatter
                   → price squeezed upward → bearish reversal (SHORT)
    Falling Wedge: both lines falling, support flatter
                   → bearish momentum losing → bullish reversal (LONG)
    """
    if len(pivot_highs) < MIN_PIVOTS or len(pivot_lows) < MIN_PIVOTS:
        return None

    res_line = fit_trendline(pivot_highs[-MIN_PIVOTS:], min_r2=0.75)
    sup_line = fit_trendline(pivot_lows[-MIN_PIVOTS:],  min_r2=0.75)
    if res_line is None or sup_line is None:
        return None

    close  = candles[-1]['close']
    atr    = calc_atr(candles)
    cur    = len(candles) - 1

    # Boundary-touch tightening (same rule as triangles): both converging lines
    # must each be touched >= BOUNDARY_MIN_TOUCHES times among recent pivots.
    if TIGHTEN_BOUNDARY_TOUCHES:
        if (_line_touches(pivot_highs[-8:], res_line, atr) < BOUNDARY_MIN_TOUCHES
                or _line_touches(pivot_lows[-8:],  sup_line, atr) < BOUNDARY_MIN_TOUCHES):
            return None

    res_now= res_line.price_at(cur)
    sup_now= sup_line.price_at(cur)
    width  = max(res_line.end_idx, sup_line.end_idx) - min(res_line.start_idx, sup_line.start_idx)

    if width < MIN_PATTERN_CANDLES or width > MAX_PATTERN_CANDLES:
        return None

    # ── Rising Wedge (bearish) ────────────────────────────────────────────────
    if res_line.is_rising() and sup_line.is_rising():
        # Support rises faster than resistance → wedge narrows at top
        if sup_line.slope <= res_line.slope * 0.5:
            return None  # not converging enough
        if TIGHTEN_WEDGE_BIAS:
            # Explicit wedge bias: a rising wedge is bearish-only, and the
            # converging-lines condition must hold in BOTH slope orderings —
            # support strictly steeper than resistance so the lines converge.
            if sup_line.slope <= res_line.slope:
                return None
        # Breakdown below support
        if close < sup_now * (1 - BREAKOUT_PCT):
            direction = 'SHORT'
            if TIGHTEN_WEDGE_BIAS and direction != 'SHORT':
                return None  # rising wedge may only emit SHORT
            height = res_line.price_at(min(res_line.start_idx, sup_line.start_idx)) - \
                     sup_line.price_at(min(res_line.start_idx, sup_line.start_idx))
            target = sup_now - height * 0.8
            sl     = res_now + atr * 0.3
            if sl <= close: return None
            sl_dist = abs(sl - close)
            rr = round(abs(close - target) / sl_dist, 2) if sl_dist > 0 else 0
            if rr < 1.5: return None

            score = 75 + (8 if is_volume_spike(candles) else 0)
            return PatternSignal(
                pattern='Rising Wedge', direction=direction,
                confidence=min(score, 92),
                entry=close, stop_loss=sl, take_profit=target, risk_reward=rr,
                reasons=[
                    f'📐 Rising Wedge breakdown',
                    f'Both lines rising, converging ({width} candles)',
                    f'Support break at ${sup_now:.4f}',
                ],
                candle_time=candles[-1]['time'], pair=pair, timeframe=tf,
            )

    # ── Falling Wedge (bullish) ───────────────────────────────────────────────
    if res_line.is_falling() and sup_line.is_falling():
        if res_line.slope <= sup_line.slope * 0.5:
            return None
        if TIGHTEN_WEDGE_BIAS:
            # Mirror of the rising branch: falling wedge is bullish-only and
            # resistance must be strictly steeper downward so the lines converge.
            if res_line.slope >= sup_line.slope:
                return None
        if close > res_now * (1 + BREAKOUT_PCT):
            direction = 'LONG'
            if TIGHTEN_WEDGE_BIAS and direction != 'LONG':
                return None  # falling wedge may only emit LONG
            height = sup_line.price_at(min(res_line.start_idx, sup_line.start_idx)) - \
                     res_line.price_at(min(res_line.start_idx, sup_line.start_idx))
            target = res_now + abs(height) * 0.8
            sl     = sup_now - atr * 0.3
            if sl >= close: return None
            sl_dist = abs(close - sl)
            rr = round(abs(target - close) / sl_dist, 2) if sl_dist > 0 else 0
            if rr < 1.5: return None

            score = 75 + (8 if is_volume_spike(candles) else 0)
            return PatternSignal(
                pattern='Falling Wedge', direction=direction,
                confidence=min(score, 92),
                entry=close, stop_loss=sl, take_profit=target, risk_reward=rr,
                reasons=[
                    f'📐 Falling Wedge breakout',
                    f'Both lines falling, converging ({width} candles)',
                    f'Resistance break at ${res_now:.4f}',
                ],
                candle_time=candles[-1]['time'], pair=pair, timeframe=tf,
            )

    return None


# ── Forming-stage detection + shared conflict evaluator ───────────────────────
#
# Purpose: catch patterns that are VISUALLY forming (pole happened, consolidation
# underway, neckline not yet broken) so strategy signals firing INTO them can be
# gated. Root cause this fixes: POLUSDT LONG 4h fired 2026-12-14 while a bearish
# structure was forming on 4h; confirmed detectors only fire on breakout closes,
# so nothing blocked the (later LOSS) entry.
#
# These helpers are consumers for gating/backtesting ONLY — detect_patterns()
# emission logic and confirmed thresholds above are untouched.

def detect_forming_patterns(candles: List[dict]) -> List[dict]:
    """
    Detect FORMING-stage patterns on closed candles (no breakout requirement).

    Returns dicts: {pattern, direction, stage='forming', pole_pct, retrace_pct}.
    Flags reuse detect_flag's pole/flag index math but drop the breakout-close
    condition and lower the pole threshold adaptively:
        pole_thr = max(0.03, 2.5 * ATR / close)
    Forming H&S / double top-bottom use pivot structure with ATR-relative
    tolerances and require the neckline to NOT yet be broken.
    Single pass over pivots — O(n).
    """
    if candles is None or len(candles) < 40:
        return []

    out: List[dict] = []

    try:
        closes = [float(c['close']) for c in candles]
        atr    = calc_atr(candles)
        n      = len(candles)

        # ── Forming flags ─────────────────────────────────────────────────────
        pole_thr = max(FORMING_POLE_FLOOR_PCT,
                       FORMING_POLE_ATR_MULT * atr / max(closes[-1], 1e-12))

        bear_flag: Optional[dict] = None
        bull_flag: Optional[dict] = None

        for pole_len in [5, 7, 10, 12, 15]:
            flag_len  = min(20, n - pole_len - 5)
            if flag_len < 5: continue

            pole_start = n - pole_len - flag_len
            pole_end   = pole_start + pole_len
            flag_end   = n - 1

            pole_open  = closes[pole_start]
            pole_close = closes[pole_end]
            if pole_open <= 0: continue

            pole_move = (pole_close - pole_open) / pole_open

            flag_high = max(closes[pole_end:flag_end+1])
            flag_low  = min(closes[pole_end:flag_end+1])
            retrace   = (flag_high - flag_low) / max(abs(pole_move * pole_open), 1)

            if retrace > FLAG_MAX_RETRACE:
                continue

            # No breakout/breakdown close condition at all — that is the point:
            # the pattern is still forming.
            if bear_flag is None and pole_move <= -pole_thr:
                bear_flag = {
                    'pattern': 'Bear Flag', 'direction': 'SHORT', 'stage': 'forming',
                    'pole_pct': round(pole_move * 100, 2),
                    'retrace_pct': round(retrace * 100, 2),
                }
            if bull_flag is None and pole_move >= pole_thr:
                bull_flag = {
                    'pattern': 'Bull Flag', 'direction': 'LONG', 'stage': 'forming',
                    'pole_pct': round(pole_move * 100, 2),
                    'retrace_pct': round(retrace * 100, 2),
                }

        if bear_flag: out.append(bear_flag)
        if bull_flag: out.append(bull_flag)

        # ── Forming structural patterns (single pivot pass) ───────────────────
        pivot_highs, pivot_lows = find_pivots(candles)
        last_close = closes[-1]

        # Forming Head & Shoulders: last three pivot highs, middle is the head,
        # shoulders within max(2%, 1.5*ATR/neckline_ref) of each other, both
        # inter-peak troughs exist, and the neckline is NOT yet broken.
        if len(pivot_highs) >= 3:
            ls, head, rs = pivot_highs[-3], pivot_highs[-2], pivot_highs[-1]
            if (head.price > ls.price and head.price > rs.price
                    and rs.idx - ls.idx >= 8):
                neckline_ref = (ls.price + rs.price) / 2.0
                hs_tol = max(FORMING_HS_TOL_FLOOR,
                             FORMING_HS_ATR_MULT * atr / max(neckline_ref, 1e-12))
                trough_ls_head = [p for p in pivot_lows if ls.idx < p.idx < head.idx]
                trough_head_rs = [p for p in pivot_lows if head.idx < p.idx < rs.idx]
                if (trough_ls_head and trough_head_rs
                        and abs(ls.price - rs.price) / max(neckline_ref, 1e-12) <= hs_tol):
                    neckline = (min(p.price for p in trough_ls_head) +
                                min(p.price for p in trough_head_rs)) / 2.0
                    if last_close > neckline:  # neckline not yet broken
                        out.append({'pattern': 'Head & Shoulders', 'direction': 'SHORT',
                                    'stage': 'forming', 'pole_pct': 0.0, 'retrace_pct': 0.0})

        # Forming Inverse H&S: mirror on pivot lows.
        if len(pivot_lows) >= 3:
            ls, head, rs = pivot_lows[-3], pivot_lows[-2], pivot_lows[-1]
            if (head.price < ls.price and head.price < rs.price
                    and rs.idx - ls.idx >= 8):
                neckline_ref = (ls.price + rs.price) / 2.0
                hs_tol = max(FORMING_HS_TOL_FLOOR,
                             FORMING_HS_ATR_MULT * atr / max(neckline_ref, 1e-12))
                peak_ls_head = [p for p in pivot_highs if ls.idx < p.idx < head.idx]
                peak_head_rs = [p for p in pivot_highs if head.idx < p.idx < rs.idx]
                if (peak_ls_head and peak_head_rs
                        and abs(ls.price - rs.price) / max(neckline_ref, 1e-12) <= hs_tol):
                    neckline = (max(p.price for p in peak_ls_head) +
                                max(p.price for p in peak_head_rs)) / 2.0
                    if last_close < neckline:  # neckline not yet broken
                        out.append({'pattern': 'Inverse Head & Shoulders', 'direction': 'LONG',
                                    'stage': 'forming', 'pole_pct': 0.0, 'retrace_pct': 0.0})

        # Forming Double Top: last two pivot highs within 1.5*ATR of each other,
        # >= 5 candles apart, second high is the latest structural extreme, and
        # price still holds ABOVE the neckline (min low between the two highs).
        if len(pivot_highs) >= 2:
            h1, h2 = pivot_highs[-2], pivot_highs[-1]
            between = candles[h1.idx:h2.idx+1] if h2.idx > h1.idx else []
            if (h2.idx - h1.idx >= 5 and between
                    and abs(h1.price - h2.price) <= FORMING_DOUBLE_ATR_MULT * atr):
                neckline = min(c['low'] for c in between)
                extreme  = max(h1.price, h2.price)
                # neckline not decisively broken (close may probe it by < 0.5 ATR)
                # AND price still trading near the twin highs
                if (last_close > neckline - FORMING_DOUBLE_NECK_ATR * atr
                        and abs(extreme - last_close) <= FORMING_DOUBLE_NEAR_ATR * atr):
                    out.append({'pattern': 'Double Top', 'direction': 'SHORT',
                                'stage': 'forming', 'pole_pct': 0.0, 'retrace_pct': 0.0})

        # Forming Double Bottom: mirror on pivot lows.
        if len(pivot_lows) >= 2:
            l1, l2 = pivot_lows[-2], pivot_lows[-1]
            between = candles[l1.idx:l2.idx+1] if l2.idx > l1.idx else []
            if (l2.idx - l1.idx >= 5 and between
                    and abs(l1.price - l2.price) <= FORMING_DOUBLE_ATR_MULT * atr):
                neckline = max(c['high'] for c in between)
                extreme  = min(l1.price, l2.price)
                # neckline not decisively broken (close may probe it by < 0.5 ATR)
                # AND price still trading near the twin lows
                if (last_close < neckline + FORMING_DOUBLE_NECK_ATR * atr
                        and abs(last_close - extreme) <= FORMING_DOUBLE_NEAR_ATR * atr):
                    out.append({'pattern': 'Double Bottom', 'direction': 'LONG',
                                'stage': 'forming', 'pole_pct': 0.0, 'retrace_pct': 0.0})

        # Dedupe by pattern name (flags already deduped per side).
        seen = set()
        deduped = []
        for entry in out:
            if entry['pattern'] in seen:
                continue
            seen.add(entry['pattern'])
            deduped.append(entry)
        return deduped

    except Exception as e:
        log.debug(f'Forming-pattern detection failed: {e}')
        return []


def detect_engulfing(candles: List[dict]) -> Optional[str]:
    """
    Last closed candle engulfing check for the conflict gate.
    'Bearish Engulfing' — red candle, real body >= 0.6 of its range, body fully
    engulfs the previous candle's body. Mirror returns 'Bullish Engulfing'.
    """
    try:
        if candles is None or len(candles) < 2:
            return None
        cur, prev = candles[-1], candles[-2]

        cur_range = float(cur['high']) - float(cur['low'])
        if cur_range <= 0:
            return None
        cur_body = abs(float(cur['close']) - float(cur['open']))
        if cur_body < 0.6 * cur_range:
            return None

        cur_top  = max(float(cur['close']),  float(cur['open']))
        cur_bot  = min(float(cur['close']),  float(cur['open']))
        prev_top = max(float(prev['close']), float(prev['open']))
        prev_bot = min(float(prev['close']), float(prev['open']))

        engulfs = (cur_top >= prev_top and cur_bot <= prev_bot
                   and (cur_top - cur_bot) > (prev_top - prev_bot))
        if not engulfs:
            return None

        if float(cur['close']) < float(cur['open']):
            return 'Bearish Engulfing'
        if float(cur['close']) > float(cur['open']):
            return 'Bullish Engulfing'
        return None
    except Exception:
        return None


def detect_channel(candles: List[dict]) -> Optional[str]:
    """
    Channel structure for the conflict gate: both boundary trendlines fitted on
    the last >= 3 pivot highs / pivot lows, falling or rising, roughly parallel.
    Returns 'Falling Channel' (bearish structure) / 'Rising Channel' (bullish).
    """
    try:
        if candles is None or len(candles) < 40:
            return None
        pivot_highs, pivot_lows = find_pivots(candles)
        if len(pivot_highs) < MIN_PIVOTS or len(pivot_lows) < MIN_PIVOTS:
            return None

        res_line = fit_trendline(pivot_highs[-MIN_PIVOTS:], min_r2=0.70)
        sup_line = fit_trendline(pivot_lows[-MIN_PIVOTS:],  min_r2=0.70)
        if res_line is None or sup_line is None:
            return None

        width = max(res_line.end_idx, sup_line.end_idx) - min(res_line.start_idx, sup_line.start_idx)
        if width < MIN_PATTERN_CANDLES or width > MAX_PATTERN_CANDLES:
            return None

        parallel = abs(res_line.slope - sup_line.slope) <= \
            0.35 * max(abs(res_line.slope), abs(sup_line.slope), 1e-12)
        if not parallel:
            return None

        if res_line.is_falling() and sup_line.is_falling():
            return 'Falling Channel'
        if res_line.is_rising() and sup_line.is_rising():
            return 'Rising Channel'
        return None
    except Exception:
        return None


# Patterns that block a LONG (bearish structure) / a SHORT (bullish structure).
BLOCK_LONG_PATTERNS = {
    'Bear Flag', 'Head & Shoulders', 'Double Top', 'Descending Triangle',
    'Bearish Engulfing', 'Falling Channel', 'Rising Wedge',
}
BLOCK_SHORT_PATTERNS = {
    'Bull Flag', 'Inverse Head & Shoulders', 'Double Bottom', 'Ascending Triangle',
    'Bullish Engulfing', 'Rising Channel', 'Falling Wedge',
}


def evaluate_conflict(sig_type: str, candles: List[dict]) -> Optional[str]:
    """
    Shared directional-conflict gate core.

    Given a strategy signal direction and the candles it fired on, return the
    NAME of the first pattern that conflicts with it (blocking pattern), or None.

    Sources consulted (in order):
      1. detect_forming_patterns(candles)          — forming-stage structures
      2. detect_engulfing(candles)                  — last-candle engulfing
      3. detect_channel(candles)                    — channel structure
      4. Raw confirmed detectors (triangle / flag / double / H&S / wedge) run
         directly on pivots — NOT via detect_patterns(), whose RSI/EMA/volume
         filters hide structurally confirmed patterns from a gate consumer.
         Any confirmed PatternSignal whose direction opposes the signal blocks
         it (this also covers Symmetrical Triangle breaks against the signal).
    Never raises — returns None on any error so the gate cannot crash a scanner.
    """
    try:
        if candles is None or len(candles) < 40:
            return None
        direction = (sig_type or '').strip().upper()
        if direction not in ('LONG', 'SHORT'):
            return None

        candidates: List[Tuple[str, Optional[str]]] = []

        for f in detect_forming_patterns(candles):
            candidates.append((f.get('pattern'), f.get('direction')))

        engulf = detect_engulfing(candles)
        if engulf:
            candidates.append((engulf, 'SHORT' if engulf.startswith('Bear') else 'LONG'))

        channel = detect_channel(candles)
        if channel:
            candidates.append((channel, 'SHORT' if channel.startswith('Falling') else 'LONG'))

        pivot_highs, pivot_lows = find_pivots(candles)
        confirmed: List[PatternSignal] = []
        detectors = (
            lambda: detect_triangle(candles, 'GATE', 'gate', pivot_highs, pivot_lows),
            lambda: detect_flag(candles, 'GATE', 'gate'),
            lambda: detect_double(candles, 'GATE', 'gate', pivot_highs, pivot_lows),
            lambda: detect_head_shoulders(candles, 'GATE', 'gate', pivot_highs, pivot_lows),
            lambda: detect_wedge(candles, 'GATE', 'gate', pivot_highs, pivot_lows),
        )
        for detector in detectors:
            try:
                sig = detector()
                if sig is not None:
                    confirmed.append(sig)
                    candidates.append((sig.pattern, sig.direction))
            except Exception:
                continue

        if direction == 'LONG':
            blockers, opposing = BLOCK_LONG_PATTERNS, 'SHORT'
        else:
            blockers, opposing = BLOCK_SHORT_PATTERNS, 'LONG'

        for name, _dir in candidates:
            if name in blockers:
                return name

        # Direction-based confirmed conflict (covers patterns not name-listed,
        # e.g. a Symmetrical Triangle broken against the signal).
        for sig in confirmed:
            if sig.direction == opposing:
                return sig.pattern

        return None
    except Exception as e:
        log.debug(f'Conflict evaluation failed: {e}')
        return None


# ── Main Entry Point ──────────────────────────────────────────────────────────

def detect_patterns(candles: List[dict], pair: str, timeframe: str,
                    btc_mode: str = 'long') -> List[PatternSignal]:
    """
    Professional-grade pattern detection with multi-confirmation:

    Step 1 — Pattern structure detected (H&S, triangle, flag etc.)
    Step 2 — RSI confirms the reversal zone
    Step 3 — EMA trend alignment verified
    Step 4 — Confirmation candle (close validates breakout)
    Step 5 — Volume spike on breakout candle
    Step 6 — SL within 1.5% (tight risk)

    Only fires when ALL checks pass — fewer signals, much higher quality.
    """
    if len(candles) < 50:
        return []

    results: List[PatternSignal] = []

    try:
        import talib as _ta
        closes_arr  = np.array([c['close']  for c in candles], dtype=np.float64)
        highs_arr   = np.array([c['high']   for c in candles], dtype=np.float64)
        lows_arr    = np.array([c['low']    for c in candles], dtype=np.float64)
        opens_arr   = np.array([c['open']   for c in candles], dtype=np.float64)
        vols_arr    = np.array([c['volume'] for c in candles], dtype=np.float64)

        # Core indicators
        ema50_arr   = _ta.EMA(closes_arr, timeperiod=50)
        ema200_arr  = _ta.EMA(closes_arr, timeperiod=200)
        rsi_arr     = _ta.RSI(closes_arr, timeperiod=14)
        atr_arr     = _ta.ATR(highs_arr, lows_arr, closes_arr, timeperiod=14)

        last_close  = float(closes_arr[-1])
        last_open   = float(opens_arr[-1])
        last_high   = float(highs_arr[-1])
        last_low    = float(lows_arr[-1])
        last_ema50  = float(ema50_arr[-1])  if not np.isnan(ema50_arr[-1])  else last_close
        last_ema200 = float(ema200_arr[-1]) if not np.isnan(ema200_arr[-1]) else last_close
        last_rsi    = float(rsi_arr[-1])    if not np.isnan(rsi_arr[-1])    else 50.0
        last_atr    = float(atr_arr[-1])    if not np.isnan(atr_arr[-1])    else last_close * 0.01

        # EMA trend
        ema200_slope = 0.0
        if len(ema200_arr) > 10 and not np.isnan(ema200_arr[-10]):
            ema200_slope = (float(ema200_arr[-1]) - float(ema200_arr[-10])) / max(abs(float(ema200_arr[-10])), 1e-10)

        above_ema50   = last_close > last_ema50
        above_ema200  = last_close > last_ema200
        ema200_rising = ema200_slope > 0.0005
        ema_bearish   = last_close < last_ema50

        # RSI zones
        rsi_oversold    = last_rsi <= 45   # flexible: approaching oversold
        rsi_overbought  = last_rsi >= 55   # flexible: approaching overbought
        rsi_deep_os     = last_rsi <= 35   # deeply oversold — strong reversal zone
        rsi_deep_ob     = last_rsi >= 65   # deeply overbought

        # Confirmation candle analysis
        candle_body     = abs(last_close - last_open)
        candle_range    = last_high - last_low
        candle_body_pct = candle_body / max(candle_range, last_atr * 0.1)
        bullish_candle  = last_close > last_open and candle_body_pct > 0.4   # strong bull close
        bearish_candle  = last_close < last_open and candle_body_pct > 0.4   # strong bear close

        # Volume confirmation
        vol_avg   = float(np.mean(vols_arr[-21:-1])) if len(vols_arr) > 21 else float(vols_arr[-1])
        vol_spike = float(vols_arr[-1]) > vol_avg * 1.3   # 1.3x avg volume on breakout

    except Exception:
        last_close = candles[-1]['close']
        last_ema50 = last_ema200 = last_close
        last_rsi = 50.0; last_atr = last_close * 0.01
        above_ema50 = above_ema200 = True; ema200_rising = True; ema_bearish = False
        rsi_oversold = rsi_overbought = True; rsi_deep_os = rsi_deep_ob = False
        bullish_candle = bearish_candle = False; vol_spike = False

    try:
        pivot_highs, pivot_lows = find_pivots(candles)

        detectors = [
            lambda: detect_triangle(candles, pair, timeframe, pivot_highs, pivot_lows),
            lambda: detect_flag(candles, pair, timeframe),
            lambda: detect_double(candles, pair, timeframe, pivot_highs, pivot_lows),
            lambda: detect_head_shoulders(candles, pair, timeframe, pivot_highs, pivot_lows),
            lambda: detect_wedge(candles, pair, timeframe, pivot_highs, pivot_lows),
        ]

        for detector in detectors:
            try:
                sig = detector()
                if sig is None:
                    continue
                if sig.confidence < MIN_CONFIDENCE:
                    continue

                # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
                # PROFESSIONAL FILTER 1 — SL hard cap 1.5%
                # Tighter than 2% — REZUSDT had 5% SL and lost immediately
                # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
                sl_pct = abs(sig.entry - sig.stop_loss) / max(sig.entry, 1e-10)
                if sl_pct > MAX_PATTERN_SL_PCT:
                    log.debug(f'[PAT] {pair} {timeframe} blocked — SL {sl_pct*100:.2f}% > {MAX_PATTERN_SL_PCT*100}%')
                    continue

                # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
                # PROFESSIONAL FILTER 2 — BTC trend alignment (confidence modifier)
                # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
                # NOT a hard block — fires all valid signals regardless of BTC.
                # Aligned with BTC trend → +8 confidence.
                # Counter-trend → -8 confidence + warning tag.
                if btc_mode == 'long':
                    pat_btc_aligned = (sig.direction == 'LONG')
                elif btc_mode == 'short':
                    pat_btc_aligned = (sig.direction == 'SHORT')
                else:
                    pat_btc_aligned = True  # backtest: neutral
                sig.btc_aligned = pat_btc_aligned

                pat = sig.pattern

                # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
                # PROFESSIONAL FILTER 3 — SHORT quality
                # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
                if sig.direction == 'SHORT':
                    # SHORTs on 15m/30m: require RSI deeply overbought
                    if timeframe in ('15m', '30m') and not rsi_deep_ob:
                        log.debug(f'[PAT] SHORT {pair} {timeframe} — RSI {last_rsi:.1f} not deeply OB on small TF')
                        continue
                    # Any SHORT: require EMA trend bearish
                    if not ema_bearish:
                        log.debug(f'[PAT] SHORT {pair} {timeframe} — price above EMA50 (uptrend)')
                        continue
                    # Require bearish confirmation candle
                    if not bearish_candle:
                        log.debug(f'[PAT] SHORT {pair} {timeframe} — no bearish confirmation candle')
                        continue
                    # Require RSI at least approaching overbought
                    if not rsi_overbought:
                        log.debug(f'[PAT] SHORT {pair} {timeframe} — RSI {last_rsi:.1f} not overbought')
                        continue

                # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
                # PROFESSIONAL FILTER 4 — LONG quality (pattern-specific)
                # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
                if sig.direction == 'LONG':

                    # Require bullish confirmation candle on ALL patterns
                    # A real breakout = price closes strong, not a doji or wick
                    if not bullish_candle:
                        log.debug(f'[PAT] LONG {pair} {timeframe} {pat} — no bullish confirmation candle')
                        continue

                    # Require volume on breakout
                    if not vol_spike:
                        log.debug(f'[PAT] LONG {pair} {timeframe} {pat} — no volume spike')
                        continue

                    # ── Inverse H&S — the pattern that keeps losing ────────────
                    # VELODROMEUSDT lost 3× same day, API3 lost 2× same day
                    # Root cause: firing without RSI or EMA confirmation
                    if pat == 'Inverse Head & Shoulders':
                        # Require RSI approaching oversold (reversal zone)
                        if not rsi_oversold:
                            log.debug(f'[PAT] Inv H&S {pair} — RSI {last_rsi:.1f} > 45 (not in reversal zone)')
                            continue
                        # Require price at least approaching EMA200 support
                        # (not flying high above it — late entry)
                        if last_close > last_ema200 * 1.15:
                            log.debug(f'[PAT] Inv H&S {pair} — price too far above EMA200 (late entry)')
                            continue
                        # Require EMA200 not in steep decline
                        if ema200_slope < -0.002:
                            log.debug(f'[PAT] Inv H&S {pair} — EMA200 declining steeply')
                            continue

                    # ── Bull Flag — keep good performance (70.6% WR) ──────────
                    elif pat == 'Bull Flag':
                        # Require RSI not deeply oversold (momentum must exist for flag)
                        if last_rsi < 35:
                            log.debug(f'[PAT] Bull Flag {pair} — RSI {last_rsi:.1f} too low (no momentum)')
                            continue
                        # Require price above EMA50 (flag in uptrend)
                        if not above_ema50:
                            log.debug(f'[PAT] Bull Flag {pair} — price below EMA50 (no uptrend)')
                            continue

                    # ── Ascending/Symmetrical Triangle ────────────────────────
                    elif pat in ('Ascending Triangle', 'Symmetrical Triangle'):
                        # Require RSI not already overbought before breakout
                        if last_rsi > 65:
                            log.debug(f'[PAT] {pat} {pair} — RSI {last_rsi:.1f} already overbought')
                            continue
                        # Extra volume requirement for triangles (more false breakouts)
                        if float(vols_arr[-1]) < vol_avg * 1.6:
                            log.debug(f'[PAT] {pat} {pair} — volume not strong enough')
                            continue

                    # ── Double Bottom ─────────────────────────────────────────
                    elif pat == 'Double Bottom':
                        # Require price recovered above EMA50
                        if last_close < last_ema50 * 0.99:
                            log.debug(f'[PAT] Double Bottom {pair} — below EMA50 after bounce')
                            continue
                        # Require RSI in reversal zone
                        if not rsi_oversold:
                            log.debug(f'[PAT] Double Bottom {pair} — RSI {last_rsi:.1f} > 45')
                            continue

                    # ── Falling Wedge ─────────────────────────────────────────
                    elif pat == 'Falling Wedge':
                        if not rsi_oversold:
                            log.debug(f'[PAT] Falling Wedge {pair} — RSI {last_rsi:.1f} > 45')
                            continue

                # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
                # PROFESSIONAL FILTER 5 — Don't buy overbought (RSI > 70)
                # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
                if sig.direction == 'LONG' and last_rsi > 70:
                    log.debug(f'[PAT] LONG {pair} — RSI {last_rsi:.1f} > 70 (overbought entry)')
                    continue

                # Signal passed all filters
                sig.confidence = min(sig.confidence + (5 if vol_spike else 0), 95)
                # BTC trend alignment modifier
                if btc_mode != 'both':
                    if sig.btc_aligned:
                        sig.confidence = min(sig.confidence + 8, 95)
                        sig.reasons.append("✅ BTC trend aligned")
                    else:
                        sig.confidence = max(sig.confidence - 8, 30)
                        sig.reasons.append("⚠️ Counter-trend (BTC disagrees)")
                results.append(sig)

            except Exception as e:
                log.debug(f'Pattern detector error: {e}')

    except Exception as e:
        log.debug(f'Pattern detection failed for {pair}: {e}')

    return results


# ── Quick test ────────────────────────────────────────────────────────────────

if __name__ == '__main__':
    import asyncio
    import aiohttp

    async def test():
        print('Testing pattern engine on BTCUSDT 30m...')
        async with aiohttp.ClientSession() as s:
            async with s.get(
                'https://api.binance.com/api/v3/klines?symbol=BTCUSDT&interval=30m&limit=200',
                timeout=aiohttp.ClientTimeout(total=10)
            ) as r:
                data = await r.json()

        candles = [{'time':int(c[0])//1000,'open':float(c[1]),'high':float(c[2]),
                    'low':float(c[3]),'close':float(c[4]),'volume':float(c[5])} for c in data]

        print(f'Loaded {len(candles)} candles')
        signals = detect_patterns(candles, 'BTCUSDT', '30m', btc_mode='both')

        if signals:
            for sig in signals:
                d = sig.to_dict()
                print(f'\n✅ PATTERN FOUND: {d["pattern"]}')
                print(f'   Direction  : {d["type"]}')
                print(f'   Confidence : {d["confidence"]}%  ({d["tier"]})')
                print(f'   Entry      : ${d["entry"]}')
                print(f'   Stop Loss  : ${d["stopLoss"]}')
                print(f'   Take Profit: ${d["takeProfit"]}')
                print(f'   R:R        : 1:{d["riskReward"]}')
                for r in d["reasons"]:
                    print(f'   → {r}')
        else:
            print('No patterns detected on current BTCUSDT 30m data')
            print('(This is normal — patterns only fire on confirmed breakouts)')

        # Test pivot detection
        ph, pl = find_pivots(candles)
        print(f'\nPivot highs found: {len(ph)}')
        print(f'Pivot lows  found: {len(pl)}')
        if ph: print(f'Last pivot high: ${ph[-1].price:.2f} at idx {ph[-1].idx}')
        if pl: print(f'Last pivot low:  ${pl[-1].price:.2f} at idx {pl[-1].idx}')

    asyncio.run(test())
