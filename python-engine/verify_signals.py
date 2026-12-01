import sqlite3, json, numpy as np, talib
from datetime import datetime

conn = sqlite3.connect('signals.db')
cur  = conn.cursor()
cur.execute("PRAGMA table_info(signals)")
cols = [c[1] for c in cur.fetchall()]
cur.execute("SELECT * FROM signals WHERE status='PENDING' OR status IS NULL ORDER BY timestamp DESC")
rows = cur.fetchall()
conn.close()
signals = [dict(zip(cols, r)) for r in rows]

# Load only needed candle series
conn2 = sqlite3.connect('signals.db')
cur2  = conn2.cursor()
needed = list(set(f"{s['pair']}_{s['timeframe']}" for s in signals))
ph = ','.join(['?'] * len(needed))
cur2.execute(f"SELECT key, data FROM candle_cache WHERE key IN ({ph})", needed)
candle_store = {k: json.loads(d) for k, d in cur2.fetchall()}
conn2.close()

print(f"Verifying {len(signals)} pending signals...\n")

for s in signals:
    pair     = s['pair']
    tf       = s['timeframe']
    stype    = s['type']
    conf     = s['confidence']
    entry    = float(s['entry'])
    sl_v     = float(s['stop_loss'])
    tp_v     = float(s['take_profit'])
    fired_dt = datetime.fromtimestamp(s['timestamp']/1000).strftime('%m/%d %H:%M')

    try:
        ind     = json.loads(s['indicators']) if isinstance(s['indicators'], str) else (s['indicators'] or {})
        reasons = json.loads(s['reasons'])    if isinstance(s['reasons'], str)    else (s['reasons'] or [])
    except:
        ind = {}; reasons = []

    setup    = ind.get('setup_type', 'UNKNOWN')
    ml_score = ind.get('ml_score', '?')

    print(f"{'─'*62}")
    print(f"{stype} {pair} {tf} | conf={conf}% | {setup} | ML={ml_score} | {fired_dt}")
    print(f"Entry=${entry:.6g}  SL=${sl_v:.6g}  TP=${tp_v:.6g}")

    key     = f"{pair}_{tf}"
    candles = candle_store.get(key, [])
    if not candles:
        print(f"  NO CANDLE DATA — cannot verify")
        print(f"  Reason given: {reasons[0] if reasons else 'none'}")
        print()
        continue

    # Find trigger candle
    candle_time = s.get('candle_time', 0)
    idx = None
    for ci, c in enumerate(candles):
        if c['time'] == candle_time:
            idx = ci; break
    if idx is None:
        diffs = [(abs(c['time'] - candle_time), ci) for ci, c in enumerate(candles)]
        idx = min(diffs)[1]

    trigger = candles[idx]
    tdt     = datetime.fromtimestamp(trigger['time']).strftime('%m/%d %H:%M')
    slice_  = candles[:idx+1]

    if len(slice_) < 30:
        print(f"  Only {len(slice_)} candles — cannot verify")
        continue

    closes = np.array([c['close']  for c in slice_], dtype=np.float64)
    highs  = np.array([c['high']   for c in slice_], dtype=np.float64)
    lows   = np.array([c['low']    for c in slice_], dtype=np.float64)
    opens  = np.array([c['open']   for c in slice_], dtype=np.float64)
    vols   = np.array([c['volume'] for c in slice_], dtype=np.float64)

    i = len(slice_) - 1
    rsi_a   = talib.RSI(closes, 14)
    ema21_a = talib.EMA(closes, 21)
    ema50_a = talib.EMA(closes, 50)
    ema200_a= talib.EMA(closes, 200)
    e7_a    = talib.EMA(closes, 7)

    cur_rsi = float(rsi_a[i])    if not np.isnan(rsi_a[i])    else 0
    e21v    = float(ema21_a[i])  if not np.isnan(ema21_a[i])  else 0
    e50v    = float(ema50_a[i])  if not np.isnan(ema50_a[i])  else 0
    e200v   = float(ema200_a[i]) if not np.isnan(ema200_a[i]) else 0
    e7v     = float(e7_a[i])     if not np.isnan(e7_a[i])     else 0
    close   = closes[i]

    rsi_win    = [float(rsi_a[max(0,i-j)]) for j in range(1,4) if not np.isnan(rsi_a[max(0,i-j)])]
    rsi_min    = min(rsi_win) if rsi_win else cur_rsi
    bouncing   = rsi_min < cur_rsi

    ham  = talib.CDLHAMMER(opens,highs,lows,closes)[i]
    eng  = talib.CDLENGULFING(opens,highs,lows,closes)[i]
    mor  = talib.CDLMORNINGSTAR(opens,highs,lows,closes,penetration=0)[i]
    drag = talib.CDLDRAGONFLYDOJI(opens,highs,lows,closes)[i]
    tws  = talib.CDL3WHITESOLDIERS(opens,highs,lows,closes)[i]
    har  = talib.CDLHARAMI(opens,highs,lows,closes)[i]
    pier = talib.CDLPIERCING(opens,highs,lows,closes)[i]
    invh = talib.CDLINVERTEDHAMMER(opens,highs,lows,closes)[i]

    pats = []
    if ham!=0:  pats.append('Hammer')
    if eng>0:   pats.append('BullEngulf')
    if mor!=0:  pats.append('MorningStar')
    if drag!=0: pats.append('DragonDoji')
    if tws!=0:  pats.append('3WhiteSoldiers')
    if har>0:   pats.append('BullHarami')
    if pier!=0: pats.append('Piercing')
    if invh!=0: pats.append('InvHammer')

    vol_avg   = float(np.mean(vols[max(0,i-20):i])) if i >= 20 else float(vols[i])
    vol_ratio = vols[i] / vol_avg if vol_avg > 0 else 1

    full_bull = e7v > e21v > e50v
    full_bear = e7v < e21v < e50v

    rsi_ok  = 25 <= cur_rsi <= 45
    e200_ok = e200v == 0 or close >= e200v * 0.90
    vol_ok  = vol_ratio >= 0.9
    tf_ok   = tf in ('4h', '6h')
    not_bull= not full_bull

    all_ok  = rsi_ok and bouncing and bool(pats) and e200_ok and vol_ok and tf_ok and not_bull

    print(f"  Trigger: {tdt}  O={trigger['open']:.4g} H={trigger['high']:.4g} L={trigger['low']:.4g} C={trigger['close']:.4g}")
    print(f"  {'OK' if rsi_ok else 'FAIL'}  RSI={cur_rsi:.1f}  (need 25-45)")
    print(f"  {'OK' if bouncing else 'FAIL'}  RSI bouncing (min={rsi_min:.1f} -> cur={cur_rsi:.1f})")
    print(f"  {'OK' if pats else 'FAIL'}  Patterns: {pats if pats else 'NONE'}")
    stack_label = 'full bull' if full_bull else ('full bear' if full_bear else 'mixed')
    print(f"  {'FAIL (should block)' if full_bull else 'OK'}  EMA stack: {stack_label}  (e7={e7v:.4g} e21={e21v:.4g} e50={e50v:.4g})")
    print(f"  {'OK' if e200_ok else 'FAIL'}  EMA200 floor (close={close:.4g} e200={e200v:.4g})")
    print(f"  {'OK' if vol_ok else 'FAIL'}  Volume {vol_ratio:.2f}x avg")
    print(f"  {'OK' if tf_ok else 'FAIL'}  TF={tf}")

    if all_ok:
        print(f"  >>> VERDICT: CORRECTLY FIRED")
    else:
        failed = []
        if not rsi_ok:   failed.append(f"RSI {cur_rsi:.1f} outside 25-45")
        if not bouncing: failed.append("RSI still falling")
        if not pats:     failed.append("no bullish pattern")
        if not e200_ok:  failed.append("below 90% EMA200")
        if not vol_ok:   failed.append(f"vol {vol_ratio:.2f}x too low")
        if not tf_ok:    failed.append(f"wrong TF {tf}")
        if full_bull:    failed.append("full bull stack (should be blocked)")
        print(f"  >>> VERDICT: SUSPECT — {', '.join(failed)}")

    print(f"  Engine reason: {reasons[0] if reasons else 'none'}")
    print()
