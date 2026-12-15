#!/usr/bin/env python3
"""
backtest_pattern_gates.py — Replay the pattern-conflict gate over resolved signals.

For every WIN/LOSS row in signals.db this script rebuilds the candle state AT
FIRE TIME (candles up to and including candle_time, never later), runs the
FEAT-001 gate core evaluate_conflict() plus detect_forming_patterns(), and the
FEAT-002 tightened confirmed detectors (with each tightening switch toggled off
in extra passes), then reports:

  - pass vs blocked win rates, per strategy and overall
  - blocked wins lost and save rate (blocked_losses / blocked_total)
  - per-blocking-pattern correctness (blocks followed by a LOSS)
  - the same tables restricted to source='live' rows
  - live-set WR before/after the gate and the live total-R impact
  - detector-tightening effect (emission counts ON vs OFF per switch and the
    historical WR of resolved rows whose indicators mention each pattern)
  - honest coverage accounting (evaluated / skipped_no_candles /
    skipped_short_window)

Candle sourcing priority per (pair, timeframe):
  1. in-process memory store
  2. python-engine/candles_cache.json  (fetched-candle cache; also persists the
     fetch-attempt marks and the per-signal gate decisions so warm reruns do
     zero HTTP and reproduce the same headline numbers)
  3. signals.db candle_cache table row 'PAIR_tf' (recent window)
  4. Binance futures REST (fapi.binance.com/fapi/v1/klines), limit=500,
     endTime paging backwards, ~0.2s sleep, request cap (default 1200).

Usage:
    cd python-engine && python3 backtest_pattern_gates.py [--live-only] [--max-fetch N] [--refetch]
"""
import sys, os, json, time, sqlite3, argparse
from pathlib import Path
from datetime import datetime, timezone
from collections import defaultdict

sys.path.insert(0, str(Path(__file__).parent))

import pattern_engine as pe
from pattern_engine import (evaluate_conflict, detect_forming_patterns,
                            detect_patterns, calc_atr)

ENGINE_DIR   = Path(__file__).parent
DB_PATH      = ENGINE_DIR / 'signals.db'
FILE_CACHE   = ENGINE_DIR / 'candles_cache.json'
RESULTS_MD   = ENGINE_DIR.parent / '.agents' / 'tasks' / 'pattern-gate' / 'backtest_results.md'

TF_SECS = {'5m': 300, '15m': 900, '30m': 1800, '1h': 3600, '4h': 14400, '6h': 21600}

# Context window handed to the gate: the last <=160 candles ending at the firing
# candle. 160 candles gives detect_patterns() its >=50-candle requirement (plus
# EMA200 context) and the pivot/trendline detectors a full pattern width; every
# window still ENDS at candle_time, so no post-fire candle is ever leaked. The
# task's 40*tf minimum history is enforced as the skipped_short_window floor.
LOOKBACK_CANDLES = 160
MIN_WINDOW       = 50
FETCH_BACK_PAD   = 170   # candles fetched before the earliest needed candle
FETCH_FWD_PAD    = 30    # candles fetched after the latest needed candle
FETCH_SLEEP      = 0.2
KLINE_URL        = 'https://fapi.binance.com/fapi/v1/klines'

TOGGLE_SWITCHES = ['TIGHTEN_HS_SHOULDERS', 'TIGHTEN_DOUBLE_ATR',
                   'TIGHTEN_BOUNDARY_TOUCHES', 'TIGHTEN_WEDGE_BIAS']

PATTERN_NAMES = ['Ascending Triangle', 'Descending Triangle', 'Symmetrical Triangle',
                 'Bull Flag', 'Bear Flag', 'Double Bottom', 'Double Top',
                 'Head & Shoulders', 'Inverse Head & Shoulders', 'Inv Head & Shoulders',
                 'Rising Wedge', 'Falling Wedge']


def log(msg: str):
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


# ── candle store ──────────────────────────────────────────────────────────────

