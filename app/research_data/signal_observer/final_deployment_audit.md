# Final Read-Only Deployment Audit â€” Isolated LIVE Signal Observer

**Audit Timestamp:** `2026-12-07 15:01:11 IST` (`09:31:11 UTC`)  
**Project Directory:** `/home/ubuntu/nse_trading_app/app`  
**Audit Verdict:** **ACTION REQUIRED BEFORE RESTART (8/10 checks PASS; Items #1 & #3 FAIL)**  

> **Summary Blocker:** The observer's `ReadOnlySqliteFeedProvider.get_approved_universe()` in `app/research/signal_observer/market_data.py` currently merges `dynamic_candidates` (`TCS-EQ`) on top of the 12-symbol `APPROVED_CANDIDATE_UNIVERSE`, which allows `TCS-EQ` to pass eligibility and generate accepted BUY observer signals. **No files or databases were modified during this read-only audit.**

---

## Audit Results (10-Point Verification)

### 1. Observer Approved Candidate List vs Exact 12-Symbol User-Approved Universe â€” **FAIL**
- **Exact 12-Symbol Base Universe (`APPROVED_CANDIDATE_UNIVERSE` in `app/core/candidates.py`):**
  1. `ETERNAL-EQ` (`token=5097`, `EQ`)
  2. `KWIL-EQ` (`token=760946`, `EQ`)
  3. `LLOYDSENGG-EQ` (`token=17801`, `EQ`)
  4. `ARVEE-BE` (`token=2820`, `BE` â€” Trade-for-Trade delivery-only, excluded from intraday signals)
  5. `ASTRAL-EQ` (`token=14418`, `EQ`)
  6. `KRBL-EQ` (`token=10577`, `EQ`)
  7. `TEGA-EQ` (`token=7105`, `EQ`)
  8. `WAAREEINDO-EQ` (`token=19955`, `EQ`)
  9. `KSOLVES-EQ` (`token=11060`, `EQ`)
  10. `ARIS-EQ` (`token=757614`, `EQ`)
  11. `ALEMBICLTD-EQ` (`token=79`, `EQ`)
  12. `PARKHOSPS-EQ` (`token=760351`, `EQ`)
  - Within these 12 base symbols: **`11` are intraday-eligible NSE Cash `-EQ` symbols** and **`ARVEE-BE` is excluded (`BE` series)**.
- **Current Observer Output (`ReadOnlySqliteFeedProvider.get_approved_universe()`):**
  - Returns **`13` total entries** (`12` eligible): all `11` eligible base `-EQ` symbols, `ARVEE-BE` (`eligible=False`), **PLUS `TCS-EQ` (`approved=True`, `series='EQ'`, `eligible=True`)** loaded from `dynamic_candidates` / `data/dynamic_candidates.json`.
  - **Delta:** `TCS-EQ` is an extra dynamically added symbol outside the 12-symbol base `APPROVED_CANDIDATE_UNIVERSE`.

---

### 2. Explanation of Why the Existing Collector Monitors 13 Symbols â€” **VERIFIED**
- `algotrading-paper.service` runs `python -u -m app.main run --candidates` (`app/paper/runner.py`), which fetches subscription tokens from `get_candidate_tokens()` -> `get_candidate_universe()` (`app/core/candidates.py:212-232`).
- `get_candidate_universe()` combines the **`12` base symbols** from `APPROVED_CANDIDATE_UNIVERSE` (including `ARVEE-BE` for positional/data collection) with **`dynamic_candidates`** (`algo_trading.db` table `dynamic_candidates` and fallback `data/dynamic_candidates.json`).
- On `2026-11-26 08:23:27.548160` UTC, `TCS-EQ` (`token=11536`, `exchange='NSE'`, `series='EQ'`, `approved=1`, `execution_enabled=1`, `collection_enabled=1`, `status='ACTIVE'`) was dynamically added (`paper_positions` also holds `18` qty of `TCS-EQ` opened `2026-11-19`). That makes `12 + 1 = 13` WebSocket subscriptions in the live collector (`[03:52:22] collector=up symbols=13`).

---

### 3. Verify `TCS-EQ` and Non-Approved Symbols Cannot Generate Accepted Observer Signals â€” **FAIL (for `TCS-EQ`)**
- **Unlisted symbols (e.g., `RELIANCE-EQ`, Nifty 50 constituents):** Properly rejected (`accepted=False`, `"Symbol '...' is not in the approved candidate universe."`).
- **`ARVEE-BE`:** Properly rejected (`accepted=False`, `"Trade-for-Trade (BE series) delivery-only; excluded from intraday signals."`).
- **`TCS-EQ` (FAIL):** Currently **NOT rejected** â€” `ReadOnlySqliteFeedProvider.get_approved_universe()` merges `dynamic_candidates` and `data/dynamic_candidates.json`, giving `TCS-EQ` `approved=True, execution_enabled=True, eligible=True`. Under qualifying bar/tick conditions, `evaluate_symbol_signal("TCS-EQ", ...)` generates an **accepted BUY signal** (confirmed by `tests/test_signal_observer.py::test_01_fresh_live_tick_accepted`, which used `TCS-EQ` and passed).
- **Required Fix Before Restart/Use:** Update `app/research/signal_observer/market_data.py` so `get_approved_universe()` reads **strictly from `APPROVED_CANDIDATE_UNIVERSE`** (removing `dynamic_candidates` table and `dynamic_candidates.json` merging) and update `tests/test_signal_observer.py` so `TCS-EQ` is explicitly tested as rejected while an approved base `-EQ` stock (e.g., `ETERNAL-EQ`) is tested as accepted.

---

### 4. `SIGNAL_OBSERVER_ADMIN_TOKEN` Configuration & Fail-Closed Behavior â€” **PASS**
- `.env` keys present (`cut -d= -f1 .env`): `ANGEL_API_KEY`, `ANGEL_CLIENT_CODE`, `ANGEL_PIN`, `ANGEL_TOTP_SECRET`, `KROSS_TOKEN`, `SBI_TOKEN`.
- **`SIGNAL_OBSERVER_ADMIN_TOKEN` is NOT configured** (`ENV_ADMIN_TOKEN_SET: False`; `nse-trading-app.service` `Environment=PYTHONUNBUFFERED=1`).
- `_require_observer_admin_auth()` in `app/research/signal_observer/api_routes.py` checks `os.getenv("SIGNAL_OBSERVER_ADMIN_TOKEN", "").strip()` and **fails closed with HTTP `503`** (`"Observer control endpoints are disabled (admin token not configured)."`) whenever unset, plus `401` on missing/malformed `Bearer` header and `403` on token mismatch (`hmac.compare_digest`).

---

### 5. API Authentication & Read-Only `GET` Guarantees â€” **PASS**
- Control endpoints (`POST /api/research/observer/start`, `POST /api/research/observer/stop`) are guarded by `dependencies=[Depends(_require_observer_admin_auth)]`. No unauthenticated public control routes were added.
- Read-only `GET` endpoints (`/api/research/observer/status`, `/signals`, `/metrics`, `/events`):
  - `GET /status` calls `build_observer_status()` -> reads `observer.pid`, `signal_observer.db` via `?mode=ro`, and `algo_trading.db` via `?mode=ro`. It never spawns processes, never writes to any DB, and never touches `intraday_engine`.
  - `GET /signals`, `/metrics`, `/events` call `ObserverStorage` query methods opening `signal_observer.db` via `?mode=ro`.
- Confirmed current live port `8000` (`curl -i -s http://127.0.0.1:8000/api/research/observer/status`) returns `HTTP/1.1 404 Not Found` because `nse-trading-app.service` has not been restarted yet.

---

### 6. Observer Auto-Start Disabled â€” **PASS**
- `app/research_data/signal_observer/signal_observer.db` (`observer_state`): `{'status': 'DISABLED', 'auto_start': 'false', 'initialized_at_ist': '2026-12-07T09:22:55.437474+05:30'}`.
- `signal_observations` row count: `0`; `observer_events`: `1` row (`OBSERVER_DEPLOYED`).
- Running processes (`ps aux | grep signal_observer`): none (`NO_OBSERVER_PROC`); no `observer.pid` exists; no systemd auto-start unit installed or enabled.

---

### 7. Intraday Engine Remains `STOPPED` â€” **PASS**
- `GET http://127.0.0.1:8000/api/intraday/status` at `2026-12-07 15:01:52 IST`:
  - `running: false`
  - `position_protection_active: false`
  - `mode: "PAPER"`
  - `open_positions_count: 0`
  - `trades_count_today: 0`
  - `current_cash: 99262.82`

---

### 8. Positional Runner PID & WebSocket Lock Owner Unchanged â€” **PASS**
- `algotrading-paper.service`: `ActiveState=active`, `SubState=running`, `MainPID=442824` (continuous uptime since `Thu 2026-12-03 06:46:22 UTC`).
- `/home/ubuntu/.algotrading_locks/angel_one_ws.lock`: `PID=442824` (`-rw------- ubuntu:ubuntu`).
- `nse-trading-app.service`: `ActiveState=active`, `MainPID=442795`.
- `nse-desk.service` & `kross-paper-trading.service`: `inactive (dead)`.

---

### 9. Production Database Unchanged & `integrity_check` Passes â€” **PASS**
- `PRAGMA integrity_check` on `file:data/algo_trading.db?mode=ro`: **`ok`**.
- **Control / Trading Tables (Unchanged):**
  - `paper_positions`: `6` rows (`TCS-EQ` 18 @ `4150.0`, `KROSS-EQ` 0 @ `272.35`, `SBIN-EQ` 24 @ `809.49`, `WAAREEINDO-EQ` 99 @ `201.33`, `ALEMBICLTD-EQ` 190 @ `104.93`, `ARIS-EQ` 106 @ `187.58`)
  - `paper_trades`: `12`, `paper_accounts`: `15`, `watchlist_symbols`: `2`, `dynamic_candidates`: `1`
  - `intraday_positions`: `7 CLOSED` (`0 OPEN`), `intraday_trades`: `20`, `intraday_processed_candles`: `142`, `intraday_accounts`: `1`, `intraday_daily_metrics`: `2`, `intraday_engine_events`: `34`
- **Live Collector Tables (Normal market-hours ingestion only):**
  - `market_ticks`: `744,759`, `candles`: `69,538`, `paper_processed_candles`: `8,715`, `system_events`: `1,006,309`.

---

### 10. Frontend Build Artifacts Ready â€” **PASS**
- `dist/` rebuilt at `Dec 7 03:45 UTC` (`09:15 IST`):
  - `dist/index.html` (`1.3K`)
  - `dist/assets/index-FBesKewZ.js` (`676K` â€” verified contains `"LIVE SIGNAL OBSERVER"` and `/api/research/observer/*`)
  - `dist/assets/index-C-NWmB4X.css` (`89K`)
  - `dist/manifest.webmanifest` (`564B`), `dist/sw.js` (`1.3K`), `dist/workbox-c7361643.js` (`16K`), `dist/registerSW.js` (`136B`).

---

## Restart Status & Operator Commands (Blocked Pending `TCS-EQ` Fix + Authorization)

Because **Items #1 and #3 failed audit** (`TCS-EQ` is currently treated as eligible in `app/research/signal_observer/market_data.py`), **resolve that discrepancy first before restarting `nse-trading-app.service` or enabling the observer**.

### Command to Restart ONLY `nse-trading-app.service` (Once Blocker Resolved & Explicitly Authorized)
```bash
sudo systemctl restart nse-trading-app.service
```

### Expected Impact of `sudo systemctl restart nse-trading-app.service`
1. **Dashboard API & UI Reload (~1â€“2 seconds HTTP downtime on port `8000`):** Uvicorn reloads `app/api/server.py`, activating `GET /api/research/observer/{status,signals,metrics,events}` and serving the rebuilt `/observer` UI cleanly alongside existing pages.
2. **Positional Runner (`algotrading-paper.service`, `PID 442824`):** **Zero impact** â€” remains running continuously in its own systemd service, preserving WebSocket ownership (`angel_one_ws.lock` = `PID=442824`) and live tick/candle collection without interruption.
3. **Intraday Engine:** Reinitializes **STOPPED** (`running: false`, `position_protection_active: false`); does not open paper positions or place broker orders.
4. **Remote Observer Control Endpoints (`POST /api/research/observer/{start,stop}`):** Remain **disabled (HTTP `503` fail-closed)** because `SIGNAL_OBSERVER_ADMIN_TOKEN` is unset.
5. **Standalone Observer Process:** Remains **STOPPED / DISABLED** (`auto_start: false`).

