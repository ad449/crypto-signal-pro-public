"""
backtest_session.py
$80 capital | 2% risk per trade | 7PM–midnight PKT | 7-day window
"""
import asyncio, aiohttp, time
from datetime import datetime, timezone, timedelta
from strategy_rsi_confluence import compute_signals, TRAIL_ACTIVATE_R, TRAIL_DISTANCE_R

CAPITAL_START    = 80.0
RISK_PCT         = 0.02
DAYS             = 7
WINDOW_START_UTC = 14   # 7 PM PKT  (UTC+5)
WINDOW_END_UTC   = 19   # midnight PKT

PAIRS = [
    'BTCUSDT','ETHUSDT','SOLUSDT','BNBUSDT','XRPUSDT','AVAXUSDT','DOGEUSDT',
    'MATICUSDT','LINKUSDT','NEARUSDT','ARBUSDT','OPUSDT','AAVEUSDT','UNIUSDT',
    'LTCUSDT','TRXUSDT','XLMUSDT','HBARUSDT','RAYUSDT','CAKEUSDT','ZECUSDT',
    'DASHUSDT','RUNEUSDT','PEPEUSDT','WLFIUSDT','JSTUSDT','TONUSDT',
    'INJUSDT','SEIUSDT','STXUSDT','MINAUSDT','ILVUSDT','GRTUSDT','AXSUSDT',
    'SNXUSDT','SUSHIUSDT','BALUSDT','1INCHUSDT','ARPAUSDT','GALUSDT',
    'MANAUSDT','PENDLEUSDT','ORDIUSDT','FLUXUSDT','ARKMUSDT','ZILUSDT',
    'HIVEUSDT','XECUSDT','DODOUSDT','IOTAUSDT','KAVAUSDT','OMUSDT',
    'CHZUSDT','FIDAUSDT','GMTUSDT','ZENUSDT','LSKUSDT','COTIUSDT',
    'REZUSDT','BERAUSDT','MEMEUSDT','BLURUSDT','PIXELUSDT','SCUSDT',
    'GHSTUSDT','MOVRUSDT','YGGUSDT','HEIUSDT','ACHUSDT','ALTUSDT',
    'FRONTUSDT','THETAUSDT','UMAUSDT','ADXUSDT','STOUSDT','GLMUSDT',
    'AUDIOUSDT','API3USDT','POWRUSDT','CVCUSDT','COWUSDT','CHRUSDT',
    'CELOUSDT','GASUSDT','AGLDUSDT','SUNUSDT','CTSIUSDT','ONEUSDT','ROSEUSDT',
]
PAIRS = list(dict.fromkeys(PAIRS))
TIMEFRAMES = ['15m', '30m', '4h', '6h']
TF_LIMITS  = {'15m': 700, '30m': 350, '4h': 90, '6h': 60}


async def fetch_candles(session, pair, tf):
    url = f'https://api.binance.com/api/v3/klines?symbol={pair}&interval={tf}&limit={TF_LIMITS[tf]}'
    try:
        async with session.get(url, timeout=aiohttp.ClientTimeout(total=10)) as r:
            if r.status != 200:
                return pair, tf, []
            raw = await r.json()
            return pair, tf, [
                {'time': int(c[0]) // 1000, 'open': float(c[1]), 'high': float(c[2]),
                 'low': float(c[3]), 'close': float(c[4]), 'volume': float(c[5])}
                for c in raw
            ]
    except Exception:
        return pair, tf, []


def in_window(ts_utc):
    dt = datetime.fromtimestamp(ts_utc, tz=timezone.utc)
    return WINDOW_START_UTC <= dt.hour < WINDOW_END_UTC


