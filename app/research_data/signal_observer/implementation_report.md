# Isolated LIVE Signal Observer â€” Implementation & Verification Report

**Date:** 7 December 2026 (`Asia/Kolkata`)  
**Project Directory:** `/home/ubuntu/nse_trading_app/app`  
**Research Module:** `app/research/signal_observer/`  
**Research Database:** `app/research_data/signal_observer/signal_observer.db`  

---

## Mandatory Safety States (Verified)

- **Intraday engine:** STOPPED
- **Real broker orders:** DISABLED
- **PAPER execution:** NOT USED BY OBSERVER
- **Production trading database:** UNMODIFIED
- **Positional runner:** UNMODIFIED
- **Existing WebSocket connection:** REUSED
- **Observer auto-start:** DISABLED

---

## 1. Files Created & Modified

### Created
- `app/research/signal_observer/__init__.py` â€” Package exports (`SignalObserver`).
- `app/research/signal_observer/config.py` â€” Paths (`PROD_DB_PATH`, `OBSERVER_DB_PATH`, `WS_LOCK_PATH`), `IST` timezone, baseline signal thresholds, and `SIGNAL_OBSERVER_ADMIN_TOKEN` constant.
- `app/research/signal_observer/models.py` â€” Dataclasses (`CandidateInfo`, `FeedHealthStatus`, `SignalEvaluationResult`, `SignalTrackingSnapshot`, `ObserverEventRecord`).
- `app/research/signal_observer/storage.py` â€” Transactional WAL-mode SQLite store for `signal_observer.db` (`signal_observations`, `signal_tracking`, `observer_events`, `observer_state`), with `uq_signal_obs_sym_candle_type (symbol, candle_timestamp, signal_type)` duplicate guard.
- `app/research/signal_observer/market_data.py` â€” `ReadOnlySqliteFeedProvider` consuming `data/algo_trading.db` strictly via SQLite URI `?mode=ro` (`uri=True`) and reading `/home/ubuntu/.algotrading_locks/angel_one_ws.lock` read-only.
- `app/research/signal_observer/signal_evaluator.py` â€” Baseline strategy evaluator reproducing EMA20/EMA50, MACD(12,26,9), RSI14, Session VWAP (`09:15 IST`), volume/activity confirmation, 1m EMA9 timing (`_check_1min_timing`), CLV + tick flow Buying/Selling Pressure Proxy, SL/Target sizing, Rs 250 loss cap, and `>= 1:2.5` net R:R validation.
- `app/research/signal_observer/tracking.py` â€” `ForwardSignalTracker` tracking MFE, MAE, chronological `TARGET_HIT` vs `SL_HIT` vs conservative `AMBIGUOUS` same-candle outcomes, `SESSION_ENDED` at `15:15 IST`, and restart state recovery.
- `app/research/signal_observer/observer.py` â€” Standalone `SignalObserver` loop, PID management, signal handlers, and CLI (`--once`).
- `app/research/signal_observer/api_routes.py` â€” FastAPI router (`/api/research/observer/*`) with read-only GET endpoints and fail-closed Bearer-authenticated POST controls.
- `src/pages/SignalObserver.tsx` â€” Dedicated research UI page (`LIVE SIGNAL OBSERVER â€” RESEARCH ONLY`).
- `tests/test_signal_observer.py` â€” 16 isolated unit & integration tests covering all 18+ safety, tracking, and API requirements.
- `app/research_data/signal_observer/architecture_review.md` â€” Phase 1 inspection findings.
- `app/research_data/signal_observer/signal_observer.db` â€” Initialized empty research database (`status=DISABLED`, `auto_start=false`) plus initial backup `app/research_data/signal_observer/backups/signal_observer_initial_2026-12-07.db`.
- `app/research_data/signal_observer/implementation_report.md` â€” This report on the VM.

### Modified
- `app/api/server.py` â€” Registered `signal_observer_router` immediately before the static frontend mount (no existing trading/intraday endpoints altered).
- `src/App.tsx` â€” Added `/observer` route rendering `SignalObserver`.
- `src/components/AppLayout.tsx` â€” Added `Signal Observer` navigation link (`grid-cols-8` mobile bar).
- `src/lib/types.ts` â€” Added TypeScript interfaces for observer API responses.
- `src/lib/api.ts` â€” Added read-only `fetchObserver{Status,Signals,Metrics,Events}` helpers.
- `dist/*` â€” Rebuilt production React bundle via `npm run build` (`tsc -b && vite build`).

---

## 2. Architecture, WebSocket Reuse & Production Isolation

