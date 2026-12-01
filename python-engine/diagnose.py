import sqlite3, json, time, numpy as np, talib
from datetime import datetime
from collections import defaultdict

# ── 1. Signal history ─────────────────────────────────────────────────────────
conn = sqlite3.connect('signals.db')
cur  = conn.cursor()
cur.execute("SELECT pair, timeframe, type, confidence, tier, status, timestamp, indicators FROM signals ORDER BY timestamp ASC")
all_sigs = cur.fetchall()
conn.close()

print("=" * 65)
print("SIGNAL HISTORY — ALL TIME")
print("=" * 65)
print(f"Total signals ever fired: {len(all_sigs)}")
print()

by_month = defaultdict(list)
for s in all_sigs:
    m = datetime.fromtimestamp(s[6]/1000).strftime('%Y-%m')
    by_month[m].append(s)

for m, sigs in sorted(by_month.items()):
    wins    = sum(1 for s in sigs if s[5] in ('WIN','TP_HIT'))
    losses  = sum(1 for s in sigs if s[5] in ('LOSS','SL_HIT'))
    pending = sum(1 for s in sigs if s[5] in ('PENDING', None))
    invalid = sum(1 for s in sigs if s[5] == 'INVALID')
    strats  = set()
    for s in sigs:
        try:
            ind = json.loads(s[7]) if isinstance(s[7],str) else (s[7] or {})
            strats.add(ind.get('setup_type','?')[:25])
        except:
            pass
    print(f"  {m}: {len(sigs):>3} signals  W:{wins} L:{losses} P:{pending} INV:{invalid}")
    print(f"         strategies: {strats}")

print()

# ── 2. Load candle cache ──────────────────────────────────────────────────────
conn2 = sqlite3.connect('signals.db')
cur2  = conn2.cursor()
cur2.execute("SELECT key, data FROM candle_cache")
rows  = cur2.fetchall()
conn2.close()
candle_store = {k: json.loads(d) for k,d in rows}

btc4h = candle_store.get('BTCUSDT_4h', [])
btc1h = candle_store.get('BTCUSDT_1h', [])

if not btc4h:
    print("ERROR: No BTC 4h data in cache")
    exit()

cl4   = np.array([c['close'] for c in btc4h], dtype=np.float64)
h4    = np.array([c['high']  for c in btc4h], dtype=np.float64)
l4    = np.array([c['low']   for c in btc4h], dtype=np.float64)
rsi4  = talib.RSI(cl4, 14)
e21_4 = talib.EMA(cl4, 21)
e50_4 = talib.EMA(cl4, 50)
adx4  = talib.ADX(h4, l4, cl4, 14)
_, _, macd4 = talib.MACD(cl4, 12, 26, 9)
e20_4 = talib.EMA(cl4, 20)
i4    = len(btc4h)-1

btc_price = cl4[i4]
btc_rsi4  = float(rsi4[i4])
btc_e21   = float(e21_4[i4])
btc_e50   = float(e50_4[i4])
btc_adx   = float(adx4[i4])
btc_mh4   = float(macd4[i4]) if not np.isnan(macd4[i4]) else 0
slope4    = 0
if i4 >= 5 and not np.isnan(e20_4[i4-5]):
    slope4 = (float(e20_4[i4]) - float(e20_4[i4-5])) / float(e20_4[i4-5])

print("=" * 65)
print("CURRENT MARKET CONDITIONS")
print("=" * 65)
print(f"BTC price:    ${btc_price:,.2f}")
print(f"BTC 4h RSI:   {btc_rsi4:.1f}")
print(f"BTC 4h EMA21: ${btc_e21:,.2f}  price {'ABOVE' if btc_price > btc_e21 else 'BELOW'}")
print(f"BTC 4h EMA50: ${btc_e50:,.2f}")
print(f"BTC 4h ADX:   {btc_adx:.1f}  ({'TRENDING' if btc_adx > 20 else 'RANGING'})")
print(f"BTC 4h MACD:  {btc_mh4:+.2f}  ({'NEG' if btc_mh4 < 0 else 'POS'})")
print(f"BTC EMA20 slope (5-bar): {slope4*100:+.3f}%")
print()

