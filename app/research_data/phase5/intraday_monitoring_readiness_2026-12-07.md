# Intraday Safety Review & Monitoring-Only Readiness — 7 December 2026

**Inspection Window:** `2026-12-07 08:54:45 IST` to `2026-12-07 09:00:39 IST` (`03:24:45` to `03:30:39 UTC`)  
**Project Root:** `/home/ubuntu/nse_trading_app/app`  
**Overall Authorization Outcome:** **Intraday Engine LEFT STOPPED (`running: false`)** — Stage 1 read-only safety checks passed cleanly, but Stage 2 established that the **existing application does NOT natively support LIVE signal monitoring without activating automated paper execution and production SQLite writes**.

---

## 1. Service & Process Status

| Component | State | PID | Start / Uptime | Command | Notes |
|---|---|---|---|---|---|
| `nse-trading-app.service` | `active (running)` | `442795` | Since `2026-12-03 06:45:57 UTC` | `/home/ubuntu/nse_trading_app/.venv/bin/python -m app.main dashboard --host 0.0.0.0 --port 8000` | Dashboard & REST API; does not open a WebSocket. |
| `algotrading-paper.service` | `active (running)` | `442824` | Since `2026-12-03 06:46:22 UTC` | `/home/ubuntu/nse_trading_app/.venv/bin/python -u -m app.main run --candidates` | Positional candidate paper runner + single Angel One WS collector (`13` symbols). |
| `nse-desk.service` | `inactive (dead)` | — | — | — | Stopped / unused. |
| `kross-paper-trading.service` | `inactive (dead)` | — | — | — | Stopped / unused. |
| Intraday Engine (`GET /api/intraday/status`) | `STOPPED` (`running: false`) | In-process (`442795`) | `uptime_seconds: 0.0` | Managed via `/api/intraday/start` & `/api/intraday/stop` | `position_protection_active: false`, `time_status: "ENTRY_CLOSED"` (pre-09:30 IST). |

- **Python Process Audit (`ps aux`):** Only `442795` (`dashboard`), `442824` (`run --candidates`), and two unrelated OS/root system processes (`674`, `790`) were running. Zero duplicate collector or standalone intraday processes detected.
- **Disk Usage:** `/dev/root` `15G` total, `9.6G` used, `4.9G` available (`67%` used).

---

## 2. Angel One WebSocket Lock Ownership

- **Lock Path:** `/home/ubuntu/.algotrading_locks/angel_one_ws.lock`
- **Permissions / Owner:** `-rw-------` (`0600`), `ubuntu:ubuntu`, timestamp `Dec 3 06:46`
- **Recorded Owner:** `PID=442824` -> matches active `algotrading-paper.service` (`run --candidates`)
- **Mutual Exclusion Verification:** `app/broker/ws_lock.py` enforces kernel-level `fcntl.flock(..., LOCK_EX | LOCK_NB)`. `IntradayPaperEngine` (`app/intraday/engine.py`) does not instantiate a collector or acquire the WebSocket lock; it consumes ticks/candles from SQLite written by PID `442824`. Lock was inspected read-only and never modified, deleted, or contested.

---

## 3. Angel One LIVE Authentication & Data Freshness

- **Credentials:** `angel_credentials_configured()` returned `True` (all four `.env` keys configured; values not inspected).
- **WebSocket Session Health (`system_events` & `journalctl`):**
  - Last reconnect succeeded cleanly at `2026-12-07 02:03:24 UTC` (`07:33:24 IST`): `"Connecting to Angel One (13 symbols)"` -> `"WebSocket opened; subscribing to 13 tokens"`.
  - `algotrading-paper.service` heartbeats (`[03:26:37]` UTC): `collector=up symbols=13 ticks=182481`.
  - `GET /api/status` at `09:00:19 IST`: `mode: "LIVE"`, `running: true`, `collector.type: "live"`, `collector.connected: true`, `collector.status: "LIVE_CONNECTED"`, `ticks_received: 632225`, `ticks_written: 632225`.