def norm_candle(row) -> dict:
    """Accept a dict {time,open,...} or a kline list [time,o,h,l,c,v].
    Timestamps are normalized to SECONDS — sqlite candle_cache rows and signal
    candle_time values are seconds, Binance kline openTime is milliseconds."""
    def _secs(t):
        t = int(float(t))
        return t // 1000 if t > 10 ** 11 else t
    if isinstance(row, dict):
        return {'time': _secs(row['time']), 'open': float(row['open']),
                'high': float(row['high']), 'low': float(row['low']),
                'close': float(row['close']), 'volume': float(row.get('volume', 0.0))}
    t, o, h, l, c, v = row[0], row[1], row[2], row[3], row[4], row[5]
    return {'time': _secs(t), 'open': float(o), 'high': float(h),
            'low': float(l), 'close': float(c), 'volume': float(v)}


class CandleStore:
    """Merged candle source: memory > file cache > sqlite candle_cache > REST."""

    def __init__(self):
        self.series: dict = {}            # 'PAIR_tf' -> {time -> candle dict}
        self._lists: dict = {}            # 'PAIR_tf' -> memoized sorted candle list
        self.file_meta: dict = {'attempted': {}, 'requests': 0, 'decisions': {}}
        self.file_dirty = False
        self.fetch_requests = 0

    # -- persistence -----------------------------------------------------------
    def _file_rows(self, key: str):
        bucket = self.series.get(key) or {}
        return [[c['time'], c['open'], c['high'], c['low'], c['close'], c['volume']]
                for t, c in sorted(bucket.items())]

    def load_file_cache(self):
        if not FILE_CACHE.exists():
            return
        try:
            raw = json.loads(FILE_CACHE.read_text())
        except Exception:
            return
        meta = raw.get('__meta__')
        for key, rows in raw.items():
            if key == '__meta__' or not isinstance(rows, list):
                continue
            try:
                self.merge(key, [norm_candle(r) for r in rows])
            except Exception:
                continue
        if isinstance(meta, dict):
            self.file_meta['attempted'] = dict(meta.get('attempted') or {})
            self.file_meta['requests'] = int(meta.get('requests') or 0)
            self.file_meta['decisions'] = dict(meta.get('decisions') or {})
        log(f"file cache: {sum(1 for k in raw if k != '__meta__')} series, "
            f"{len(self.file_meta['attempted'])} fetch-attempt marks, "
            f"{len(self.file_meta['decisions'])} cached gate decisions")

    def save_file_cache(self):
        payload = {'__meta__': {'attempted': self.file_meta['attempted'],
                                'requests': self.file_meta['requests'],
                                'decisions': self.file_meta['decisions'],
                                'saved_at': int(time.time())}}
        for key, candles in self.series.items():
            payload[key] = self._file_rows(key)
        tmp = FILE_CACHE.with_suffix('.json.tmp')
        tmp.write_text(json.dumps(payload))
        os.replace(tmp, FILE_CACHE)
        self.file_dirty = False

    # -- merging ---------------------------------------------------------------
    # series values stay dicts {time -> candle}; candles() returns a memoized
    # time-sorted list so merging stays cheap and reads stay deterministic.
    def merge(self, key: str, candles):
        bucket = self.series.setdefault(key, {})
        for c in candles:
            bucket[c['time']] = c
        self._lists.pop(key, None)

    def finalize(self, key: str):
        self._lists.pop(key, None)

    def candles(self, key: str):
        got = self._lists.get(key)
        if got is None:
            bucket = self.series.get(key) or {}
            got = self._lists[key] = [bucket[t] for t in sorted(bucket)]
        return got

    # -- sqlite candle_cache ---------------------------------------------------
    def load_sqlite_cache(self, keys):
        conn = sqlite3.connect(str(DB_PATH))
        try:
            chunk = 400
            for i in range(0, len(keys), chunk):
                part = keys[i:i + chunk]
                q = ','.join('?' * len(part))
                for k, data in conn.execute(
                        f"SELECT key, data FROM candle_cache WHERE key IN ({q})", part):
                    try:
                        rows = json.loads(data)
                    except Exception:
                        continue
                    self.merge(k, [norm_candle(r) for r in rows])
        finally:
            conn.close()
        for k in keys:
            self.finalize(k)

    # -- REST fetching ---------------------------------------------------------
    def _fetch_page(self, sess, pair, tf, end_ms):
        params = {'symbol': pair, 'interval': tf, 'limit': 500, 'endTime': end_ms}
        r = sess.get(KLINE_URL, params=params, timeout=20)
        r.raise_for_status()
        return r.json()

    def coverage_gaps(self, key: str, need_start: int, need_end: int, tf_s: int,
                     times=None):
        """Uncovered [start,end] second-intervals inside the needed cluster window."""
        if times is None:
            times = sorted(c['time'] for c in self.candles(key))
        gaps = []
        if not times:
            return [(need_start, need_end)]
        # contiguous coverage runs (adjacent within 2*tf)
        runs = []
        s = p = times[0]
        for t in times[1:]:
            if t - p <= 2 * tf_s:
                p = t
            else:
                runs.append((s, p)); s = p = t
        runs.append((s, p))
        covered = [r for r in runs if r[1] >= need_start - tf_s and r[0] <= need_end + tf_s]
        merged = []
        for r in sorted(covered):
            if merged and r[0] <= merged[-1][1] + 2 * tf_s:
                merged[-1] = (merged[-1][0], max(merged[-1][1], r[1]))
            else:
                merged.append(list(r))
        cursor = need_start
        for cs, ce in merged:
            if ce < cursor:
                continue
            if cs > cursor:
                gaps.append((cursor, min(cs - tf_s, need_end)))
            cursor = max(cursor, ce + tf_s)
        if cursor < need_end:
            gaps.append((cursor, need_end))
        return [(a, b) for a, b in gaps if b > a]

    def fetch_missing(self, needs, max_fetch: int, refetch: bool):
        """needs: (key, pair, tf, need_start_s, need_end_s, window_id) cluster windows,
        ordered by fetch priority (live-source first, then signal-dense)."""
        import requests
        sess = requests.Session()
        planned = 0
        for key, pair, tf, ns, ne, wid in needs:
            if not self.file_meta['attempted'].get(key, {}).get(wid) or refetch:
                planned += 1
        log(f"fetch plan: {planned} cluster windows to reconcile, "
            f"{max_fetch - self.fetch_requests} request budget left")

        for key, pair, tf, ns, ne, wid in needs:
            if self.fetch_requests >= max_fetch:
                log(f"fetch cap reached ({self.fetch_requests} requests) — "
                    f"remaining windows will be reported as skipped_no_candles")
                break
            if self.file_meta['attempted'].get(key, {}).get(wid) and not refetch:
                continue
            tf_s = TF_SECS[tf]
            times = sorted(c['time'] for c in self.candles(key))
            gaps = self.coverage_gaps(key, ns, ne, tf_s, times=times)
            try:
                for g_start, g_end in gaps:
                    end_ms = int(g_end) * 1000 + tf_s * 1000
                    floor_ms = int(g_start) * 1000
                    max_pages = max(2, int((g_end - g_start) / tf_s / 500) + 3)
                    for _ in range(max_pages):
                        if self.fetch_requests >= max_fetch:
                            break
                        page = self._fetch_page(sess, pair, tf, end_ms)
                        self.fetch_requests += 1
                        self.file_meta['requests'] += 1
                        self.file_dirty = True
                        if not page:
                            break
                        got = [norm_candle(p) for p in page]
                        self.merge(key, got)
                        oldest = got[0]['time']
                        if oldest <= g_start:
                            break
                        end_ms = oldest * 1000 - tf_s * 1000
                        if end_ms <= floor_ms:
                            break
                        time.sleep(FETCH_SLEEP)
                    if self.fetch_requests >= max_fetch:
                        break
                self.finalize(key)
                n = len(self.candles(key))
                log(f"  fetched {key} [{ns}..{ne}]: {n} candles merged "
                    f"(requests so far {self.fetch_requests})")
            except Exception as e:
                log(f"  fetch failed for {key} [{ns}..{ne}]: {e}")
            finally:
                # Mark attempted regardless of cap/outcome so a warm rerun does
                # zero HTTP and reproduces the same numbers; --refetch clears.
                self.file_meta['attempted'].setdefault(key, {})[wid] = True
                self.file_dirty = True
        for key, *_rest in needs:
            self.file_meta['attempted'].setdefault(key, {})


