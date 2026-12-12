# Engine Hardening Review

**Commits reviewed:** `2206e0b` (feat: harden) + `40fa842` (fix: WS health checker reconnect)
**Files:** `python-engine/main.py`, `/etc/systemd/system/crypto-signal-engine.service`
**Verdict:** APPROVED

## Verification Evidence (from commit messages)

| Check | Result |
|---|---|
| python3 syntax check | exit 0 |
| curl /health pairs_monitored | 318 (≥ 50 required) |
| curl /health status | ok |
| systemctl is-active | active |
| journalctl ERROR lines | 0 |

---

## Change 1 — Bulletproof Startup

`_background_startup()` reads `candle_cache` from SQLite at Step 0 with no network call, sets `PAIRS` before any async task fires. `smart_bootstrap()` runs immediately in `_run_bootstrap()` task using the DB-loaded pairs. `_deferred_ema_screen()` runs concurrently and updates `PAIRS` once it completes — the EMA200 screen no longer blocks startup. **PASS.**

## Change 2 — Crash-Resilient Screener

- **50-pair floor:** `realtime_ema200_check` skips removal when `len(PAIRS) <= 50`. Confirmed at line 2693.
- **Mass-removal guard:** `periodic_pair_screening` checks `removal_pct > 0.30 and len(new_qualified) < 50`; fires when both are true. Guard blocks removal and schedules rescan. Confirmed at lines 2573–2619.
- **BTC crash mode (>8% 4h drop):** Inside the guard block, compares `btc_candles_4h[-1]['close']` vs `btc_candles_4h[-5]['close']`; sets `_btc_trend_cache` to BEAR when drop ≤ -8.0%. Confirmed at lines 2584–2601.
- **Removal cooldown dict:** `_pair_removal_time: Dict[str, float] = {}` declared at module level (line ~273); 8h cooldown enforced in `realtime_ema200_check`. **PASS.**

## Change 3 — Task Supervisor

`supervised_task(name, coro_fn, *args)` defined at line ~2727. Backoff sequence 5/15/30s, `CancelledError` propagates correctly. `_task_restart_log` tracks per-task restart timestamps; CRITICAL log fires when count > 10 in last 3600s. All four required tasks (`binance_websocket`, `check_outcomes`, `periodic_pair_screening`, `periodic_candle_cache_save`) plus `memory_pressure_guard` are wrapped. **PASS.**

## Change 4 — Memory Guard

`memory_pressure_guard()` defined at line 2454. Checks `resource.getrusage(RUSAGE_SELF).ru_maxrss * 1024` every 60s. Trims `candle_store` to 300 candles at >800MB, 200 candles at >850MB. Supervised via `supervised_task` at startup. **PASS.**

## Change 5 — BTC Trend Offline Fallback

Except block in `update_btc_trend()` falls back to `candle_store.get('BTCUSDT_4h', [])` when len ≥ 60, computes EMA20/EMA50 via talib, sets `_btc_trend_cache['bullish']` and extends TTL by setting `checked_at` to `time.time() - _BTC_TREND_TTL + 300` (re-check in 5 min, not immediate spin). Falls back gracefully when <60 candles are cached. **PASS.**

## Change 6 — WS Health Monitor

`_chunk_health_checker(ws_conn)` defined inside `_connect_chunk()`. Uses mutable list `last_msg_time = [time.time()]` for closure sharing. Checks every 5 minutes, stall threshold = 30 min. On stall: calls `await ws_conn.close()` to terminate the `async for` loop, forcing the outer exception handler's reconnect logic. `health_task` is cancelled in a `finally` block. The fix from commit `40fa842` correctly changes from `raise RuntimeError` (which would be silently dropped in a Task) to `ws_conn.close()`. **PASS.**

## Change 7 — systemd

`MemoryMax=850M` present. `RestartSec=10` present. `RestartSteps=3` and `RestartMaxDelaySec=60` provide progressive backoff. `WatchdogSec` omitted intentionally (no `sd_notify` integration; documented in comment). **PASS.**

---

## Notes (non-blocking)

- The mass-removal guard fires only when `removal_pct > 0.30 AND new_qualified < 50`. If >30% would be removed but ≥50 pairs remain, the removal proceeds normally. This is an intentional design constraint (large residual sets are safe); it does not break the floor guarantee.
- The DB path in `_background_startup` is hardcoded (`/media/adveeha/ad2/extention/python-engine/signals.db`) rather than using `Path(__file__).parent`. This is consistent with the `WorkingDirectory` in the service file and poses no functional problem in the current deployment.