- **Pre-Market vs Pre-Open Tick Freshness (`data/algo_trading.db`, read-only):**
  - **Before `09:00 IST` (`00:10–03:29 UTC`):** Only `3/13` symbols (`TCS-EQ`, `ETERNAL-EQ`, `ASTRAL-EQ`) emitted continuous ticks (~`1434–1473` rows, static prices, `26` 5-minute candles built through `03:25 UTC`), while the remaining `10` symbols stopped ticking around `02:30 UTC` (`08:00 IST`), generating `WARN paper: skipped stale candle 2026-12-07 02:30:00 (age 59.1 min)` in `system_events`.
  - **At `09:00 IST` NSE Pre-Open (`03:30:07–03:30:39 UTC`):** **All `13/13` candidate symbols** received live ticks (`ALEMBICLTD-EQ`, `ARIS-EQ`, `ARVEE-BE`, `ASTRAL-EQ`, `ETERNAL-EQ`, `KRBL-EQ`, `KSOLVES-EQ`, `KWIL-EQ`, `LLOYDSENGG-EQ`, `PARKHOSPS-EQ`, `TCS-EQ`, `TEGA-EQ`, `WAAREEINDO-EQ`).
  - **Legacy Watchlist Note:** `watchlist_symbols` entries `KROSS-EQ` and `SBIN-EQ` are not in the 13-symbol `--candidates` subscription and show `last_price: null` / `last_candle_age_min: 8251.6` in `/api/status`.

---

## 4. Execution-Mode, Broker-Order Protection & Database Integrity

- **Real Broker Order Protection:** A full-repository search across `app/` for `placeOrder`, `modifyOrder`, `cancelOrder`, `place_order`, and `cancel_order` returned **0 matches**. `app/broker/angel_one.py` implements session/profile/feed authentication only (`generateSession`, `getfeedToken`, `getProfile`). Broker order placement does not exist anywhere in the codebase.
- **Service Execution Modes:**
  - `algotrading-paper.service`: `mode="LIVE"` market data + paper-only positional execution (`app/paper/engine.py`, `use_candidates=True`, `simulate=False`).
  - `nse-trading-app.service` Intraday Engine: `mode="PAPER"`, STOPPED (`running: false`). Simulation/demo mode is disabled (`not started`).
- **Database Integrity (`file:data/algo_trading.db?mode=ro`):**
  - `PRAGMA quick_check` -> `ok`
  - `PRAGMA integrity_check` -> `ok`
- **Existing Positional State (`paper_positions`, preserved untouched):**
  - `TCS-EQ`: `18` qty @ `4150.0` (LTP `2546.0`, unrealized PnL `-28872.0`)
  - `SBIN-EQ`: `24` qty @ `809.49` (LTP `1143.45`, unrealized PnL `+8015.04`)
  - `WAAREEINDO-EQ`: `99` qty @ `201.33` (LTP `196.19`, unrealized PnL `-508.86`)
  - `ALEMBICLTD-EQ`: `190` qty @ `104.93` (LTP `105.11`, unrealized PnL `+34.20`)
  - `ARIS-EQ`: `106` qty @ `187.58` (LTP `202.25`, unrealized PnL `+1555.02`)
  - `KROSS-EQ`: `0` qty (closed, unrealized PnL `0.0`)
  - `paper_trades`: `12` historical trades (`MAX(id)=12`).
- **Intraday State (preserved untouched):**
  - `intraday_positions`: `0 OPEN`, `7 CLOSED` (last activity `2026-12-01`).
  - `intraday_trades`: `20` historical trades (`MAX(id)=20`).
  - `intraday_accounts` (`INTRADAY_DEFAULT`): `initial_capital=100000.0`, `current_cash=99262.82`, `allocated_margin=0.0`, `cumulative_net_realized_pnl=-737.18`, `trades_count_today=0`, `circuit_breaker_tripped=false`.
  - `intraday_processed_candles`: `142` rows (latest `2026-12-01 06:10:00`).

---

## 5. Stage 2 — Monitoring-Only Capability Assessment

**Verdict: NOT SUPPORTED natively by the existing application -> Intraday Engine LEFT STOPPED.**

1. **`IntradayPaperEngine` (`app/intraday/engine.py`) has no monitoring-only / dry-run mode:**
   - Calling `start()` (`POST /api/intraday/start`) unconditionally runs `_run_loop()` -> `_evaluate_cycle()`, which writes `IntradayProcessedCandle` rows and `intraday_engine_events` to `algo_trading.db` and calls `open_intraday_position(db, ...)` whenever a `BUY` signal triggers, immediately creating simulated/paper positions and modifying `intraday_accounts` cash/margin.
   - No flag, config parameter, or API option exists to run signal monitoring without execution and production DB writes.