# ── 3. EMA Bear Pullback gate scan ────────────────────────────────────────────
print("=" * 65)
print("STRATEGY 1: EMA Bear Pullback (4h/6h)")
print("Gates: price touches EMA21 from below + MACD<0 + RSI 42-58 + ADX>20 + EMA20 slope<-0.5%")
print("=" * 65)

gate_counts = defaultdict(int)
closest = []

for key, candles in candle_store.items():
    if not key.endswith('_4h'):
        continue
    pair = key.replace('_4h','')
    if len(candles) < 60:
        continue

    cl  = np.array([c['close'] for c in candles], dtype=np.float64)
    h   = np.array([c['high']  for c in candles], dtype=np.float64)
    l   = np.array([c['low']   for c in candles], dtype=np.float64)
    rsi = talib.RSI(cl, 14)
    e21 = talib.EMA(cl, 21)
    e20 = talib.EMA(cl, 20)
    adx = talib.ADX(h, l, cl, 14)
    _,_,mh = talib.MACD(cl, 12, 26, 9)
    i = len(candles)-1
    if any(np.isnan(v) for v in [rsi[i], e21[i], adx[i]]):
        continue
    if np.isnan(mh[i]):
        continue

    cur_rsi = float(rsi[i])
    cur_adx = float(adx[i])
    cur_mh  = float(mh[i])
    cur_e21 = float(e21[i])
    close   = cl[i]
    high    = h[i]

    sl = 0.0
    if i >= 5 and not np.isnan(e20[i-5]) and float(e20[i-5]) > 0:
        sl = (float(e20[i]) - float(e20[i-5])) / float(e20[i-5])

    g1 = high >= cur_e21*(1-0.015) and close < cur_e21   # touches EMA21
    g2 = 42 <= cur_rsi <= 58                               # RSI in zone
    g3 = cur_mh < 0                                        # MACD neg
    g4 = cur_adx > 20                                      # ADX trending
    g5 = sl < -0.005                                       # slope declining

    n_pass = sum([g1, g2, g3, g4, g5])
    gate_counts[n_pass] += 1

    if n_pass >= 3:
        fails = []
        if not g1: fails.append('no_EMA21_touch')
        if not g2: fails.append(f'RSI={cur_rsi:.0f}')
        if not g3: fails.append(f'MACD={cur_mh:+.2f}')
        if not g4: fails.append(f'ADX={cur_adx:.0f}')
        if not g5: fails.append(f'slope={sl*100:.3f}%')
        closest.append({'pair':pair, 'n':n_pass, 'fails':fails,
                        'rsi':cur_rsi, 'adx':cur_adx, 'mh':cur_mh, 'slope':sl*100})

closest.sort(key=lambda x: -x['n'])
print(f"Pairs passing ALL 5 gates: {gate_counts[5]}")
print(f"Pairs passing 4/5:         {gate_counts[4]}")
print(f"Pairs passing 3/5:         {gate_counts[3]}")
print()

if gate_counts[5] > 0:
    print("SHOULD HAVE FIRED — pairs passing all 5 gates:")
    for c in [x for x in closest if x['n']==5][:5]:
        print(f"  {c['pair']}: RSI={c['rsi']:.0f} ADX={c['adx']:.0f} MACD={c['mh']:+.2f} slope={c['slope']:.3f}%")
