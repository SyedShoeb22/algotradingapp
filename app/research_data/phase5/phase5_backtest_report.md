# Phase 5 â€” Research-Only Backtest & Historical Evaluation Report

**Experiment Designation:** `PREVIOUSLY_OBSERVED_HISTORICAL_EVALUATION` *(untouched OOS NOT claimed)*  
**Repo & Code Version:** Branch `autoalgotrade`, commit `d0b513c1d55661e8c1e6605a7f8dd7ace1949f1a` + isolated Phase 5 files (`app/research/phase5_backtest.py`, `tests/test_phase5_backtest.py`)  
**Dataset References:**  
- 5-Minute Input: `/home/ubuntu/nse_trading_app/app/research_data/nifty50_5min/` (`50` symbols, `216,000` rows, `60` sessions, `constituent_bars == 5`, `8.9 MiB`)  
- 1-Minute Input: `/home/ubuntu/nse_trading_app/app/research_data/nifty50_1min/` (`50` symbols, `1,083,000` rows, `60` sessions, `26 MiB`)  
- Phase 5 Outputs: `/home/ubuntu/nse_trading_app/app/research_data/phase5/{phase5_research_plan.md,phase5_results.json,phase5_trades.json,phase5_backtest_report.md}` (`2.0 MiB`)  
**Automated Tests (Run Pre-Backtest):** `9 / 9` passed in `4.27s` (`tests/test_phase5_backtest.py` + `tests/test_research_historical_importer.py`)  
**Independent Reconciliation:** `0` discrepancies across all `8` strategies Ã— `4` partitions (`gross_pnl - total_charges == net_pnl`, `0` SL risk cap `> Rs 250` violations, `0` out-of-window entries, `0` overnight positions).

---

## 1. Chronological Partitions & Phase 3 Overlap Disclosure

| Partition | Dates (IST) | Sessions | Phase 3 Overlap (`2026-11-11`..`12-01`) | Role |
| :--- | :--- | :---: | :---: | :--- |
| **`TRAINING`** | `2026-09-07` .. `2026-10-21` | 30 | `0 / 30` | Primary baseline & Phase 3 benchmark measurement |
| **`VALIDATION`** | `2026-10-22` .. `2026-11-12` | 15 | `2 / 15` (`11-11`, `11-12`) | Mid-window validation check |
| **`PREVIOUSLY_OBSERVED_HISTORICAL_EVALUATION`** | `2026-11-13` .. `2026-12-04` | 15 | `12 / 15` (`11-13`..`12-01`) + `3` post-Phase-3 (`12-02`..`12-04`) | Historical slice (**not untouched OOS**) |
| **`COMBINED`** | `2026-09-07` .. `2026-12-04` | 60 | `14 / 60` | Full 60-session summary only |

---

## 2. Primary Reference Results â€” `B0_Phase2_Baseline` (Fixed, Unmodified)

### 2.1 Performance by Partition