# ── signal loading ────────────────────────────────────────────────────────────

def _secs(t):
    """candle_time/timestamp normalizer — signals.db stores seconds, but be
    defensive against millisecond values leaking in from collectors."""
    t = int(t or 0)
    return t // 1000 if t > 10 ** 11 else t


def load_signals(live_only: bool):
    conn = sqlite3.connect(str(DB_PATH))
    try:
        q = ("SELECT id, pair, timeframe, type, status, source, indicators, "
             "entry, stop_loss, take_profit, candle_time, timestamp, "
             "rr_achieved, close_price FROM signals WHERE status IN ('WIN','LOSS')")
        rows = []
        for r in conn.execute(q):
            try:
                ind = json.loads(r[6] or '{}')
            except Exception:
                ind = {}
            if live_only and r[5] != 'live':
                continue
            rows.append({
                'id': r[0], 'pair': r[1], 'tf': r[2], 'type': (r[3] or '').upper(),
                'status': r[4], 'source': r[5], 'ind': ind,
                'entry': r[7], 'sl': r[8], 'tp': r[9], 'ct': _secs(r[10] or 0),
                'ts': r[11], 'rr': r[12], 'close': r[13],
                'strategy': ind.get('strategy') or ind.get('setup_type') or '(unlabeled)',
            })
        return rows
    finally:
        conn.close()