else:
    # What is ACTUALLY blocking — count which gate fails most
    fail_counts = defaultdict(int)
    for key, candles in candle_store.items():
        if not key.endswith('_4h'): continue
        if len(candles) < 60: continue
        cl  = np.array([c['close'] for c in candles], dtype=np.float64)
        h   = np.array([c['high']  for c in candles], dtype=np.float64)
        l   = np.array([c['low']   for c in candles], dtype=np.float64)
        rsi = talib.RSI(cl, 14)
        e21 = talib.EMA(cl, 21)
        e20 = talib.EMA(cl, 20)
        adx = talib.ADX(h, l, cl, 14)
        _,_,mh = talib.MACD(cl, 12, 26, 9)
        i = len(candles)-1
        if any(np.isnan(v) for v in [rsi[i], e21[i], adx[i]]): continue
        if np.isnan(mh[i]): continue
        cur_rsi=float(rsi[i]); cur_adx=float(adx[i]); cur_mh=float(mh[i])
        cur_e21=float(e21[i]); close=cl[i]; high=h[i]
        sl=0.0
        if i>=5 and not np.isnan(e20[i-5]) and float(e20[i-5])>0:
            sl=(float(e20[i])-float(e20[i-5]))/float(e20[i-5])
        if not (high >= cur_e21*(1-0.015) and close < cur_e21): fail_counts['No EMA21 touch'] += 1
        if not (42<=cur_rsi<=58):  fail_counts[f'RSI out of 42-58 (avg ~{cur_rsi:.0f})'] += 1
        if not (cur_mh < 0):       fail_counts['MACD positive'] += 1
        if not (cur_adx > 20):     fail_counts['ADX <= 20'] += 1
        if not (sl < -0.005):      fail_counts['EMA20 slope not declining'] += 1

    print("Gate failure breakdown (all 4h pairs):")
    for reason, count in sorted(fail_counts.items(), key=lambda x: -x[1]):
        pct = count / max(len([k for k in candle_store if k.endswith('_4h')]), 1) * 100
        print(f"  {count:>4} pairs ({pct:.0f}%) failing: {reason}")

print()

# ── 4. MTF Short gate scan ────────────────────────────────────────────────────
print("=" * 65)
print("STRATEGY 2: MTF Short (1h+4h filter)")
print("4h gate: price <EMA21 by 3%+ AND RSI<48 AND ADX>20 AND MACD<0")
print("=" * 65)

mtf_fail_counts = defaultdict(int)
mtf_pass_4h = 0

for key, candles in candle_store.items():
    if not key.endswith('_4h'): continue
    pair = key.replace('_4h','')
    if len(candles) < 60: continue
    cl4 = np.array([c['close'] for c in candles], dtype=np.float64)
    h4  = np.array([c['high']  for c in candles], dtype=np.float64)
    l4  = np.array([c['low']   for c in candles], dtype=np.float64)
    rsi4 = talib.RSI(cl4, 14)
    adx4 = talib.ADX(h4, l4, cl4, 14)
    e21_4= talib.EMA(cl4, 21)
    _,_,mh4 = talib.MACD(cl4, 12, 26, 9)
    i4 = len(candles)-1
    if any(np.isnan(v) for v in [rsi4[i4], adx4[i4], e21_4[i4]]): continue
    if np.isnan(mh4[i4]): continue

    r4 = float(rsi4[i4]); a4 = float(adx4[i4])
    e21v = float(e21_4[i4]); mh = float(mh4[i4]); cl = cl4[i4]

    g1 = cl < e21v * 0.97   # price >= 3% below EMA21
    g2 = r4 < 48
    g3 = a4 > 20
    g4 = mh < 0

    if not g1: mtf_fail_counts['Price not 3% below EMA21'] += 1
    if not g2: mtf_fail_counts[f'RSI >= 48 (avg ~{r4:.0f})'] += 1
    if not g3: mtf_fail_counts['ADX <= 20'] += 1
    if not g4: mtf_fail_counts['MACD positive'] += 1

    if g1 and g2 and g3 and g4:
        mtf_pass_4h += 1

print(f"Pairs passing 4h filter: {mtf_pass_4h}")
if mtf_pass_4h == 0:
    print("Gate failures (4h filter):")
    total_4h = len([k for k in candle_store if k.endswith('_4h')])
    for reason, count in sorted(mtf_fail_counts.items(), key=lambda x: -x[1]):
        pct = count / max(total_4h, 1) * 100
        print(f"  {count:>4} pairs ({pct:.0f}%) failing: {reason}")
print()