| Metric | `TRAINING` (30d) | `VALIDATION` (15d) | `PREVIOUSLY_OBSERVED_HISTORICAL_EVALUATION` (15d) | `COMBINED` (60d) |
| :--- | ---: | ---: | ---: | ---: |
| **Trades (`>= 30` min check)** | `82` (`PASS`) | `41` (`PASS`) | `44` (`PASS`) | `167` (`PASS`) |
| **Wins / Losses** | `17 / 65` | `10 / 31` | `12 / 32` | `39 / 128` |
| **Win Rate** | `20.73%` | `24.39%` | `27.27%` | `23.35%` |
| **Gross P&L** | `-Rs 2,808.68` | `-Rs 161.33` | `-Rs 78.06` | `-Rs 3,303.67` |
| **Transaction Costs + Slippage** | `Rs 2,798.54` | `Rs 1,416.14` | `Rs 1,527.26` | `Rs 5,520.52` |
| **Net P&L** | **`-Rs 5,607.22`** | **`-Rs 1,577.47`** | **`-Rs 1,605.32`** | **`-Rs 8,824.19`** |
| **Profit Factor** | `0.278` | `0.609` | `0.590` | `0.420` |
| **Avg Net Win / Avg Net Loss** | `Rs 126.94` / `-Rs 119.46` | `Rs 245.37` / `-Rs 130.04` | `Rs 192.36` / `-Rs 122.30` | `Rs 163.99` / `-Rs 118.90` |
| **Expectancy / Trade** | `-Rs 68.38` | `-Rs 38.47` | `-Rs 36.48` | `-Rs 52.84` |
| **Max Drawdown** | `Rs 5,818.34` (`5.82%`) | `Rs 1,842.18` (`1.84%`) | `Rs 2,045.67` (`2.04%`) | `Rs 8,869.59` (`8.87%`) |
| **Avg Holding Time** | `96.24 min` | `100.22 min` | `117.98 min` | `102.95 min` |
| **Exits (`SL` / `TGT` / `CAS_SQOFF` / `BEAR_REV`)** | `38 / 3 / 13 / 28` | `22 / 2 / 6 / 11` | `19 / 3 / 9 / 13` | `79 / 8 / 28 / 52` |
| **Zero-Trade Sessions** | `0 / 30` | `0 / 15` | `0 / 15` | `0 / 60` |
| **Winner Concentration (Top-1 / Top-3 of Gross Wins)** | `17.38%` / `49.83%` | `21.46%` / `55.37%` | `17.60%` / `49.58%` | `8.23%` / `20.02%` |
| **Max Worst-Case SL Risk (`<= Rs 250` cap)** | `Rs 229.47` (`0` viol.) | `Rs 226.89` (`0` viol.) | `Rs 224.80` (`0` viol.) | `Rs 229.47` (`0` viol.) |
| **Max Concurrent / Max Exposure** | `2` pos / `49.89%` | `2` pos / `49.56%` | `2` pos / `49.81%` | `2` pos / `49.89%` |

*(Note: Why `COMBINED` `-Rs 8,824.19` differs slightly from `TRAIN + VAL + HIST = -Rs 8,790.01` by `Rs 34.18`: equity-dependent position sizing carries cumulative realized P&L across the 60 days in `COMBINED`, whereas each standalone sub-partition starts fresh at `Rs 100,000`.)*

### 2.2 Transaction Cost Breakdown & Risk Rejections (`B0` Combined, `167` Trades)
- **Cost Breakdown:** Brokerage `Rs 2,268.02` + Slippage (`2 bps/leg`) `Rs 1,512.09` + STT `Rs 944.56` + GST `Rs 449.98` + NSE Exchange `Rs 224.54` + Stamp Duty `Rs 113.52` + SEBI `Rs 7.56` = **`Rs 5,520.52`** (`Rs 33.06/trade`).
- **Risk Gate Rejections (`COMBINED`):** `MAX_DAILY_ENTRIES` `90,361`, `CONSECUTIVE_SL_HALT` `18,344`, `SYMBOL_SL_LOCKOUT` `216`, `EXPOSURE_CAP_50` `198`, `COOLDOWN_30M` `75`.

### 2.3 Per-Symbol Contribution (`B0` Combined: `47` Traded, `3` Zero-Trade)
- **Profitable Symbols (`10 / 50`):** `RELIANCE-EQ` (`+Rs 681.36`, `2/2` W), `TRENT-EQ` (`+Rs 265.39`, `4/6`), `M&M-EQ` (`+Rs 263.49`, `1/2`), `ADANIENT-EQ` (`+Rs 245.11`, `1/4`), `SUNPHARMA-EQ` (`+Rs 87.28`, `1/2`), `TITAN-EQ` (`+Rs 82.18`, `1/3`), `APOLLOHOSP-EQ` (`+Rs 69.36`, `1/4`), `TATASTEEL-EQ` (`+Rs 28.57`, `1/2`), `BAJAJFINSV-EQ` (`+Rs 14.39`, `1/2`), `COALINDIA-EQ` (`+Rs 6.63`, `1/1`).
- **Zero-Trade Symbols (`3 / 50`):** `LT-EQ`, `SHRIRAMFIN-EQ`, `TMPV-EQ`.
- **Worst Performing Symbols (Bottom 5 of `37` losing symbols):** `ETERNAL-EQ` (`-Rs 863.10`, `0/6`), `HCLTECH-EQ` (`-Rs 845.04`, `1/7`), `HDFCLIFE-EQ` (`-Rs 726.13`, `1/7`), `AXISBANK-EQ` (`-Rs 660.13`, `0/5`), `NESTLEIND-EQ` (`-Rs 480.60`, `0/4`).

