# Pine Script Strategy Backtest Results

Generated: 2026-12-18 06:11 UTC

## Deployment Criteria
- WR ≥ 55%
- Total R > 0
- Resolved signals ≥ 15
- Expected R per signal ≥ +0.2R


## Strategy: ORDER_BLOCK
- Signals total:  58
- Resolved:       49  (wins 19, losses 30, open 9)
- Win Rate:       38.8%
- Total R:        +13.70R
- Avg R (wins):   2.30R
- Expected R:     +0.280R per signal

**Deployment criteria: ❌ FAIL**
  Failing: WR 38.8% < 55%

### Per-pair breakdown
| Pair | Resolved | Wins | WR% | Total R |
|------|----------|------|-----|---------|
| BTCUSDT | 15 | 4 | 26.7% | -1.80R |
| ETHUSDT | 10 | 4 | 40.0% | +3.20R |
| SOLUSDT | 8 | 5 | 62.5% | +8.50R |
| XAUUSDT | 16 | 6 | 37.5% | +3.80R |

### Best signals
- 2026-11-04 16:00 | BTCUSDT 4h SHORT | OB_SHORT | conf=52% | R=+2.30
- 2026-11-28 08:00 | BTCUSDT 4h SHORT | OB_SHORT | conf=28% | R=+2.30
- 2026-11-30 08:00 | BTCUSDT 4h SHORT | OB_SHORT | conf=28% | R=+2.30

### Worst signals
- 2026-11-04 04:00 | XAUUSDT 4h LONG | OB_LONG | conf=38% | R=-1.00
- 2026-11-12 00:00 | XAUUSDT 4h LONG | OB_LONG | conf=48% | R=-1.00
- 2026-12-03 08:00 | XAUUSDT 4h LONG | OB_LONG | conf=26% | R=-1.00


## Strategy: VOLUME_PRESSURE
- Signals total:  54
- Resolved:       54  (wins 19, losses 35, open 0)
- Win Rate:       35.2%
- Total R:        +3.00R
- Avg R (wins):   2.00R
- Expected R:     +0.056R per signal

**Deployment criteria: ❌ FAIL**
  Failing: WR 35.2% < 55%; Expected R +0.056 < 0.2

### Per-pair breakdown
| Pair | Resolved | Wins | WR% | Total R |
|------|----------|------|-----|---------|
| BNBUSDT | 11 | 4 | 36.4% | +1.00R |
| BTCUSDT | 11 | 4 | 36.4% | +1.00R |
| ETHUSDT | 11 | 5 | 45.5% | +4.00R |
| SOLUSDT | 11 | 4 | 36.4% | +1.00R |
| XRPUSDT | 10 | 2 | 20.0% | -4.00R |

### Best signals
- 2026-12-13 15:15 | BTCUSDT 15m SHORT | VP_BUY_EXHAUST_SELL | conf=90% | R=+2.00
- 2026-12-17 14:30 | BTCUSDT 15m LONG | VP_SELL_EXHAUST_BUY | conf=85% | R=+2.00
- 2026-12-14 12:15 | ETHUSDT 15m LONG | VP_SELL_EXHAUST_BUY | conf=70% | R=+2.00

### Worst signals
- 2026-12-07 10:00 | XRPUSDT 1h SHORT | VP_BUY_EXHAUST_SELL | conf=75% | R=-1.00
- 2026-12-09 11:00 | XRPUSDT 1h SHORT | VP_BUY_EXHAUST_SELL | conf=75% | R=-1.00
- 2026-12-17 09:00 | XRPUSDT 1h SHORT | VP_BUY_EXHAUST_SELL | conf=80% | R=-1.00