1. **WebSocket Connection Reuse:**
   - `algotrading-paper.service` (`PID 442824`) owns `/home/ubuntu/.algotrading_locks/angel_one_ws.lock` (`PID=442824`) and maintains the sole Angel One `SmartWebSocketV2` feed for the `13` candidate tokens (`SUBSCRIPTION_MODE_LTP`).
   - `app/research/signal_observer/` never imports `SmartApi`, never opens a WebSocket, and never touches the lock file; `ReadOnlySqliteFeedProvider.get_feed_health()` inspects the lock text read-only and verifies tick recency in `market_ticks`.
2. **Production DB Isolation (`algo_trading.db`):**
   - Production `algo_trading.db` (`PRAGMA integrity_check` = `ok`) is opened **exclusively via SQLite URI `file:<path>?mode=ro` (`uri=True`)**, avoiding `app.core.database.SessionLocal` completely.
   - All observer writes go strictly to `app/research_data/signal_observer/signal_observer.db` (SQLite WAL mode).
   - `IntradayPaperEngine` is never imported, started, or invoked; `/api/intraday/start` is never called.
3. **Baseline Parity & 1-Minute Timing Discovery:**
   - During testing we discovered `app/intraday/strategy.py:304` contains a pre-existing `NameError` (`df_1m` instead of `df_1min`) when `>= 5` 1m bars exist. Leaving production `app/intraday/strategy.py` untouched per safety rules, `signal_evaluator.py` implements `_check_1min_timing(df_1min)` cleanly with identical EMA9 confirmation logic.
4. **Approved Candidate Universe:**
   - Uses `APPROVED_CANDIDATE_UNIVERSE` + existing dynamic candidates (`TCS-EQ`): `12` eligible NSE Cash `-EQ` symbols (`ALEMBICLTD-EQ`, `ARIS-EQ`, `ASTRAL-EQ`, `ETERNAL-EQ`, `KRBL-EQ`, `KSOLVES-EQ`, `KWIL-EQ`, `LLOYDSENGG-EQ`, `PARKHOSPS-EQ`, `TCS-EQ`, `TEGA-EQ`, `WAAREEINDO-EQ`). Trade-for-Trade `ARVEE-BE` and Nifty 50 / unapproved symbols are rejected.

---

## 3. API Endpoints & Security Considerations

| Endpoint | Method | Auth | Behaviour |
|---|---|---|---|
| `/api/research/observer/status` | `GET` | Read-only public (matches dashboard API) | Returns observer status, feed freshness (`LIVE_CONNECTED`), WS lock PID, `12` approved symbols, and safety flags. |
| `/api/research/observer/signals` | `GET` | Read-only public | Queries `signal_observer.db` (`?mode=ro`) for recorded signals + latest tracking outcome. |
| `/api/research/observer/metrics` | `GET` | Read-only public | Returns today/cumulative counts, hit %, AMBIGUOUS count, avg MFE/MAE, rejection breakdown, and hypothetical net PnL after costs. |
| `/api/research/observer/events` | `GET` | Read-only public | Returns `observer_events` from `signal_observer.db`. |
| `/api/research/observer/start` | `POST` | **Mandatory `Authorization: Bearer <SIGNAL_OBSERVER_ADMIN_TOKEN>`** | Spawns ONLY standalone `python -m app.research.signal_observer.observer`. Fails closed (`503`) if `SIGNAL_OBSERVER_ADMIN_TOKEN` is unset, `401`/`403` on missing/invalid tokens. |
| `/api/research/observer/stop` | `POST` | **Mandatory `Authorization: Bearer <SIGNAL_OBSERVER_ADMIN_TOKEN>`** | Signals ONLY verified `signal_observer` PID via `SIGTERM`. Fails closed if unconfigured/unauthorized. |

**Security Notes:**
- Control endpoints require `SIGNAL_OBSERVER_ADMIN_TOKEN` (using `hmac.compare_digest`), leaving remote start/stop disabled (`HTTP 503`) by default until configured.
- The observer frontend (`SignalObserver.tsx`) does **not** render unauthenticated start/stop buttons or paper account balances, and displays `RESEARCH ONLY â€” NO TRADES ARE EXECUTED`.

---

## 4. Dashboard Changes (`src/pages/SignalObserver.tsx`)

Added a standalone section/route `/observer` titled **`LIVE SIGNAL OBSERVER â€” RESEARCH ONLY`** displaying:
- Banner: `RESEARCH ONLY â€” NO TRADES ARE EXECUTED`
- Observer status, LIVE feed status, Last tick timestamp (IST), Tick freshness (`s`), Approved symbols count (`12`)
- Signals today, Accepted signals, Rejected signals, Rejection reasons breakdown
- Active signal tracking table, Target-hit %, SL-hit %, Ambiguous outcomes, Average MFE, Average MAE, Net hypothetical result after estimated costs, and Observer events log.
- Zero paper capital/account balance widgets and zero modifications to Overview, Watchlist, Trading, or Intraday pages.