---

## 3. Previously Evaluated Phase 3 Benchmarks (`C1`â€“`C7`, Reported Separately)

> [!NOTE]
> All `C1`â€“`C7` variants were previously evaluated in Phase 3 (`2026-11-11`â€“`2026-12-01`) and are **NOT** independently validated candidates.

| Strategy | `TRAINING` (30d) | `VALIDATION` (15d) | `PREV_OBS_HIST_EVAL` (15d) | `COMBINED` (60d) | Notes (`Min 30` Sample Check) |
| :--- | ---: | ---: | ---: | ---: | :--- |
| `C1_AntiChase_Pullback` | `82T`, `-Rs 4,097.14` (`PF 0.50`) | `39T`, `-Rs 487.55` (`PF 0.86`) | `42T`, `-Rs 837.53` (`PF 0.80`) | `163T`, `-Rs 5,181.19` (`PF 0.67`) | All partitions `>= 30` trades; negative in all 4 |
| `C2_ORB_Breakout_Retest` | `65T`, `-Rs 3,075.30` (`PF 0.41`) | `32T`, `-Rs 928.79` (`PF 0.56`) | `35T`, `-Rs 372.46` (`PF 0.84`) | `132T`, `-Rs 4,337.74` (`PF 0.54`) | All partitions `>= 30` trades; negative in all 4 |
| `C3_Regime_EarlySession_2_5R` | `2T`, `-Rs 295.11` | `1T`, `-Rs 192.18` | `2T`, `-Rs 57.08` | `5T`, `-Rs 544.37` (`PF 0.24`) | Severely underpowered (`< 30` trades); negative |
| `C4_WiderATR_SL_2_5R_Trail` | `2T`, `-Rs 310.99` | `2T`, `-Rs 491.72` | `2T`, `-Rs 116.63` | `6T`, `-Rs 919.34` (`PF 0.13`) | Severely underpowered (`< 30` trades); negative |
| `C5_WiderATR_SL_1_8R_Trail` | `2T`, `-Rs 310.99` | `2T`, `-Rs 491.72` | `2T`, `-Rs 116.63` | `6T`, `-Rs 919.34` (`PF 0.13`) | Severely underpowered (`< 30` trades); negative |
| `C6_MeanReversion_Dip_1_8R` | `68T`, `-Rs 3,245.10` (`PF 0.42`) | `31T`, `-Rs 1,772.02` (`PF 0.27`) | `39T`, `-Rs 676.99` (`PF 0.71`) | `138T`, `-Rs 5,688.97` (`PF 0.45`) | All partitions `>= 30` trades; negative in all 4 |
| `C7_Roll6_Breakout_Trail` | `28T`, `-Rs 1,313.48` (`PF 0.44`) | `18T`, `-Rs 352.89` (`PF 0.69`) | `10T`, `-Rs 167.21` (`PF 0.74`) | `56T`, `-Rs 1,722.05` (`PF 0.57`) | Sub-partitions `< 30` trades; negative in all 4 |

**None** of the 8 strategies (`B0` or `C1`â€“`C7`) achieved positive net P&L in **any** partition (`TRAINING`, `VALIDATION`, `PREVIOUSLY_OBSERVED_HISTORICAL_EVALUATION`, or `COMBINED`).

---

## 4. Robustness Diagnostics on `B0_Phase2_Baseline`

1. **Higher Slippage & Transaction Costs (and 1m Disambiguation Sensitivity):**
   - `BASELINE_2BPS_1X` (1m disambiguation ON): `COMBINED` `167T`, Net `-Rs 8,824.19`, PF `0.420`, `0` 5m SL+Target collisions.
   - `PURE_5M_SL_FIRST_NO_1M`: Identical (`-Rs 8,824.19`, `0` collisions on `B0`!).
   - `SLIPPAGE_2X_4BPS`: `COMBINED` `167T`, Net `-Rs 10,197.10`, PF `0.373` (`TRAIN` `-Rs 6,328.84`, `VAL` `-Rs 1,939.94`, `PREV_OBS` `-Rs 2,005.38`).
   - `SLIPPAGE_3X_6BPS`: `COMBINED` `167T`, Net `-Rs 11,316.55`, PF `0.345`.
   - `COSTS_1_5X_PLUS_SLIP_2X`: `COMBINED` `167T`, Net `-Rs 11,542.90`, PF `0.340`.
