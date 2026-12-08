# Narrow-Scope Observer Candidate Universe Fix Report

**Verification Timestamp:** `2026-12-08 09:39:51 IST` (`04:09:51 UTC`)  
**Project Directory:** `/home/ubuntu/nse_trading_app/app`  
**Status:** **FIXED & VERIFIED â€” All Audit Blockers Resolved**

---

## 1. Authorized Files Modified (Narrow Scope Only)

1. `app/research/signal_observer/market_data.py`
   - Removed SQLite `dynamic_candidates` table loading and `data/dynamic_candidates.json` loading from `ReadOnlySqliteFeedProvider.get_approved_universe()`.
   - Updated `get_approved_universe()` to return **strictly** the `12`-symbol `APPROVED_CANDIDATE_UNIVERSE` from `app/core/candidates.py`, preserving all base eligibility rules (`11` intraday-eligible NSE Cash `-EQ` symbols; `ARVEE-BE` excluded under Trade-for-Trade `BE` rules).
   - Preserved `dynamic_candidates_json: Path | str | None = None` as an ignored optional parameter in `__init__` for backwards caller compatibility.
2. `tests/test_signal_observer.py`
   - Replaced `TCS-EQ` with approved eligible base stock `ETERNAL-EQ` (`token=5097`) in signal lifecycle tests (`test_01`â€“`test_05`, `test_07`â€“`test_20`).
   - Updated `test_06_unapproved_and_dynamic_symbols_rejected` to seed both `TCS-EQ` (`dynamic_candidates` DB + `dynamic_candidates.json`) and `INFY-EQ` (`dynamic_candidates` DB) alongside `RELIANCE-EQ` and `ARVEE-BE`, verifying:
     - `TCS-EQ`, `INFY-EQ`, and `RELIANCE-EQ` are all rejected (`"not in the approved candidate universe"`).
     - `ARVEE-BE` retains Trade-for-Trade `BE` exclusion (`"Trade-for-Trade"`).
     - Observer universe keys match `APPROVED_CANDIDATE_UNIVERSE` (`12` exact symbols, no dynamic additions).
   - Added `test_06b_all_approved_eligible_base_symbols_accepted` verifying all `11` approved eligible base `-EQ` symbols generate accepted signals under qualifying conditions.
   - Updated `test_07_duplicate_signal_prevented` (`duplicates_skipped == 11`) and `test_19_api_routes_read_only_and_authenticated_controls` (`approved_symbols_count == 11`, `"TCS-EQ" not in approved_symbols`).

---

## 2. Test Results

- `PYTHONPATH=. /home/ubuntu/nse_trading_app/.venv/bin/pytest tests/test_signal_observer.py -v`
  - **`17 passed` in `7.01s`** (`0` failed, `0` skipped)
- `PYTHONPATH=. /home/ubuntu/nse_trading_app/.venv/bin/pytest tests/test_signal_observer.py tests/test_intraday_engine.py tests/test_intraday_research.py tests/test_phase5_backtest.py tests/test_research_historical_importer.py -q`
  - **`46 passed` in `6.86s`** (`0` failed, `0` skipped)

---

## 3. Read-Only Candidate Rejection & Live Safety Verification (`2026-12-08 09:39â€“09:40 IST`)

- **Approved Universe Exact Match:** `list(u.keys()) == list(APPROVED_CANDIDATE_UNIVERSE.keys())` (`True`, `12` entries total; `11` intraday-eligible `-EQ` symbols + `ARVEE-BE` excluded).
- **`TCS-EQ` Present in Production `dynamic_candidates` (Untouched):** `[('TCS-EQ', 1, 1)]`
- **Live Read-Only Observer Evaluation Results (Zero DB Writes):**
  - `TCS-EQ` -> `signal_type='REJECTED'`, `accepted=False`, `rejection_reason="Symbol 'TCS-EQ' is not in the approved candidate universe."`
  - `RELIANCE-EQ` -> `signal_type='REJECTED'`, `accepted=False`, `rejection_reason="Symbol 'RELIANCE-EQ' is not in the approved candidate universe."`
  - `ARVEE-BE` -> `signal_type='REJECTED'`, `accepted=False`, `rejection_reason='Trade-for-Trade (BE series) delivery-only; excluded from intraday signals.'`
- **Observer Status Snapshot:**
  - `observer_status`: `STOPPED (DISABLED)`, `running`: `false`, `auto_start`: `false`
  - `approved_symbols_count`: `11` (`ALEMBICLTD-EQ`, `ARIS-EQ`, `ASTRAL-EQ`, `ETERNAL-EQ`, `KRBL-EQ`, `KSOLVES-EQ`, `KWIL-EQ`, `LLOYDSENGG-EQ`, `PARKHOSPS-EQ`, `TEGA-EQ`, `WAAREEINDO-EQ`)
  - `feed`: `connected=true`, `status='LIVE_CONNECTED'`, `ws_lock_pid=442824`, `last_tick_timestamp_ist='2026-12-08T09:39:53.048578+05:30'`, `tick_age_seconds=0.565`
  - Running observer processes: `NONE` (`NO_OBSERVER_PROC`)
- **Service & Lock States (Untouched):**
  - `nse-trading-app.service`: `active (running)`, `MainPID=442795` (not restarted)
  - `algotrading-paper.service`: `active (running)`, `MainPID=442824` (not restarted)
  - `nse-desk.service` & `kross-paper-trading.service`: `inactive (dead)`
  - `/home/ubuntu/.algotrading_locks/angel_one_ws.lock`: `PID=442824`
- **Intraday Engine State (`GET /api/intraday/status` at `09:40:34 IST`):**
  - `running: false`, `position_protection_active: false`, `mode: "PAPER"`, `open_positions_count: 0`, `trades_count_today: 0` (even inside `09:30â€“14:45 IST` active entry window).
- **Production Database Integrity (`file:data/algo_trading.db?mode=ro`):**
  - `PRAGMA integrity_check`: `ok`
  - `paper_positions`: `6` rows unchanged (`TCS-EQ` 18, `KROSS-EQ` 0, `SBIN-EQ` 24, `WAAREEINDO-EQ` 99, `ALEMBICLTD-EQ` 190, `ARIS-EQ` 106)
  - `intraday_positions`: `[('CLOSED', 7)]` (`0 OPEN`).
- **Protected Files Verified Unmodified:** `app/core/candidates.py`, `data/dynamic_candidates.json`, `app/intraday/*`, `app/paper/*`, `app/broker/*`.

---

## 4. Next Operator Step (When Ready)

All 10 deployment audit checks now pass cleanly. To activate `/api/research/observer/*` routes on port `8000` (while keeping `algotrading-paper.service` undisturbed, intraday engine STOPPED, and observer DISABLED), authorize and run:

```bash
sudo systemctl restart nse-trading-app.service
```