---

## 5. Test & Build Results

- **Relevant Test Suites (`PYTHONPATH=. /home/ubuntu/nse_trading_app/.venv/bin/pytest tests/test_signal_observer.py tests/test_intraday_engine.py tests/test_intraday_research.py tests/test_phase5_backtest.py tests/test_research_historical_importer.py -q`):**
  - **`45 passed` in `4.69s`** (`0` failed, `0` skipped), including all `16` test functions in `tests/test_signal_observer.py` verifying all `18` required isolation/freshness/MFE-MAE/outcome/recovery/failure scenarios plus fail-closed API auth and `15:15 IST` session-end closure.
- **Full Repository Pytest Check (`pytest tests/`):**
  - Ran `94` tests total prior to the AST refinement in `test_signal_observer.py`: `6` pre-existing assertions in legacy `tests/test_candidate_universe.py` fail because that test asserts a static `12`-symbol universe without dynamically added `TCS-EQ` (`13 != 12`). All other suites passed cleanly.
- **Frontend Production Build (`npm run build` / `tsc -b && vite build`):**
  - Passed cleanly (`dist/index.html`, `dist/assets/index-FBesKewZ.js`, `dist/assets/index-C-NWmB4X.css` generated in `16.63s`).

---

## 6. Deployment & Verification Snapshot

- **Pre/Post-Deployment Verification (`2026-12-07 09:22:55 IST`):**
  - `nse-trading-app.service`: `active (running)`, `PID 442795` (not restarted; `ubuntu` has no passwordless `sudo`).
  - `algotrading-paper.service`: `active (running)`, `PID 442824`, collector ticks advancing cleanly (`ticks=187561` in journalctl; `637232` total in DB).
  - `nse-desk.service` & `kross-paper-trading.service`: `inactive (dead)`.
  - `/home/ubuntu/.algotrading_locks/angel_one_ws.lock`: `PID=442824` (untouched).
  - `/api/intraday/status`: `running: false`, `mode: "PAPER"`, `open_positions_count: 0`, `trades_count_today: 0`.
  - `algo_trading.db`: `PRAGMA integrity_check` = `ok`; `paper_positions` (`6` rows / `5` holdings), `intraday_positions` (`7 CLOSED`, `0 OPEN`), `intraday_trades` (`20`), `candles` (`64245`), `market_ticks` (`637162`).
  - Observer process: **NOT RUNNING** (`STOPPED (DISABLED)`), `auto_start: false`, `signal_observer.db` initialized cleanly at `app/research_data/signal_observer/signal_observer.db`.

---

## 7. Operator Runbook (Do Not Execute Without Authorization)

### Load New API Routes Into Dashboard Service (One-Time Dashboard Restart Only)
Because `nse-trading-app.service` (`PID 442795`) was not restarted during deployment and `ubuntu` lacks passwordless `sudo`, run once as sudoer to expose `/api/research/observer/*` on port `8000` (leaves `algotrading-paper.service` untouched):
```bash
sudo systemctl restart nse-trading-app.service
curl -s http://127.0.0.1:8000/api/research/observer/status | python3 -m json.tool
```

### Start & Stop the Isolated Observer Manually (When Authorized)
```bash
cd /home/ubuntu/nse_trading_app/app

# Single read-only dry-run cycle:
PYTHONPATH=. /home/ubuntu/nse_trading_app/.venv/bin/python -m app.research.signal_observer.observer --once

# Continuous background observer (detached, research-only):
nohup env PYTHONPATH=/home/ubuntu/nse_trading_app/app /home/ubuntu/nse_trading_app/.venv/bin/python \
  -m app.research.signal_observer.observer >> research_data/signal_observer/observer.log 2>&1 &

# Graceful stop:
kill -TERM "$(cat research_data/signal_observer/observer.pid)"
```

### Inspect Research Observations
```bash
# Read-only CLI inspection of signal_observer.db:
python3 -B -c "import sqlite3; c=sqlite3.connect('file:research_data/signal_observer/signal_observer.db?mode=ro', uri=True); print('OBS:', c.execute('SELECT id, observation_timestamp_ist, symbol, signal_type, accepted, rejection_reason FROM signal_observations ORDER BY id DESC LIMIT 20').fetchall()); print('TRACK:', c.execute('SELECT * FROM signal_tracking ORDER BY id DESC LIMIT 20').fetchall())"

# Via HTTP API (after nse-trading-app.service restart):
curl -s http://127.0.0.1:8000/api/research/observer/metrics | python3 -m json.tool
curl -s 'http://127.0.0.1:8000/api/research/observer/signals?limit=50' | python3 -m json.tool
```