2. **Parameter Perturbations (Combined 60-Session Net P&L):**
   - `B0_CLV_75`: `171T`, WR `23.98%`, `-Rs 8,353.73` (`PF 0.453`)
   - `B0_CLV_85`: `169T`, WR `24.26%`, `-Rs 8,205.58` (`PF 0.450`)
   - `B0_NO_BEARISH_REV`: `157T`, WR `27.39%`, `-Rs 8,969.16` (`PF 0.424`)
   - `B0_ATR_1_25X`: `167T`, WR `19.76%`, `-Rs 10,088.23` (`PF 0.354`)
   - `B0_ATR_1_75X`: `169T`, WR `24.26%`, `-Rs 9,047.30` (`PF 0.426`)
   - `B0_RR_2_0`: `168T`, WR `23.21%`, `-Rs 9,249.00` (`PF 0.397`)
   - `B0_RR_3_0`: `167T`, WR `22.75%`, `-Rs 8,765.25` (`PF 0.427`)
   - Every single perturbation remains strongly unprofitable in **all 4 partitions**.
3. **Leave-One-Out (`B0` Combined):**
   - Excluding best symbol (`RELIANCE-EQ`, `+Rs 681.36`): Net `-Rs 9,505.55`.
   - Excluding largest winning trade (`+Rs 526.47`): Net `-Rs 9,350.66`.
   - Excluding top 3 winning trades: Net `-Rs 10,104.50`.
4. **Market Regimes (`B0` Combined):**
   - `ADX >= 22` (trending): `86T`, `20W`, `-Rs 6,492.37` | `ADX < 22` (sideways): `81T`, `19W`, `-Rs 2,331.82`
   - `LOW_VOL (ATR<0.4%)`: `138T`, `31W`, `-Rs 6,741.93` | `HIGH_VOL (ATR>=0.4%)`: `29T`, `8W`, `-Rs 2,082.26`
   - `INTRADAY_UP (>=Open)`: `132T`, `34W`, `-Rs 6,291.73` | `INTRADAY_DOWN (<Open)`: `35T`, `5W`, `-Rs 2,532.46`

---

## 5. Unreproducible Assumptions & Limitations

1. **Tick Stream & Buying Pressure Proxy:** Historical OHLCV contains no order-book depth or sub-second uptick/downtick sequence, so `buying_pressure_proxy` uses Candle CLV only and the optional live `1m` confirmation gate is omitted.
2. **Pre-Dec-7 CAS Market Structure:** All 60 historical sessions (`2026-09-07`â€“`2026-12-04`) reflect NSE's `09:15`â€“`15:14` IST continuous window (CAS `15:15`â€“`15:30`), which shortened holding time for late entries compared to post-Dec-7 `09:15`â€“`15:30` continuous trading.
3. **Constituent Survivorship:** Evaluated on the current Dec 2026 Nifty 50 list over 90 days.

---

## 6. Production Safety Audit

- **Production DB untouched:** `algo_trading.db` has `0` Phase 4B/5 rows (`DB_RESEARCH_ROWS: 0`).
- **Services & WebSocket undisturbed:** `algotrading-paper.service` (`active`, `angel_one_ws.lock` holds `PID=442824`) and `nse-trading-app.service` (`active`) remain running; `nse-desk.service` (`--simulate`) remains `inactive`.
- **Intraday engine stopped:** `GET /api/intraday/status` -> `"running": false`, `"trades_count_today": 0`, `"open_positions_count": 0`.
- **Existing research datasets preserved:** `nifty50_1min/` (`26 MiB`) and `nifty50_5min/` (`8.9 MiB`) untouched.
- **No broker orders placed, no strategies activated, no Git commit/push executed.**

---

## Conclusion

**NOT PROFITABLE**

Both `B0_Phase2_Baseline` (`-Rs 8,824.19` net across `167` trades, PF `0.420`, negative gross P&L even before `Rs 5,520.52` in costs) and every prior Phase 3 variant (`C1`â€“`C7`) lost money across **every historical partition, cost stress scenario, parameter perturbation, and market regime**. Live trading, paper-engine activation, or strategy deployment is strictly not justified.
