# Phase 5 â€” Revised Research Plan (`PREVIOUSLY_OBSERVED_HISTORICAL_EVALUATION`)

**Plan Status:** Awaiting approval before implementation or execution  
**Dataset Scope:** 50 Nifty 50 `-EQ` symbols, `60` NSE trading sessions (`2026-09-07` to `2026-12-04` IST)  
**Primary Dataset Paths (Read-Only Inputs):**
- 1-minute Parquet: `/home/ubuntu/nse_trading_app/app/research_data/nifty50_1min/` (`1,083,000` rows)
- 5-minute Parquet: `/home/ubuntu/nse_trading_app/app/research_data/nifty50_5min/` (`216,000` rows, `constituent_bars == 5`)

**Isolated Phase 5 Output Directory:** `/home/ubuntu/nse_trading_app/app/research_data/phase5/`

---

## 1. Corrected Terminology & Scientific Framing

- **Experiment Designation:** **`PREVIOUSLY_OBSERVED_HISTORICAL_EVALUATION`**
- **No Untouched OOS Claim:** The `2026-11-13`â€“`2026-12-04` evaluation window is **NOT** an independent or untouched out-of-sample (OOS) period because Phase 3 (`logs/phase3_research_results.json`) previously evaluated `2026-11-11`â€“`2026-12-01` and informed candidate design (`C1`â€“`C7`).
- **Scope of Conclusions:** Results from `2026-09-07`â€“`2026-12-04` represent **descriptive historical backtesting** across the 50 Nifty 50 constituents. Even if any strategy appears profitable here, this phase **cannot** claim untouched OOS validation and does not authorize live trading, paper-engine activation, or strategy replacement.

---

## 2. Phase 3 Date-Overlap Disclosure

Prior Phase 3 research (`app/intraday/research.py`, `logs/phase3_research_results.json`) evaluated `14` NSE sessions (`2026-11-11` through `2026-12-01`) across the existing SQLite candidate universe:
- Phase 3 `TRAIN` (6 sessions): `2026-11-11`, `11-12`, `11-13`, `11-16`, `11-17`, `11-18`
- Phase 3 `VALIDATION` (4 sessions): `2026-11-19`, `11-20`, `11-23`, `11-25`
- Phase 3 `UNTOUCHED_OOS` (4 sessions): `2026-11-26`, `11-27`, `11-30`, `12-01`

### Overlap Mapping Against Phase 5 Partitions

| Phase 5 Partition | Dates (IST) | Total Sessions | Overlap with Phase 3 | Overlapping Dates | Post-Phase-3 Dates |
| :--- | :--- | :---: | :---: | :--- | :---: |
| **`TRAINING`** | `2026-09-07` .. `2026-10-21` | 30 | **0 / 30** | None | 0 |
| **`VALIDATION`** | `2026-10-22` .. `2026-11-12` | 15 | **2 / 15** | `2026-11-11`, `2026-11-12` (Phase 3 Train) | 0 |
| **`PREVIOUSLY_OBSERVED_HISTORICAL_EVALUATION`** | `2026-11-13` .. `2026-12-04` | 15 | **12 / 15** | `2026-11-13`..`2026-12-01` (4 Phase 3 Train + 4 Val + 4 OOS) | 3 (`2026-12-02`..`12-04`) |

*(Note: Although Phase 3 used SQLite small/midcap candidates rather than the 50 Nifty 50 symbols, NSE equity index/market-regime overlap across `2026-11-11`â€“`2026-12-01` invalidates any claim of independence for those dates.)*

---

## 3. Fixed `B0_Phase2_Baseline` & Candidate Scope