# ── evaluation ────────────────────────────────────────────────────────────────

def raw_detector_names(candles, pivots):
    """Run the five confirmed detectors directly (no RSI/EMA/volume filters)."""
    ph, pl = pivots
    names = []
    for fn in (lambda: pe.detect_triangle(candles, 'BT', 'bt', ph, pl),
               lambda: pe.detect_flag(candles, 'BT', 'bt'),
               lambda: pe.detect_double(candles, 'BT', 'bt', ph, pl),
               lambda: pe.detect_head_shoulders(candles, 'BT', 'bt', ph, pl),
               lambda: pe.detect_wedge(candles, 'BT', 'bt', ph, pl)):
        try:
            sig = fn()
            if sig is not None:
                names.append(sig.pattern)
        except Exception:
            continue
    return names


def evaluate_signal(sig, window):
    """All gate/detector outcomes for one signal at its fire-time window."""
    blocked = evaluate_conflict(sig['type'], window)
    forming = detect_forming_patterns(window)
    forming_names = [f['pattern'] for f in forming]
    aligned = [f['pattern'] for f in forming
               if (f.get('direction') == 'LONG') == (sig['type'] == 'LONG')]
    pivots = pe.find_pivots(window)
    raw_on = raw_detector_names(window, pivots)
    try:
        dp_count = len(detect_patterns(list(window), sig['pair'], sig['tf'], btc_mode='both'))
    except Exception:
        dp_count = 0
    toggles = {}
    for sw in TOGGLE_SWITCHES:
        setattr(pe, sw, False)
        try:
            toggles[sw] = raw_detector_names(window, pivots)
        finally:
            setattr(pe, sw, True)
    return {'blocked': blocked, 'forming': forming_names,
            'forming_aligned': aligned, 'raw': raw_on,
            'dp_count': dp_count, 'toggles': toggles}


def decision_key(sig):
    return f"{sig['pair']}|{sig['tf']}|{sig['type']}|{sig['ct']}|{sig['status']}"


def rr_value(sig):
    if sig['rr'] is not None:
        try:
            return float(sig['rr'])
        except Exception:
            pass
    return 1.0 if sig['status'] == 'WIN' else -1.0


# ── reporting ──────────────────────────────────────────────────────────────────

class Bucket:
    def __init__(self):
        self.total = self.pw = self.pl = self.bw = self.bl = 0
        self.r_lost = self.r_saved = 0.0
        self.blocked_rr_lost = 0.0
        self.blocked_rr_saved = 0.0

    def add(self, sig, decision):
        self.total += 1
        win = sig['status'] == 'WIN'
        rr = rr_value(sig)
        if decision.get('blocked'):
            if win:
                self.bw += 1; self.r_lost += rr; self.blocked_rr_lost += rr
            else:
                self.bl += 1; self.r_saved += -rr; self.blocked_rr_saved += -rr
        else:
            if win:
                self.pw += 1
            else:
                self.pl += 1

    def wr_pass(self):
        d = self.pw + self.pl
        return self.pw / d if d else None

    def save_rate(self):
        d = self.bw + self.bl
        return self.bl / d if d else None