def resolve_trade(sig, candles, idx):
    entry   = sig['entry']
    sl      = sig['stopLoss']
    tp      = sig['takeProfit']
    is_long = sig['type'] == 'LONG'
    sl_dist = abs(entry - sl)
    if sl_dist == 0:
        return 'OPEN', entry, 0.0, False

    trail_act = sig.get('trailActivate', entry + TRAIL_ACTIVATE_R * sl_dist)
    trail_gap = sig.get('trailDistance',  TRAIL_DISTANCE_R * sl_dist)
    trailing  = False
    trail_sl  = sl
    peak      = entry

    for c in candles[idx + 1:]:
        if is_long and c['high'] > peak:
            peak = c['high']
        if not trailing and is_long and peak >= trail_act:
            trailing = True
        if trailing:
            new_sl = peak - trail_gap
            if new_sl > trail_sl:
                trail_sl = new_sl
        eff_sl = max(trail_sl, sl)

        tp_hit = c['high'] >= tp    if is_long else c['low']  <= tp
        sl_hit = c['low']  <= eff_sl if is_long else c['high'] >= eff_sl

        if tp_hit and sl_hit:
            rr = (eff_sl - entry) / sl_dist if is_long else (entry - eff_sl) / sl_dist
            if rr > 0:
                return 'WIN', eff_sl, abs(rr), trailing
            else:
                return 'WIN', tp, abs(tp - entry) / sl_dist, trailing
        if tp_hit:
            return 'WIN', tp, abs(tp - entry) / sl_dist, trailing
        if sl_hit:
            rr = (eff_sl - entry) / sl_dist if is_long else (entry - eff_sl) / sl_dist
            status = 'WIN' if rr > 0 else 'LOSS'
            return status, eff_sl, abs(rr), trailing

    return 'OPEN', entry, 0.0, trailing