# ── 5. Pump Exhaustion gate scan ──────────────────────────────────────────────
print("=" * 65)
print("STRATEGY 3: Pump Exhaustion SHORT (4h)")
print("Gates: pump>=30% 24h + RSI>=65 during pump + red candle body>3% + prev green")
print("=" * 65)

pumped_pairs = []
for key, candles in candle_store.items():
    if not key.endswith('_4h'): continue
    pair = key.replace('_4h','')
    if len(candles) < 10: continue
    cl   = np.array([c['close'] for c in candles], dtype=np.float64)
    opn  = np.array([c['open']  for c in candles], dtype=np.float64)
    rsi  = talib.RSI(cl, 14)
    i    = len(candles)-1
    if i < 7: continue

    pump6 = (cl[i] - cl[i-6]) / cl[i-6] * 100 if cl[i-6] > 0 else 0
    if pump6 < 15:
        continue  # not even close

    cur_rsi   = float(rsi[i]) if not np.isnan(rsi[i]) else 0
    is_red    = cl[i] < opn[i]
    body_pct  = (opn[i] - cl[i]) / opn[i] * 100 if is_red and opn[i] > 0 else 0
    prev_green= cl[i-1] > opn[i-1] if i >= 1 else False

    # Check if RSI was >=65 during pump window
    peak_rsi = max(
        [float(rsi[max(0,i-j)]) for j in range(0,7) if not np.isnan(rsi[max(0,i-j)])],
        default=0
    )

    pumped_pairs.append({
        'pair': pair, 'pump': pump6, 'rsi': cur_rsi, 'peak_rsi': peak_rsi,
        'is_red': is_red, 'body': body_pct, 'prev_green': prev_green
    })

pumped_pairs.sort(key=lambda x: -x['pump'])
all_gates = [p for p in pumped_pairs if p['pump']>=30 and p['peak_rsi']>=65 and p['is_red'] and p['body']>=3 and p['prev_green']]

print(f"Pairs with 15%+ pump in 24h: {len(pumped_pairs)}")
print(f"Pairs meeting ALL gates:     {len(all_gates)}")
if pumped_pairs:
    print(f"\nAll pumped pairs and what blocks them:")
    for p in pumped_pairs[:12]:
        gates_ok = []
        gates_fail = []
        if p['pump'] >= 30:    gates_ok.append(f"pump={p['pump']:.0f}%")
        else:                  gates_fail.append(f"pump={p['pump']:.0f}%<30%")
        if p['peak_rsi'] >= 65: gates_ok.append(f"peak_RSI={p['peak_rsi']:.0f}")
        else:                  gates_fail.append(f"peak_RSI={p['peak_rsi']:.0f}<65")
        if p['is_red'] and p['body'] >= 3: gates_ok.append(f"red_body={p['body']:.1f}%")
        elif not p['is_red']:  gates_fail.append("candle_green")
        else:                  gates_fail.append(f"body={p['body']:.1f}%<3%")
        if p['prev_green']:    gates_ok.append("prev_green")
        else:                  gates_fail.append("prev_red")

        if gates_fail:
            print(f"  BLOCKED {p['pair']:<18} ok:[{','.join(gates_ok)}]  fail:[{','.join(gates_fail)}]")
        else:
            print(f"  FIRES   {p['pair']:<18} all gates passed!")

print()

# ── 6. ML scorer — is it blocking everything? ─────────────────────────────────
print("=" * 65)
print("ML SCORER STATUS")
print("=" * 65)
try:
    from ml_scorer import init_scorer, get_ml_stats, _model_trained
    stats = get_ml_stats()
    print(f"Model trained: {stats.get('trained', False)}")
    print(f"Training samples: {stats.get('samples', 0)}")
    print(f"Threshold: {stats.get('threshold', '?')}")
    print(f"OOB score: {stats.get('oob_score', '?')}")
except Exception as e:
    print(f"ML scorer error: {e}")

print()
print("=" * 65)
print("SUMMARY / ROOT CAUSE")
print("=" * 65)