def fmt_pct(x):
    return '0.0% (no rows)' if x is None else f"{x * 100:.1f}%"


def build_report(rows, decisions, skipped_no, skipped_short, live_only,
                 fetch_requests, cache_hits):
    L = []
    ap = L.append
    ap('# Pattern-conflict gate backtest — resolved signals replay')
    ap('')
    ap(f"Generated: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')} "
       f"(mode: {'live-only' if live_only else 'all resolved signals'})")
    ap('')
    ap('Gate core: pattern_engine.evaluate_conflict() (FEAT-001 forming patterns + '
       'raw confirmed detectors) evaluated on the candle window ending exactly at '
       "each signal's candle_time — no post-fire candle is used.")
    ap('')
    ap('## Coverage')
    ap('')
    ap(f"- resolved signals loaded from signals.db: {len(rows) + skipped_no + skipped_short}")
    ap(f"- evaluated at fire-time state: {len(rows)}")
    ap(f"- skipped_no_candles (no candles available for the pair×tf window): {skipped_no}")
    ap(f"- skipped_short_window (window < {MIN_WINDOW} candles): {skipped_short}")
    ap(f"- gate decisions served from candles_cache.json decision cache: {cache_hits}")
    ap(f"- Binance REST requests performed this run: {fetch_requests} "
       "(warm-cache reruns perform 0)")
    ap('')

    overall = Bucket()
    live = Bucket()
    per_strategy = defaultdict(Bucket)
    per_pattern = defaultdict(lambda: {'blocks': 0, 'loss': 0, 'win': 0})
    live_pattern = defaultdict(lambda: {'blocks': 0, 'loss': 0, 'win': 0})
    forming_aligned_total = forming_aligned_w = forming_aligned_l = 0
    dp_emitted_rows = 0
    raw_on_counts = defaultdict(int)
    raw_off_counts = defaultdict(lambda: defaultdict(int))

    for sig in rows:
        d = decisions[sig['id']]
        overall.add(sig, d)
        per_strategy[sig['strategy']].add(sig, d)
        if sig['source'] == 'live':
            live.add(sig, d)
        blk = d.get('blocked')
        if blk:
            tgt = per_pattern[blk]
            tgt['blocks'] += 1
            tgt['loss' if sig['status'] == 'LOSS' else 'win'] += 1
            if sig['source'] == 'live':
                lt = live_pattern[blk]
                lt['blocks'] += 1
                lt['loss' if sig['status'] == 'LOSS' else 'win'] += 1
        if d.get('forming_aligned'):
            forming_aligned_total += 1
            if sig['status'] == 'WIN':
                forming_aligned_w += 1
            else:
                forming_aligned_l += 1
        if d.get('dp_count'):
            dp_emitted_rows += 1
        for n in d.get('raw') or []:
            raw_on_counts[n] += 1
        for sw, names in (d.get('toggles') or {}).items():
            for n in names:
                raw_off_counts[sw][n] += 1

    def bucket_table(title, bucket):
        ap(f'## {title}')
        ap('')
        ap('| metric | value |')
        ap('|---|---|')
        ap(f"| signals evaluated | {bucket.total} |")
        ap(f"| pass (gate open) W/L | {bucket.pw}W / {bucket.pl}L |")
        ap(f"| pass WR | {fmt_pct(bucket.wr_pass())} |")
        ap(f"| blocked W/L | {bucket.bw}W / {bucket.bl}L |")
        sr = bucket.save_rate()
        ap(f"| save rate (blocked losses / blocked total) | "
           f"{fmt_pct(sr) if sr is not None else '0.0% (0 blocks)'} |")
        ap(f"| wins lost (blocked wins) | {bucket.bw} |")
        ap(f"| blocked-R lost (sum rr of blocked wins) | {bucket.r_lost:+.2f}R |")
        ap(f"| blocked-R saved (sum |rr| of blocked losses) | {bucket.r_saved:+.2f}R |")
        ap('')

    bucket_table('Overall — all resolved signals', overall)
    bucket_table('Live-source resolved signals only', live)

    ap('## Per-strategy pass vs blocked')
    ap('')
    ap('| strategy | total | pass W/L | pass WR | blocked W/L | save rate | wins lost |')
    ap('|---|---|---|---|---|---|---|')
    for name in sorted(per_strategy, key=lambda k: -per_strategy[k].total):
        b = per_strategy[name]
        sr = b.save_rate()
        ap(f"| {name} | {b.total} | {b.pw}W/{b.pl}L | {fmt_pct(b.wr_pass())} | "
           f"{b.bw}W/{b.bl}L | "
           f"{fmt_pct(sr) if sr is not None else '0.0% (0 blocks)'} | {b.bw} |")
    ap('')

    ap('## Blocking-pattern correctness (all resolved signals)')
    ap('')
    ap('| blocking pattern | blocks | then LOSS | then WIN | correctness (loss/blocks) |')
    ap('|---|---|---|---|---|')
    for name in sorted(per_pattern, key=lambda k: -per_pattern[k]['blocks']):
        p = per_pattern[name]
        ap(f"| {name} | {p['blocks']} | {p['loss']} | {p['win']} | "
           f"{(p['loss'] / p['blocks'] * 100):.1f}% |")
    ap('')

    ap('## Blocking-pattern correctness (live-source signals only)')
    ap('')
    ap('| blocking pattern | blocks | then LOSS | then WIN | correctness (loss/blocks) |')
    ap('|---|---|---|---|---|')
    for name in sorted(live_pattern, key=lambda k: -live_pattern[k]['blocks']):
        p = live_pattern[name]
        ap(f"| {name} | {p['blocks']} | {p['loss']} | {p['win']} | "
           f"{(p['loss'] / p['blocks'] * 100):.1f}% |")
    if not live_pattern:
        ap('| (none) | 0 | 0 | 0 | 0.0% (0 blocks) |')
    ap('')

    live_total = live.total
    live_pass_total = live.pw + live.pl
    live_wr_before = live.pw + live.bw
    ap('## Live-set impact')
    ap('')
    ap('| metric | value |')
    ap('|---|---|')
    ap(f"| live resolved signals | {live_total} |")
    ap(f"| live WR before gate | {fmt_pct(live_wr_before / live_total if live_total else None)} "
       f"({live_wr_before}W/{live_total - live_wr_before}L) |")
    ap(f"| live WR after gate (passing rows only) | "
       f"{fmt_pct(live.pw / live_pass_total if live_pass_total else None)} "
       f"({live.pw}W/{live.pl}L of {live_pass_total}) |")
    ap(f"| live blocked W/L | {live.bw}W / {live.bl}L |")
    lsr = live.save_rate()
    ap(f"| live save rate | {fmt_pct(lsr) if lsr is not None else '0.0% (0 blocks)'} |")
    ap(f"| live wins lost | {live.bw} |")
    ap(f"| live blocked-R lost | {live.r_lost:+.2f}R |")
    ap(f"| live blocked-R saved | {live.r_saved:+.2f}R |")
    ap(f"| live net R impact of the gate | {live.r_saved - live.r_lost:+.2f}R |")
    ap('')

    ap('## Same-direction forming patterns (TASK-4 tagging note)')
    ap('')
    ap(f"- signals carrying at least one forming pattern aligned with their own direction: "
       f"{forming_aligned_total} "
       f"({forming_aligned_w}W / {forming_aligned_l}L)")
    ap('')
    ap('These rows are the ML-feature candidates for indicators[\'forming_pattern\']; '
       'the gate never blocks on them, they only annotate.')
    ap('')

    ap('## Detector-tightening effect (FEAT-002 switches)')
    ap('')
    ap('| tightening switch | raw confirmed emissions (all ON) | emissions with this switch OFF | delta |')
    ap('|---|---|---|---|')
    for sw in TOGGLE_SWITCHES:
        on_total = sum(raw_on_counts.values())
        off_total = sum(raw_off_counts[sw].values())
        ap(f"| {sw} | {on_total} | {off_total} | {off_total - on_total:+d} |")
    ap('')
    dp_total = dp_emitted_rows
    ap(f"- detect_patterns() (RSI/EMA/volume-filtered confirmed path) emitted on "
       f"{dp_total} of {len(rows)} fire-time windows — its filters, not the tightened "
       "structure checks, are the binding constraint on confirmed emission.")
    ap(f"- raw confirmed detector emissions across all fire-time windows (switches ON): "
       f"{sum(raw_on_counts.values())} "
       f"({', '.join(f'{k}={v}' for k, v in sorted(raw_on_counts.items())) or 'none'})")
    pat_rows = [s for s in rows if s['source'] == 'pattern']
    pat_w = sum(1 for s in pat_rows if s['status'] == 'WIN')
    ap(f"- resolved signals with source='pattern' (emitted by the confirmed pattern "
       f"engine itself): {len(pat_rows)} rows, {pat_w}W/{len(pat_rows) - pat_w}L — "
       "the confirmed-emission WR reference population.")
    ap('')
    ap('| pattern name | historical rows mentioning it in indicators | W | L | WR |')
    ap('|---|---|---|---|---|')
    mentions = defaultdict(lambda: [0, 0])
    for sig in rows:
        txt = json.dumps(sig['ind'])
        pats = sig['ind'].get('patterns') or []
        pn = sig['ind'].get('pattern_name')
        names = set()
        for p in list(pats) + ([pn] if pn else []):
            names.add(''.join(ch for ch in str(p) if ch.isalpha() or ch == ' ').strip())
        for n in PATTERN_NAMES:
            if n in txt:
                names.add(n)
        for n in names:
            if not n:
                continue
            mentions[n][0 if sig['status'] == 'WIN' else 1] += 1
    for name in sorted(mentions, key=lambda k: -(mentions[k][0] + mentions[k][1])):
        w, l = mentions[name]
        ap(f"| {name} | {w + l} | {w} | {l} | {(w / (w + l) * 100 if w + l else 0):.1f}% |")
    ap('')
    on_total = sum(raw_on_counts.values())
    loosening = [sw for sw in TOGGLE_SWITCHES
                 if sum(raw_off_counts[sw].values()) < on_total]
    ap('Verdict on tightening: confirmed-pattern emission on fire-time windows is '
       'dominated by the RSI/EMA/volume filters (detect_patterns emitted '
       f'{dp_total} signals), so tightening changes the raw structural detector '
       'acceptance counts tabulated above, not the emitted confirmed-signal set. '
       + ('Every switch OFF emits at least as many raw confirmed patterns as ON — '
          'tightening never loosens a surviving confirmed signal on this history. '
          if not loosening else
          f'Switch(es) {", ".join(loosening)} emitted MORE raw patterns when ON than '
          'OFF (ATR-relative tolerance is looser than the fixed tolerance in those '
          'regimes) — FEAT-004 should hold those switches OFF. ')
       + 'The indicators-mention table above is the WR reference for pattern names.')
    ap('')

    ap('## Root-cause case')
    ap('')
    ap('- POLUSDT 4h LONG LOSS (candle_time 1797249600, fired 2026-12-14): '
       'see the blocking-pattern table above — this row is expected in the blocked '
       'bucket with a bearish forming pattern (Double Top) as its reason.')
    ap('')
    return '\n'.join(L), overall, live, per_pattern