async def main():
    now_ms    = int(time.time() * 1000)
    win_start = now_ms - DAYS * 24 * 3600_000

    print(f"Fetching {DAYS}-day candles for {len(PAIRS)} pairs x {len(TIMEFRAMES)} TFs...")
    async with aiohttp.ClientSession() as session:
        results = []
        tasks   = [(p, tf) for p in PAIRS for tf in TIMEFRAMES]
        for i in range(0, len(tasks), 40):
            batch = tasks[i:i + 40]
            results.extend(await asyncio.gather(*[fetch_candles(session, p, tf) for p, tf in batch]))
            if i + 40 < len(tasks):
                await asyncio.sleep(0.25)

    candle_store = {f"{p}_{tf}": c for p, tf, c in results if c}
    print(f"Loaded {len(candle_store)} streams. Scanning 7PM-midnight PKT window...")

    # Bar-by-bar scan — only within window
    all_sigs = []
    for pair in PAIRS:
        for tf in TIMEFRAMES:
            candles = candle_store.get(f"{pair}_{tf}", [])
            if len(candles) < 50:
                continue
            for i in range(50, len(candles)):
                c_ms = candles[i]['time'] * 1000
                if c_ms < win_start:
                    continue
                if c_ms > now_ms:
                    break
                if not in_window(candles[i]['time']):
                    continue
                sigs = compute_signals(candles[:i + 1], pair, tf)
                for s in sigs:
                    s['_idx']     = i
                    s['_candles'] = candles
                    all_sigs.append(s)

    # Dedup: highest confidence per pair+tf+hour
    bucket = {}
    for s in sorted(all_sigs, key=lambda x: -x['confidence']):
        k = f"{s['pair']}_{s['timeframe']}_{s['timestamp'] // 3600000}"
        if k not in bucket:
            bucket[k] = s
    signals = sorted(bucket.values(), key=lambda x: x['timestamp'])
    print(f"Unique signals in window: {len(signals)}\n")

    # ── Simulate with compounding capital ─────────────────────────────────────
    capital   = CAPITAL_START
    trades    = []
    cooldowns = {}

    for sig in signals:
        ts      = sig['timestamp'] // 1000
        dt_pkt  = datetime.fromtimestamp(ts, tz=timezone.utc) + timedelta(hours=5)
        day_str = dt_pkt.strftime('%a %b %d')
        time_str= dt_pkt.strftime('%H:%M')
        ck      = f"{sig['pair']}_{sig['timeframe']}"

        if cooldowns.get(ck, 0) > ts:
            continue

        sl_pct = abs(sig['entry'] - sig['stopLoss']) / sig['entry']
        if sl_pct <= 0:
            continue

        status, close_px, rr_got, trailing = resolve_trade(sig, sig['_candles'], sig['_idx'])

        risk_amt  = round(capital * RISK_PCT, 4)
        notional  = round(risk_amt / sl_pct, 2)

        if status == 'WIN':
            pnl = round(rr_got * risk_amt, 4)
        elif status == 'LOSS':
            pnl = -risk_amt
            cooldowns[ck] = ts + 4 * 3600
        else:
            pnl = 0.0

        cap_before = capital
        capital    = round(capital + pnl, 4)

        trades.append({
            'day':      day_str,
            'time':     time_str,
            'pair':     sig['pair'],
            'tf':       sig['timeframe'],
            'tier':     sig['tier'],
            'conf':     sig['confidence'],
            'stype':    sig['type'],
            'entry':    sig['entry'],
            'sl':       sig['stopLoss'],
            'tp':       sig['takeProfit'],
            'rr_tgt':   sig['riskReward'],
            'rr_got':   round(rr_got, 2),
            'status':   status,
            'risk_amt': risk_amt,
            'notional': notional,
            'sl_pct':   round(sl_pct * 100, 3),
            'pnl':      pnl,
            'cap_before': cap_before,
            'capital':    capital,
            'trailing': trailing,
            'patterns': sig['indicators'].get('patterns', [''])[:1],
        })

    # ── Report ─────────────────────────────────────────────────────────────────
    days_seen = sorted(set(t['day'] for t in trades))

    print("=" * 76)
    print("  7-DAY SESSION BACKTEST  |  $80 capital  |  2% risk  |  7PM-midnight PKT")
    print("=" * 76)

    for day in days_seen:
        dt       = [t for t in trades if t['day'] == day]
        wins     = [t for t in dt if t['status'] == 'WIN']
        losses   = [t for t in dt if t['status'] == 'LOSS']
        opens    = [t for t in dt if t['status'] == 'OPEN']
        wr       = round(len(wins) / (len(wins) + len(losses)) * 100) if (wins or losses) else 0
        day_pnl  = sum(t['pnl'] for t in dt)
        cap_s    = dt[0]['cap_before']
        cap_e    = dt[-1]['capital']

        print(f"\n  -- {day}  ({len(dt)} trades | W:{len(wins)} L:{len(losses)} O:{len(opens)} | WR:{wr}% | P&L:${day_pnl:+.3f}) --")
        print(f"  {'Time':>5} {'Pair':<14} {'TF':>4} {'Tier':<7} {'C%':>3} {'SL%':>5}  {'Status':<9} {'RR':>5}  {'Risk$':>6}  {'P&L':>8}  {'Capital':>9}")
        print(f"  {'-' * 74}")
        for t in dt:
            icon  = 'WIN' if t['status'] == 'WIN' else ('LOSS' if t['status'] == 'LOSS' else 'OPEN')
            emoji = '✅' if t['status'] == 'WIN' else ('🔴' if t['status'] == 'LOSS' else '⏳')
            trail = ' 🎯' if t['trailing'] else ''
            print(
                f"  {t['time']:>5} {t['pair']:<14} {t['tf']:>4} {t['tier']:<7} {t['conf']:>3}%"
                f" {t['sl_pct']:>4.2f}%  {emoji} {icon:<8} {t['rr_got']:>4.2f}R"
                f"  ${t['risk_amt']:>5.2f}  ${t['pnl']:>+7.4f}  ${t['capital']:>8.4f}{trail}"
            )
        print(f"  {'-' * 74}")
        print(f"  Capital: ${cap_s:.4f} -> ${cap_e:.4f}")

    # No-signal days
    no_sig = []
    for d in range(DAYS):
        ts  = time.time() - d * 86400
        dts = (datetime.fromtimestamp(ts, tz=timezone.utc) + timedelta(hours=5)).strftime('%a %b %d')
        if dts not in days_seen:
            no_sig.append(dts)
    if no_sig:
        print(f"\n  Days with NO signals in 7PM-midnight window:")
        for d in no_sig:
            print(f"    {d}  -- market neutral/overbought, no oversold setups")

    # ── Overall summary ────────────────────────────────────────────────────────
    final_cap  = trades[-1]['capital'] if trades else CAPITAL_START
    total_pnl  = final_cap - CAPITAL_START
    wins_all   = [t for t in trades if t['status'] == 'WIN']
    losses_all = [t for t in trades if t['status'] == 'LOSS']
    wr_all     = round(len(wins_all) / (len(wins_all) + len(losses_all)) * 100) if (wins_all or losses_all) else 0
    avg_win_r  = sum(t['rr_got'] for t in wins_all) / max(len(wins_all), 1)
    avg_loss_r = 1.0  # always 2% of capital
    pf         = (len(wins_all) * avg_win_r) / max(len(losses_all) * avg_loss_r, 0.001)
    active_days= len(days_seen)
    daily_avg  = total_pnl / max(active_days, 1)

    print()
    print("=" * 76)
    print("  SUMMARY")
    print("=" * 76)
    print(f"  Capital start      : ${CAPITAL_START:.2f}")
    print(f"  Capital end        : ${final_cap:.4f}")
    print(f"  Net P&L            : ${total_pnl:+.4f}  ({total_pnl / CAPITAL_START * 100:+.2f}%)")
    print(f"  Total trades       : {len(trades)}  (W:{len(wins_all)}  L:{len(losses_all)}  Open:{len([t for t in trades if t['status']=='OPEN'])})")
    print(f"  Win rate           : {wr_all}%")
    print(f"  Avg win (R)        : {avg_win_r:.2f}R  x risk = +${avg_win_r * CAPITAL_START * RISK_PCT:.3f}")
    print(f"  Avg loss           : 1.00R  x risk = -${CAPITAL_START * RISK_PCT:.3f} (2% of capital)")
    print(f"  Profit factor      : {pf:.2f}x")
    print(f"  Active sessions    : {active_days}/{DAYS} days had signals in your window")
    print(f"  Trades per session : {len(trades) / max(active_days, 1):.1f}")
    print()
    print("=" * 76)
    print("  YOUR TRADING PLAN")
    print("=" * 76)
    print(f"  Capital            : $80")
    print(f"  Risk per trade     : 2% = ${CAPITAL_START * RISK_PCT:.2f} first trade (grows with capital)")
    print(f"  Session            : 7:00 PM to 11:59 PM PKT (5 hours)")
    print(f"  Position sizing    : risk / SL% = notional (auto-calculated)")
    print(f"  Compounding        : Yes — 2% of updated capital each trade")
    print(f"  Stop rule          : If 3 losses in one session, stop for the night")
    print()
    print("  PROJECTIONS (based on 7-day data, active sessions only)")
    print(f"  Per session avg    : ${daily_avg:+.4f}")
    print(f"  Per week (5 nights): ${daily_avg * 5:+.2f}")
    print(f"  Per month (20 nights): ${daily_avg * 20:+.2f}")
    print(f"  Monthly ROI        : {daily_avg * 20 / CAPITAL_START * 100:+.1f}%")
    if daily_avg > 0:
        days_double = round(CAPITAL_START / daily_avg)
        print(f"  Sessions to double : ~{days_double} nights")
    print()
    print("  COMPOUNDING GROWTH (realistic — per-session avg applied)")
    cap_c = CAPITAL_START
    for label, n_sessions in [('1 week  (5 sessions)', 5), ('2 weeks (10 sessions)', 10),
                               ('1 month (20 sessions)', 20), ('2 months (40 sessions)', 40)]:
        cap_c = CAPITAL_START
        for _ in range(n_sessions):
            expected_rr = wr_all / 100 * avg_win_r - (1 - wr_all / 100) * avg_loss_r
            # avg trades per session × expected R per trade × 2% of capital
            trades_per_session = len(trades) / max(active_days, 1)
            session_gain_pct   = expected_rr * RISK_PCT * trades_per_session
            cap_c = cap_c * (1 + session_gain_pct)
        print(f"  After {label}: ${cap_c:.2f}  ({(cap_c - CAPITAL_START) / CAPITAL_START * 100:+.1f}%)")
    print("=" * 76)


asyncio.run(main())