- **Primary Reference (`B0_Phase2_Baseline`):** Fixed, unmodified baseline rules from `app/intraday/strategy.py` (`INTRADAY_MOMENTUM_V1`) and `app/intraday/backtest.py`:
  - Entry window: `09:30` <= `bar_time` < `14:45` IST.
  - Indicators (evaluated on completed 5m bar `i-1`, same IST session): `EMA(20) > EMA(50)` & rising `EMA(20)`; `MACD(12,26,9) > Signal` & `Hist > 0`; `open_i > Session_VWAP`; `RSI(14) in [52, 68]` & rising; `vol_ratio >= 1.0` vs 20-SMA; bullish candle (`close > open`); `CLV >= 80%`; slippage guard `|open_i - close_{i-1}| / close_{i-1} <= 0.5%`.
  - Exits: `STOP_LOSS` (`1.5 * ATR(14)` clamped `[0.4%, 0.8%]`), `TARGET` (`>= 1:2.5` net R:R after costs), `BEARISH_REVERSAL` (`p_close < p_ema50` and `p_close < p_vwap`), and `AUTO_SQUARE_OFF`.
  - **No tuning:** `B0_Phase2_Baseline` parameters will **never** be tuned on any partition.
- **Secondary Benchmarks (`C1`â€“`C7`):** Reported separately with explicit disclosure that `C1`â€“`C7` were previously evaluated in Phase 3 (`2026-11-11`â€“`2026-12-01`) and are **NOT** promoted as independently validated candidates.

---

## 4. Conservative Execution, Cost & Risk Assumptions

1. **Completed Candles & Causal Execution:**
   - All indicators (`EMA`, `MACD`, `RSI`, `ATR`, `VWAP`, `ADX`, `vol_sma_20`) are strictly backward-looking (`<= bar i-1`) with zero future leakage across dates or partition boundaries.
   - Signals are generated on completed 5m bar `i-1` (same IST date) and executed at 5m bar `i.open` (subject to `<= 0.5%` gap guard).