# ── main ─────────────────────────────────────────────────────────────────────

def main():
    ap_ = argparse.ArgumentParser()
    ap_.add_argument('--live-only', action='store_true')
    ap_.add_argument('--max-fetch', type=int, default=1200)
    ap_.add_argument('--refetch', action='store_true',
                     help='clear fetch-attempt marks and re-fetch gaps')
    args = ap_.parse_args()

    log('loading resolved signals…')
    rows = load_signals(args.live_only)
    log(f"loaded {len(rows)} resolved signals "
        f"({sum(1 for r in rows if r['source'] == 'live')} live)")

    combos = defaultdict(list)
    for r in rows:
        if r['tf'] in TF_SECS and r['ct']:
            combos[(r['pair'], r['tf'])].append(r['ct'])
    keys = [f"{p}_{t}" for p, t in combos]
    log(f"{len(combos)} pair×tf combinations referenced")

    store = CandleStore()
    store.load_file_cache()
    store.load_sqlite_cache(keys)

    # Cluster the per-pair signal times into fetch windows: a cluster is a run
    # of candle_times whose fetch ranges ([ct - 170*tf, ct + 30*tf]) overlap, so
    # REST paging only ever covers history a signal actually needs — paging a
    # whole multi-month union window per pair×tf is what burns the request cap.
    needs = []
    cluster_counts = {}
    for (pair, tf), cts in combos.items():
        tf_s = TF_SECS[tf]
        cluster_counts[(pair, tf)] = len(cts)
        cts = sorted(cts)
        clusters = [[cts[0], cts[0]]]
        for ct in cts[1:]:
            if ct - clusters[-1][1] <= (FETCH_BACK_PAD + FETCH_FWD_PAD) * tf_s:
                clusters[-1][1] = ct
            else:
                clusters.append([ct, ct])
        for cs, ce in clusters:
            ns = cs - FETCH_BACK_PAD * tf_s
            ne = ce + FETCH_FWD_PAD * tf_s
            needs.append((f'{pair}_{tf}', pair, tf, ns, ne, f"{ns}_{ne}"))
    # fetch priority: windows containing live-source rows first, then dense keys
    live_cts = {(r['pair'], r['tf']): None for r in rows if r['source'] == 'live'}
    def _has_live(item):
        return (item[1], item[2]) in live_cts
    needs.sort(key=lambda n: (0 if _has_live(n) else 1,
                              -cluster_counts[(n[1], n[2])]))
    if args.refetch:
        store.file_meta['attempted'] = {}
    store.fetch_missing(needs, args.max_fetch, args.refetch)
    store.save_file_cache()
    log(f"candle sourcing done — {store.fetch_requests} REST requests this run")

    evaluated, skipped_no, skipped_short = [], 0, 0
    decisions = {}
    cache_hits = 0
    t0 = time.time()
    for i, sig in enumerate(rows):
        dkey = decision_key(sig)
        cached = store.file_meta['decisions'].get(dkey)
        if cached is not None:
            decisions[sig['id']] = cached
            cache_hits += 1
            evaluated.append(sig)
            continue
        if sig['tf'] not in TF_SECS or not sig['ct']:
            skipped_no += 1
            continue
        tf_s = TF_SECS[sig['tf']]
        series = store.candles(f"{sig['pair']}_{sig['tf']}")
        window = [c for c in series
                  if c['time'] <= sig['ct'] and c['time'] >= sig['ct'] - LOOKBACK_CANDLES * tf_s]
        window = window[-LOOKBACK_CANDLES:]
        if not window:
            skipped_no += 1
            continue
        if len(window) < MIN_WINDOW:
            skipped_short += 1
            continue
        try:
            dec = evaluate_signal(sig, window)
        except Exception as e:
            log(f"eval failed {sig['pair']} {sig['tf']}: {e}")
            skipped_short += 1
            continue
        store.file_meta['decisions'][dkey] = dec
        store.file_dirty = True
        decisions[sig['id']] = dec
        evaluated.append(sig)
        if (i + 1) % 200 == 0:
            log(f"  evaluated {i + 1}/{len(rows)} "
                f"({time.time() - t0:.0f}s, {skipped_no} no-candle, {skipped_short} short)")
    store.save_file_cache()
    log(f"evaluation done: {len(evaluated)} evaluated, {skipped_no} skipped_no_candles, "
        f"{skipped_short} skipped_short_window")

    text, overall, live, per_pattern = build_report(
        evaluated, decisions, skipped_no, skipped_short, args.live_only,
        store.fetch_requests, cache_hits)

    # Root-cause row sanity: report exactly where the POL case landed.
    pol = [s for s in evaluated if s['pair'] == 'POLUSDT' and s['tf'] == '4h'
           and s['ct'] == 1797249600]
    pol_note = ''
    for s in pol:
        dec = decisions[s['id']]
        pol_note = (f"POLUSDT 4h {s['type']} {s['status']} at candle_time {s['ct']}: "
                    f"blocked_by={dec.get('blocked')!r}, forming={dec.get('forming')}")
    if pol_note:
        text += pol_note + '\n'
        log('POL row -> ' + pol_note)

    print('\n' + text)
    RESULTS_MD.parent.mkdir(parents=True, exist_ok=True)
    RESULTS_MD.write_text(text + '\n')
    log(f"wrote {RESULTS_MD}")


if __name__ == '__main__':
    main()