2. **`GET /api/intraday/scanner` (`app/api/server.py`) cannot act as a live continuous monitor while stopped:**
   - The endpoint checks `intraday_engine._latest_evaluations.get(sym)` and only evaluates once if empty, caching that snapshot in memory indefinitely while the engine is stopped.
   - Live verification showed repeated calls at `03:25 UTC` and `03:30 UTC` returned frozen stale evaluations (`tick_status: "STALE"`, `tick_age: 47283.19s` for `ETERNAL-EQ`) even after fresh `09:00 IST` WebSocket ticks had arrived in `market_ticks`. It also does not persist timestamped signal/hypothetical trade logs to an isolated research file and omits `df_1min`.

Per the operating constraint (*"If monitoring-only operation cannot be guaranteed, leave the engine stopped"*), no monitoring loop was started and `intraday_engine` remains `running: false`.

---

## 6. Unresolved Blockers

1. **Strategy Unprofitability (Primary):** Phase 5 (`B0_Phase2_Baseline`) is classified **NOT PROFITABLE** after exact Indian intraday transaction costs and slippage; Phase 3 variants `C1`–`C7` were previously evaluated on overlapping dates and remain unvalidated on untouched forward data.
2. **Missing Native Monitoring-Only Mode:** `app/intraday/engine.py` couples live evaluation, SQLite writes, and paper order creation without a `monitor_only` / `dry_run` isolation switch.
3. **Stale Cache in `/api/intraday/scanner`:** While `intraday_engine` is stopped, `_latest_evaluations` is never invalidated/recomputed, returning stale previous-session metrics.
4. **Pre-Market Session Reporting / Read-Endpoint Side Effects:**
   - `GET /api/status` sets `"market_session": "OPEN"` based solely on ticks within 5 minutes (reporting `"OPEN"` even pre-market at `08:56 IST`).
   - `GET /api/intraday/status` invokes `get_or_create_intraday_account(db)`, writing a daily reset event/row into `intraday_engine_events` (`id=34` at `2026-12-07T03:01:50 UTC`) even when the engine is stopped.
5. **Pre-Continuous-Market Timing & Eligibility:** Checks concluded during NSE pre-open (`09:00 IST`, before `09:15 IST` continuous trading and `09:30 IST` intraday entry window); only `12/13` candidates are intraday-eligible (`ARVEE-BE` is excluded under Trade-for-Trade rules).
6. **External HTTP Exposure Notice:** `nse-trading-app.service` binds `0.0.0.0:8000` with unauthenticated control endpoints (`/api/intraday/start`, `/api/intraday/stop`, `/api/intraday/squareoff`) and public scan traffic visible in `journalctl` (`nse-trading-app.service`).

---

## 7. Exact Commands / API Operations for Future Action (DO NOT RUN WITHOUT APPROVAL)

### Option A — Future Isolated Research-Only Signal Monitoring (Recommended Next Step if Approved)
Because the built-in app lacks a safe monitoring-only mode, if the user wants forward signal & hypothetical trade logging during `2026-12-07`+ without touching `algo_trading.db`:
- Implement and run a standalone read-only observer script under `app/research/` reading `file:data/algo_trading.db?mode=ro` (`uri=True`) via `evaluate_intraday_signal(..., db=...)` and writing outputs solely under `research_data/phase5/` (no `IntradayPaperEngine` start, no DB writes).

### Option B — Exact Operations Required for a Later Intraday Paper Restart (Only After Explicit User Approval)
1. **Confirm Collector & Session Health (`09:15–09:30 IST`):**
   ```bash
   systemctl is-active nse-trading-app.service algotrading-paper.service
   curl -s http://127.0.0.1:8000/api/status | python3 -m json.tool
   curl -s http://127.0.0.1:8000/api/intraday/status | python3 -m json.tool
   ```
   Verify `collector.connected == true`, `status == "LIVE_CONNECTED"`, and all `12` eligible `-EQ` symbols show fresh `09:15+ IST` ticks.
2. **Start Intraday Paper Engine (Authorized Restart Only):**
   ```bash
   curl -s -X POST http://127.0.0.1:8000/api/intraday/start | python3 -m json.tool
   ```
3. **Verify Active Intraday Engine State:**
   ```bash
   curl -s http://127.0.0.1:8000/api/intraday/status | python3 -m json.tool
   ```
   Confirm `"running": true`, `"mode": "PAPER"`, and `"position_protection_active": true`.
4. **Square-Off / Stop Controls (If Needed Later):**
   ```bash
   curl -s -X POST http://127.0.0.1:8000/api/intraday/squareoff | python3 -m json.tool
   curl -s -X POST http://127.0.0.1:8000/api/intraday/stop | python3 -m json.tool
   ```