2. **1-Minute Disambiguated Intrabar SL/Target Precedence (Conservative):**
   - On every open bar (including entry bar `i`):
     - If only `low <= stop_loss`: exit at `stop_loss` (`STOP_LOSS`).
     - If only `high >= target`: exit at `target` (`TARGET`).
     - If **both** `low <= stop_loss` and `high >= target` occur inside the same 5-minute bar: inspect the 5 constituent 1-minute candles (`nifty50_1min`) chronologically:
       - If 1-minute bars hit `target` strictly on an **earlier** 1-minute bar than `stop_loss` (and `stop_loss` wasn't hit first), exit at `TARGET`;
       - Otherwise â€” including **any case where both SL and target are touched within the same 1-minute candle** â€” assume **`STOP_LOSS` first**.
     - *(Note: We will also cross-check pure 5m SL-first vs 1m-disambiguated SL-first so any difference is fully transparent.)*
3. **CAS End-of-Continuous-Session Square-Off:**
   - Under NSE's pre-Dec-7 CAS schedule, continuous trading ends at `15:14:59` IST (end of the `15:10` 5m bar; `15:15` 5m bar does not exist).
   - On the `15:10` bar, intrabar `STOP_LOSS` / `TARGET` checks run first; if still open at the end of the `15:10` bar (`15:14:59` IST), close immediately as `AUTO_SQUARE_OFF` at the `15:10` bar `close` (`== 15:14` 1m close).
4. **Full Indian Transaction Costs & Slippage (`app/intraday/costs.py`):**
   - Applied to **both** entry and exit legs:
     - Brokerage: `min(Rs 20, 0.03% of turnover)` per leg
     - STT: `0.025%` on sell turnover
     - NSE Exchange Txn: `0.00297%` on total turnover
     - SEBI: `0.0001%` on total turnover
     - GST: `18%` on `(Brokerage + Exchange + SEBI)`
     - Stamp Duty: `0.003%` on buy turnover
     - Slippage: `0.02%` (`2 bps`) per leg (`4 bps` round-trip)
5. **Strict Risk & Exposure Enforcement (`app/intraday/risk.py`):**
   - Initial capital: `Rs 100,000.00`.
   - Verify worst-case net SL loss (including all round-trip charges & slippage) `<= Rs 250.00` per trade; reject if `qty < 1`.
   - Reject if net R:R after costs `< cfg.min_net_rr` (`2.5` for `B0`), if single-stock allocation `> 25%` of total equity, or if aggregate allocated margin `> 50%`.
   - Enforce max `3` simultaneous open positions, max `3` accepted entries/day, halt new entries after `2` consecutive `STOP_LOSS` exits, daily net loss circuit breaker at `-Rs 1,000.00`, same-day symbol SL lockout, and `30`-minute post-exit symbol cooldown.
6. **Documented Reproducibility Limitations:**
   - Historical OHLCV lacks tick-level order book and uptick/downtick flow (`buying_pressure_proxy` uses Candle CLV only; `1m` live timing confirmation gate is excluded).
   - Universe consists of current Dec 2026 Nifty 50 constituents (minor 90-day survivorship caveat).

---

## 5. Historical Partition Definitions (Descriptive Analysis Only)

Strictly chronological, unshuffled split of the `60` validated sessions (`2026-09-07`â€“`2026-12-04`):

| Partition | Session Indices | Date Range (IST) | Sessions | Purpose |
| :--- | :---: | :--- | :---: | :--- |
| **`TRAINING`** | `#1` â€“ `#30` | `2026-09-07` .. `2026-10-21` | **30** | Baseline `B0` + Phase 3 variants `C1`â€“`C7` descriptive measurement |
| **`VALIDATION`** | `#31` â€“ `#45` | `2026-10-22` .. `2026-11-12` | **15** | Mid-window stability check (`2` sessions overlap Phase 3 Train) |
| **`PREVIOUSLY_OBSERVED_HISTORICAL_EVALUATION`** | `#46` â€“ `#60` | `2026-11-13` .. `2026-12-04` | **15** | Final historical slice (`12` sessions overlap Phase 3) â€” **not untouched OOS** |
| **`COMBINED`** | `#1` â€“ `#60` | `2026-09-07` .. `2026-12-04` | **60** | Full 60-session aggregate (never used to mask poor sub-period performance) |

---

## 6. Separate Plan for Future Untouched Forward Validation

To obtain a **genuinely untouched out-of-sample evaluation** free of Phase 3 overlap and pre-Dec-7 CAS regime artifacts:

1. **Forward Collection Window:** Collect **strictly new trading sessions after `2026-12-04`** (ideally starting **`2026-12-07` onward**, when NSE's continuous trading returns to `09:15`â€“`15:30` IST and CAS moves to `15:30`â€“`15:40` IST).
2. **Minimum Sample Size:** Accumulate at least **`30` to `60` complete future trading sessions** (`~6â€“12` calendar weeks) across all 50 Nifty 50 symbols using the isolated REST importer into a separate forward storage root (`research_data/nifty50_forward_1min/` & `nifty50_forward_5min/`).
3. **Pre-Registration & Zero-Tuning Lock:**
   - Commit/freeze exact strategy rules, risk limits, and evaluation metrics in advance **before** inspecting any forward data.
   - Run **zero** parameter tuning, feature additions, or candidate selection on the forward window.
   - Execute a single pre-registered evaluation after `>= 30` (and again at `60`) sessions, requiring positive net P&L, profit factor `> 1.20`, positive expectancy under `2x` slippage stress (`4 bps/leg`), and survival after excluding the top symbol and largest winning trade.

---

## 7. Isolation & Safety Guarantees

- Zero modifications to `algo_trading.db`, `app/intraday/*` production files, `app/paper/*`, `app/broker/*`, `dynamic_candidates.json`, or existing `research_data/nifty50_{1min,5min}/`.
- Zero broker orders, zero WebSocket connections, zero service restarts, intraday engine remains stopped, no Git commit or push.
- All Phase 5 code, tests, JSON results, and final report (`phase5_backtest_report.md`) remain isolated under `app/research/` (`phase5_*`) and `research_data/phase5/`.
