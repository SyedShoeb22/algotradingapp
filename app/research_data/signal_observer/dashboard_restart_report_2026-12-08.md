# Dashboard-Only Restart & API Verification Report â€” 8 December 2026

**Restart Timestamp:** `2026-12-08 09:44:33 IST` (`04:14:33 UTC`) â€” restart completed by `09:44:36 IST`  
**Project Directory:** `/home/ubuntu/nse_trading_app/app`  

---

## Final Required State (Verified)

- **Dashboard:** `RUNNING` (`nse-trading-app.service`, `MainPID=469641`, port `8000` responding)
- **Positional paper runner:** `UNCHANGED` (`algotrading-paper.service`, `MainPID=442824`, continuous since `Thu 2026-12-03 06:46:22 UTC`)
- **Intraday engine:** `STOPPED` (`running: false`, `position_protection_active: false`, `0` open positions)
- **Signal Observer:** `STOPPED / DISABLED` (`running: false`, `auto_start: false`, `NO_OBSERVER_PROC`)
- **Real broker orders:** `DISABLED`

---

## 1. Before & After Service PIDs

| Service | State Before | PID Before | State After | PID After | Action Taken |
|---|---|---|---|---|---|
| `nse-trading-app.service` | `active (running)` | `442795` | `active (running)` | `469641` | `sudo systemctl restart nse-trading-app.service` |
| `algotrading-paper.service` | `active (running)` | `442824` | `active (running)` | `442824` | **Untouched** (still running since `Dec 3 06:46:22 UTC`) |
| `nse-desk.service` | `inactive (dead)` | `0` | `inactive (dead)` | `0` | **Untouched** |
| `kross-paper-trading.service` | `inactive (dead)` | `0` | `inactive (dead)` | `0` | **Untouched** |
| Standalone Signal Observer | Not running | â€” | Not running | â€” | **Not started** (`DISABLED`, `auto_start=false`) |

---

## 2. API Endpoint Verification Results

| Endpoint / Check | HTTP Status | Verified Key Response Data |
|---|---|---|
| `GET /api/health` | `200` | `{"status":"ok","service":"nse-paper-trading-desk"}` |
| `GET /api/research/observer/status` | `200` | `observer_status="STOPPED (DISABLED)"`, `running=false`, `auto_start=false`, `approved_symbols_count=11` (strictly `APPROVED_CANDIDATE_UNIVERSE` `-EQ` stocks; `"TCS-EQ"` excluded), `feed.connected=true`, `feed.status="LIVE_CONNECTED"`, `feed.ws_lock_pid=442824`, `feed.tick_age_seconds=1.18`, `safety_guarantees.intraday_engine_coupled=false` |
| `GET /api/research/observer/signals` | `200` | `{"research_only":true,"count":0,"signals":[]}` |
| `GET /api/research/observer/metrics` | `200` | `{"date_ist":"2026-12-08","signals_detected_today":0,...,"research_only":true}` |
| `GET /api/research/observer/events` | `200` | `{"research_only":true,"count":1,"events":[{"id":1,"event_type":"OBSERVER_DEPLOYED",...}]}` |
| `GET /api/intraday/status` | `200` | `running=false`, `position_protection_active=false`, `mode="PAPER"`, `open_positions_count=0`, `trades_count_today=0` |
| `POST /api/research/observer/{start,stop}` | Not invoked | Not called per safety instructions; remains fail-closed (`SIGNAL_OBSERVER_ADMIN_TOKEN` unset) |

- **Read-Only GET Verification:** `signal_observer.db` remained completely unchanged after repeated API GET calls (`signal_observations=0`, `signal_tracking=0`, `observer_events=1`, `observer_state`: `status=DISABLED`, `auto_start=false`).

---

## 3. Frontend Route Result

- `GET http://127.0.0.1:8000/` -> `HTTP 200 OK` (serves `dist/index.html` referencing `assets/index-FBesKewZ.js`).
- `GET http://127.0.0.1:8000/assets/index-FBesKewZ.js` -> `HTTP 200 OK` (`691,527` bytes; verified contains `LIVE SIGNAL OBSERVER` and `/api/research/observer/status`).
- `journalctl -u nse-trading-app.service` confirmed live client-side browser requests after restart fetching `/`, `/assets/index-FBesKewZ.js`, `/api/research/observer/status`, `/api/research/observer/signals?limit=200`, `/api/research/observer/metrics`, and `/api/research/observer/events?limit=50` â€” all returning `200 OK`.
- **Route Deep-Link Note (Pre-existing Behavior, No Error in SPA Navigation):** Direct server-side HTTP `GET http://127.0.0.1:8000/observer` (like `GET http://127.0.0.1:8000/intraday`) returns `HTTP 404 Not Found` because `app/api/server.py` mounts `StaticFiles(..., html=True)` without an SPA catch-all fallback. The `/observer` route is accessed via client-side navigation from `/` (`Signal Observer` in the sidebar/nav). No code or config edits were made per restriction.

---

## 4. Observer Status, Intraday Engine, WebSocket Lock & Production DB Integrity

- **Signal Observer Status:** `STOPPED (DISABLED)`, `running: false`, `auto_start: false`, no background `signal_observer` process running.
- **Intraday Engine Status:** `STOPPED` (`running: false`, `position_protection_active: false`, `time_status: "ACTIVE_ENTRY"`, `current_time_ist: "2026-12-08 09:45:04 IST"`, `current_cash: 99262.82`, `open_positions_count: 0`, `trades_count_today: 0`).
- **WebSocket Lock Owner:** `/home/ubuntu/.algotrading_locks/angel_one_ws.lock` = `PID=442824` (owned continuously by `algotrading-paper.service`).
- **Production DB Integrity (`file:data/algo_trading.db?mode=ro`):**
  - `PRAGMA integrity_check`: `ok`
  - `paper_positions`: `6` rows intact (`TCS-EQ` 18 @ `4150.0`, `KROSS-EQ` 0 @ `272.35`, `SBIN-EQ` 24 @ `809.49`, `WAAREEINDO-EQ` 99 @ `201.33`, `ALEMBICLTD-EQ` 190 @ `104.93`, `ARIS-EQ` 106 @ `187.58`)
  - `paper_trades`: `12` rows
  - `intraday_positions`: `[('CLOSED', 7)]` (`0` OPEN)
  - `intraday_trades`: `20` rows.

---

## 5. Errors Observed

- No runtime errors in `nse-trading-app.service`, observer API endpoints, positional runner, or database integrity checks.
- Only pre-existing limitation noted above: direct HTTP GET to `/observer` (or `/intraday`) returns `404` because `StaticFiles` lacks an SPA fallback route; client-side navigation from `/` works normally (`200 OK` on all observer API requests).

