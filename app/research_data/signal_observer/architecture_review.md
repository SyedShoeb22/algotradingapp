# Phase 1 — Read-Only Architecture Inspection: Isolated LIVE Signal Observer

**Date:** 2026-12-07 (Asia/Kolkata)  
**Target Codebase:** `/home/ubuntu/nse_trading_app/app`  
**Status:** Read-only inspection complete; zero production code or database changes performed.

---

## 1. Existing Architecture Components Inspected

| Component | Source Module | Runtime Owner | Key Behaviour & Interface |
|---|---|---|---|
| Market Data Collector | `app/broker/collector.py` | `algotrading-paper.service` (`PID 442824`) | Runs `LiveMarketDataCollector` using Angel One `SmartWebSocketV2` in `SUBSCRIPTION_MODE_LTP` (`EXCHANGE_TYPE_NSE`) for `13` tokens; buffers ticks via `TickWriter` (`TICK_FLUSH_SECONDS=1.0`, `TICK_FLUSH_BATCH=50`). |
| WebSocket Lock Manager | `app/broker/ws_lock.py` | `algotrading-paper.service` (`PID 442824`) | Holds `/home/ubuntu/.algotrading_locks/angel_one_ws.lock` via `fcntl.flock(..., LOCK_EX \| LOCK_NB)`. Only one SmartAPI WS client is permitted per account. |
| Tick Storage & Retrieval | `app/core/models.py`, `app/intraday/strategy.py` | SQLite `market_ticks` | Stores `(symbol, token, exchange, ltp, exchange_timestamp, received_at)` where `received_at` is UTC-naive. `get_latest_live_tick()` enforces `MAX_TICK_AGE_SECONDS = 5.0`. |
| Candle Builder | `app/data/candle_builder.py` | `algotrading-paper.service` (`_builder_loop`, `10s`) | Resamples `market_ticks` (`label="left", closed="left"`) into `1min`, `5min`, `15min`, `1hour` bars and persists **completed candles only** (`candles.index < current_bucket`) with `source="live"`. Because WS mode is LTP-only, `volume=0` and `tick_count > 0` for `live` candles. |
| Intraday Strategy Evaluator | `app/intraday/strategy.py`, `app/intraday/risk.py`, `app/intraday/costs.py` | `IntradayPaperEngine` (`STOPPED`) | Computes EMA20/EMA50, MACD(12,26,9), RSI14, ATR14, daily `09:15 IST` Session VWAP, source-isolated Activity Ratio (`activity_raw` = `volume` if `> 0` else `tick_count`), Buying/Selling Pressure Proxy (`CLV` + tick uptick/downtick flow), 1m EMA9 timing confirmation, slippage guard (`<= 0.5%`), entry window (`09:30–14:45 IST`), SL (`1.5 * ATR` clamped `[0.4%, 0.8%]`), and `>= 1:2.5` net R:R target after Indian charges/slippage. |
| Instrument Resolver & Candidate Universe | `app/core/candidates.py`, `app/broker/instruments.py`, `app/intraday/eligibility.py` | Static + `dynamic_candidates` DB / `data/dynamic_candidates.json` | Contains `12` base candidates + `1` dynamic candidate (`TCS-EQ`) = `13` total (`12` `-EQ` intraday-eligible; `ARVEE-BE` excluded due to Trade-for-Trade `BE` series). |
| API & Dashboard Frontend | `app/api/server.py`, `src/` -> `dist/` | `nse-trading-app.service` (`PID 442795`, port `8000`) | FastAPI serves REST `/api/*` endpoints and static Vite/React bundle (`WEB_BUILD_DIR = dist/`). Existing routes lack auth middleware. |

---

## 2. Safest Feed Consumption Design (Without Starting `IntradayPaperEngine`)

1. **Direct Read-Only SQLite URI (`?mode=ro`) Access to Production Feed Tables:**
   - Fresh LIVE ticks (`market_ticks`) and completed `1min`/`5min` candles (`candles`) are continuously written to `data/algo_trading.db` by `algotrading-paper.service` even while `IntradayPaperEngine` is stopped.
   - Note: `app/core/database.py` (`SessionLocal` / `engine`) and `app/intraday/strategy.py:load_intraday_candles()` use read-write SQLAlchemy connections; `app/core/candidates.py:get_candidate_universe()` also calls `SessionLocal()`.
   - Therefore, the isolated observer's `market_data.py` will open `data/algo_trading.db` **exclusively via SQLite URI `file:<path>?mode=ro` (`uri=True`)** and read candidate metadata from immutable `APPROVED_CANDIDATE_UNIVERSE` + read-only DB/JSON `dynamic_candidates` without ever invoking read-write SQLAlchemy sessions on `algo_trading.db`.
   - `data/algo_trading.db` uses `PRAGMA journal_mode = delete`; short indexed `SELECT` queries acquire transient `SHARED` locks without blocking writers or altering database schema/settings.
2. **WebSocket Lock Verification (Read-Only):**
   - Observer reads `/home/ubuntu/.algotrading_locks/angel_one_ws.lock` text (`PID=...`) and checks OS liveness (`os.kill(pid, 0)`) and collector tick recency to verify feed health. It never acquires, deletes, or touches the lock file and never opens a WebSocket.
3. **Timestamp Normalization (`Asia/Kolkata`):**
   - Source `market_ticks.received_at` and `candles.candle_start` are stored UTC-naive; left-aligned `5min` candle close is `candle_start + 5 minutes`.
   - All observer storage timestamps (`observation_timestamp_ist`, `tracking_timestamp_ist`, `timestamp_ist`, `candle_timestamp` IST representation) will use explicit UTC -> `ZoneInfo("Asia/Kolkata")` ISO-8601 timestamps.
4. **Approved Candidate Universe Guard:**
   - Only symbols present in the existing approved universe (`APPROVED_CANDIDATE_UNIVERSE` + approved `dynamic_candidates`, `-EQ` series, `approved=True`) are eligible for accepted signal evaluation; `ARVEE-BE` and any unapproved/non-EQ symbol are explicitly rejected. No Nifty 50/Next 50 additions or re-screening are performed.
5. **Activity / Volume Integrity Note (`SUBSCRIPTION_MODE_LTP`):**
   - Because Angel One WS runs in `SUBSCRIPTION_MODE_LTP`, `candles.volume` on `source='live'` candles is `0` while `candles.tick_count` holds tick arrivals (whereas `historical` candles carry share `volume > 0`).
   - Preserving baseline `app/intraday/strategy.py` behavior while enforcing volume/activity integrity: `activity_raw = volume if volume > 0 else tick_count`, isolated per `source`; signals are rejected if `activity_raw <= 0`, `vol_sma_20` is unavailable, or `activity_ratio < 1.0`.

---

## 3. Blockers Check

- Can LIVE data & completed candles be safely consumed without modifying `algotrading-paper.service`, `ws_lock.py`, or `algo_trading.db`? **YES** — via read-only SQLite URI (`?mode=ro`) on `market_ticks` and `candles`, plus read-only PID/lock inspection.
- No production code or database modifications were performed in Phase 1. Ready to proceed to isolated implementation in Phase 2 (`app/research/signal_observer/`).