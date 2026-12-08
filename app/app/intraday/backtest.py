"""Causal Multi-Symbol Intraday Backtester with Realistic Indian Costs.

Guarantees:
1. Read-only against SQLite `candles` table (never modifies production DB).
2. Zero look-ahead bias: signal evaluated on completed 5m candle i; entry filled
   on next bar open (if within 0.5% slippage guard), with SL checked conservatively
   before Target on subsequent bars.
3. Chronological Train / Test split (In-Sample vs Out-of-Sample).
4. Enforces all FINAL approved risk controls:
   - Min buyer strength proxy >= 80%, max seller strength proxy <= 20% (CLV proxy)
   - Max total loss per trade <= Rs 250 (including charges & slippage)
   - Min net R:R >= 1:2.5 after all estimated costs
   - Max daily net loss <= Rs 1,000
   - Max 3 accepted entries/day, halt after 2 consecutive SLs
   - Same-day symbol SL lockout, 30-minute post-exit cooldown
   - Entry window 09:30 - 14:45 IST; auto square-off at 15:15 IST
5. Honest reporting of data coverage and insufficient-data limitations.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from app.intraday.costs import (
    calculate_intraday_costs,
    compute_target_for_net_rr,
    evaluate_net_rr,
)
from app.intraday.eligibility import get_intraday_eligible_candidates
from app.intraday.risk import (
    MAX_SINGLE_STOCK_ALLOCATION_PCT,
    MAX_TOTAL_LOSS_PER_TRADE,
    MIN_NET_RR_RATIO,
    TRADING_ENTRY_CUTOFF,
    TRADING_ENTRY_START,
    MANDATORY_SQUARE_OFF,
    calculate_position_size,
)
from app.intraday.strategy import (
    MAX_SELLER_STRENGTH_PCT,
    MIN_BUYER_STRENGTH_PCT,
    calculate_buying_selling_pressure_proxy,
    calculate_intraday_indicators,
    load_intraday_candles,
)

IST = ZoneInfo("Asia/Kolkata")
INITIAL_CAPITAL = 100000.0
MAX_DAILY_NET_LOSS = 1000.0
MAX_ENTRIES_PER_DAY = 3
MAX_CONSECUTIVE_SL = 2
COOLDOWN_MINUTES = 30
MAX_SIMULTANEOUS_POSITIONS = 3
MAX_AGGREGATE_EXPOSURE_PCT = 0.50


def _prepare_symbol_bars(symbol: str, tick_size: float, days: int = 30) -> pd.DataFrame:
    """Load and compute causal indicators for one symbol."""
    df_5m = load_intraday_candles(symbol, interval="5min", days=days)
    if df_5m.empty or len(df_5m) < 55:
        return pd.DataFrame()

    df = calculate_intraday_indicators(df_5m)
    df["symbol"] = symbol
    df["tick_size"] = tick_size

    # Causal prev-bar shifted features (evaluating completed candle at i-1 when entering at i.open)
    df["prev_close"] = df["close"].shift(1)
    df["prev_open"] = df["open"].shift(1)
    df["prev_high"] = df["high"].shift(1)
    df["prev_low"] = df["low"].shift(1)
    df["prev_ema20"] = df["ema_20"].shift(1)
    df["prev_ema20_prev"] = df["ema_20_prev"].shift(1)
    df["prev_ema50"] = df["ema_50"].shift(1)
    df["prev_macd"] = df["macd"].shift(1)
    df["prev_macd_sig"] = df["macd_signal"].shift(1)
    df["prev_macd_hist"] = df["macd_hist"].shift(1)
    df["prev_rsi"] = df["rsi_14"].shift(1)
    df["prev_rsi_prev"] = df["rsi_prev"].shift(1)
    df["prev_vwap"] = df["vwap"].shift(1)
    df["prev_vol_ratio"] = df["vol_ratio"].shift(1)
    df["prev_atr"] = df["atr_14"].shift(1)
    df["prev_clv"] = df["clv_buying_pct"].shift(1)
    df["prev_ist_date"] = df["ist_date"].shift(1)
    return df


def _run_simulation_on_dates(
    symbol_frames: dict[str, pd.DataFrame],
    allowed_dates: set,
    period_label: str,
) -> dict[str, Any]:
    """Run strict chronological simulation over the subset of IST dates."""
    if not allowed_dates:
        return {
            "period": period_label,
            "trading_days": 0,
            "trade_count": 0,
            "win_rate_pct": 0.0,
            "gross_pnl": 0.0,
            "total_charges": 0.0,
            "net_pnl": 0.0,
            "profit_factor": 0.0,
            "max_drawdown_rs": 0.0,
            "max_drawdown_pct": 0.0,
            "avg_net_win": 0.0,
            "avg_net_loss": 0.0,
            "trades": [],
        }

    # Build chronological timeline of (candle_ist, symbol, row)
    timeline: list[tuple[pd.Timestamp, str, dict[str, Any]]] = []
    for sym, df in symbol_frames.items():
        sub = df[df["ist_date"].isin(allowed_dates)]
        for row in sub.to_dict(orient="records"):
            timeline.append((row["candle_ist"], sym, row))

    timeline.sort(key=lambda x: (x[0], x[1]))

    cash = INITIAL_CAPITAL
    allocated_margin = 0.0
    net_realized_cumulative = 0.0
    peak_equity = INITIAL_CAPITAL
    max_dd_rs = 0.0
    max_dd_pct = 0.0

    open_positions: dict[str, dict[str, Any]] = {}
    closed_trades: list[dict[str, Any]] = []
    rejection_counts: dict[str, int] = {}

    current_date = None
    daily_net_pnl = 0.0
    entries_today = 0
    consecutive_sl = 0
    sl_locked_symbols: set[str] = set()
    last_exit_by_symbol: dict[str, datetime] = {}
    circuit_tripped = False

    def _record_reject(reason_key: str) -> None:
        rejection_counts[reason_key] = rejection_counts.get(reason_key, 0) + 1

    def _close_pos(sym: str, exit_px: float, reason: str, ts_ist: datetime) -> None:
        nonlocal cash, allocated_margin, net_realized_cumulative
        nonlocal daily_net_pnl, consecutive_sl, circuit_tripped, peak_equity, max_dd_rs, max_dd_pct

        pos = open_positions.pop(sym)
        qty = pos["quantity"]
        costs = calculate_intraday_costs(pos["entry_price"], exit_px, qty)
        margin = pos["margin"]

        allocated_margin = round(max(0.0, allocated_margin - margin), 2)
        cash = round(cash + margin + costs["net_pnl"], 2)
        net_realized_cumulative = round(net_realized_cumulative + costs["net_pnl"], 2)
        daily_net_pnl = round(daily_net_pnl + costs["net_pnl"], 2)

        if reason == "STOP_LOSS":
            consecutive_sl += 1
            sl_locked_symbols.add(sym)
        else:
            consecutive_sl = 0

        if daily_net_pnl <= -MAX_DAILY_NET_LOSS:
            circuit_tripped = True

        last_exit_by_symbol[sym] = ts_ist

        equity = cash + allocated_margin
        if equity > peak_equity:
            peak_equity = equity
        dd_rs = max(0.0, peak_equity - equity)
        dd_pct = (dd_rs / peak_equity * 100.0) if peak_equity > 0 else 0.0
        if dd_rs > max_dd_rs:
            max_dd_rs = round(dd_rs, 2)
        if dd_pct > max_dd_pct:
            max_dd_pct = round(dd_pct, 2)

        closed_trades.append({
            "date": str(ts_ist.date()),
            "symbol": sym,
            "quantity": qty,
            "entry_price": pos["entry_price"],
            "exit_price": round(exit_px, 2),
            "entry_time": pos["entry_time"].strftime("%Y-%m-%d %H:%M"),
            "exit_time": ts_ist.strftime("%Y-%m-%d %H:%M"),
            "exit_reason": reason,
            "gross_pnl": costs["gross_pnl"],
            "total_charges": costs["total_charges"],
            "net_pnl": costs["net_pnl"],
        })

    for ts_ist, sym, row in timeline:
        bar_date = row["ist_date"]
        bar_time = ts_ist.time()

        # Day boundary reset
        if current_date != bar_date:
            # Force-close any leftover overnight (defensive)
            for leftover_sym in list(open_positions.keys()):
                _close_pos(leftover_sym, open_positions[leftover_sym]["entry_price"], "AUTO_SQUARE_OFF", ts_ist)
            current_date = bar_date
            daily_net_pnl = 0.0
            entries_today = 0
            consecutive_sl = 0
            sl_locked_symbols = set()
            last_exit_by_symbol = {}
            circuit_tripped = False

        # 1. Process exits on existing open position in this symbol
        if sym in open_positions:
            pos = open_positions[sym]
            if bar_time >= MANDATORY_SQUARE_OFF:
                _close_pos(sym, float(row["open"]), "AUTO_SQUARE_OFF", ts_ist)
                continue
            # Conservative intrabar ordering: STOP_LOSS checked before TARGET
            if float(row["low"]) <= pos["stop_loss"]:
                _close_pos(sym, pos["stop_loss"], "STOP_LOSS", ts_ist)
                continue
            if float(row["high"]) >= pos["target"]:
                _close_pos(sym, pos["target"], "TARGET", ts_ist)
                continue
            # Bearish reversal evaluated strictly from completed previous bar
            p_close = row.get("prev_close")
            p_ema50 = row.get("prev_ema50")
            p_vwap = row.get("prev_vwap")
            if row.get("prev_ist_date") == bar_date and pd.notna(p_close) and pd.notna(p_ema50) and pd.notna(p_vwap):
                if float(p_close) < float(p_ema50) and float(p_close) < float(p_vwap):
                    _close_pos(sym, float(row["open"]), "BEARISH_REVERSAL", ts_ist)
                    continue
            continue

        # 2. Entry checks (strictly causal: evaluate completed previous bar in same IST session, fill at current bar open)
        if not (TRADING_ENTRY_START <= bar_time < TRADING_ENTRY_CUTOFF):
            continue
        if row.get("prev_ist_date") != bar_date:
            continue
        if circuit_tripped:
            _record_reject("CIRCUIT_BREAKER")
            continue
        if entries_today >= MAX_ENTRIES_PER_DAY:
            _record_reject("MAX_DAILY_ENTRIES")
            continue
        if consecutive_sl >= MAX_CONSECUTIVE_SL:
            _record_reject("CONSECUTIVE_SL_HALT")
            continue
        if sym in sl_locked_symbols:
            _record_reject("SYMBOL_SL_LOCKOUT")
            continue
        if len(open_positions) >= MAX_SIMULTANEOUS_POSITIONS:
            _record_reject("MAX_SIMULTANEOUS_POSITIONS")
            continue

        last_exit = last_exit_by_symbol.get(sym)
        if last_exit is not None and (ts_ist.to_pydatetime() - last_exit).total_seconds() < COOLDOWN_MINUTES * 60:
            _record_reject("COOLDOWN_30M")
            continue

        # Extract previous completed candle indicators
        p_close = row.get("prev_close")
        p_open = row.get("prev_open")
        p_ema20 = row.get("prev_ema20")
        p_ema20_prev = row.get("prev_ema20_prev")
        p_ema50 = row.get("prev_ema50")
        p_macd = row.get("prev_macd")
        p_macd_sig = row.get("prev_macd_sig")
        p_macd_hist = row.get("prev_macd_hist")
        p_rsi = row.get("prev_rsi")
        p_rsi_prev = row.get("prev_rsi_prev")
        p_vwap = row.get("prev_vwap")
        p_vol_ratio = row.get("prev_vol_ratio")
        p_atr = row.get("prev_atr")
        p_clv = row.get("prev_clv")

        if any(pd.isna(v) for v in [p_close, p_open, p_ema20, p_ema20_prev, p_ema50, p_macd, p_macd_sig, p_rsi, p_rsi_prev, p_vwap, p_vol_ratio, p_clv]):
            continue

        entry_px = float(row["open"])
        prev_c = float(p_close)
        if entry_px <= 0 or abs(entry_px - prev_c) / prev_c > 0.005:
            _record_reject("SLIPPAGE_GUARD")
            continue

        if not (float(p_ema20) > float(p_ema50) and float(p_ema20) > float(p_ema20_prev)):
            continue
        if not (float(p_macd) > float(p_macd_sig) and float(p_macd_hist) > 0):
            continue
        if not (entry_px > float(p_vwap)):
            continue
        if not (52.0 <= float(p_rsi) <= 68.0 and float(p_rsi) > float(p_rsi_prev)):
            continue
        if not (float(p_vol_ratio) >= 1.0):
            continue
        if not (prev_c > float(p_open)):
            continue
        if not (float(p_clv) >= MIN_BUYER_STRENGTH_PCT and (100.0 - float(p_clv)) <= MAX_SELLER_STRENGTH_PCT):
            _record_reject("BUYER_PRESSURE_BELOW_80")
            continue

        eff_atr = float(p_atr) if (pd.notna(p_atr) and float(p_atr) > 0) else (entry_px * 0.004)
        risk_per_share = min(max(1.5 * eff_atr, entry_px * 0.004), entry_px * 0.008)
        stop_loss = round(entry_px - risk_per_share, 2)
        tick_sz = float(row.get("tick_size", 0.05) or 0.05)
        target = compute_target_for_net_rr(entry_px, stop_loss, min_net_rr=MIN_NET_RR_RATIO, tick_size=tick_sz)

        total_cap = INITIAL_CAPITAL + net_realized_cumulative
        qty = calculate_position_size(entry_px, stop_loss, total_cap, cash, MAX_TOTAL_LOSS_PER_TRADE)
        if qty < 1:
            _record_reject("LOSS_CAP_250_QTY_0")
            continue

        rr = evaluate_net_rr(entry_px, stop_loss, target, qty)
        if rr["net_rr_ratio"] < MIN_NET_RR_RATIO or rr["net_reward"] <= 0:
            _record_reject("NET_RR_BELOW_2_5")
            continue

        margin = round(entry_px * qty, 2)
        if allocated_margin + margin > total_cap * MAX_AGGREGATE_EXPOSURE_PCT:
            _record_reject("EXPOSURE_CAP_50")
            continue

        # Execute simulated entry
        cash = round(cash - margin, 2)
        allocated_margin = round(allocated_margin + margin, 2)
        entries_today += 1
        open_positions[sym] = {
            "entry_price": entry_px,
            "quantity": qty,
            "stop_loss": stop_loss,
            "target": target,
            "margin": margin,
            "entry_time": ts_ist.to_pydatetime(),
        }

        # Conservative intrabar check on entry bar itself
        if float(row["low"]) <= stop_loss:
            _close_pos(sym, stop_loss, "STOP_LOSS", ts_ist)
        elif float(row["high"]) >= target:
            _close_pos(sym, target, "TARGET", ts_ist)

    # Summarize metrics
    total_trades = len(closed_trades)
    wins = [t for t in closed_trades if t["net_pnl"] > 0]
    losses = [t for t in closed_trades if t["net_pnl"] < 0]
    gross_pnl = round(sum(t["gross_pnl"] for t in closed_trades), 2)
    total_charges = round(sum(t["total_charges"] for t in closed_trades), 2)
    net_pnl = round(sum(t["net_pnl"] for t in closed_trades), 2)
    win_rate = round(len(wins) / total_trades * 100.0, 1) if total_trades > 0 else 0.0

    gross_wins = sum(t["net_pnl"] for t in wins)
    gross_losses = abs(sum(t["net_pnl"] for t in losses))
    profit_factor = round(gross_wins / gross_losses, 2) if gross_losses > 0 else (999.0 if gross_wins > 0 else 0.0)

    avg_win = round(gross_wins / len(wins), 2) if wins else 0.0
    avg_loss = round(-gross_losses / len(losses), 2) if losses else 0.0

    return {
        "period": period_label,
        "trading_days": len(allowed_dates),
        "dates": [str(d) for d in sorted(allowed_dates)],
        "trade_count": total_trades,
        "winning_trades": len(wins),
        "losing_trades": len(losses),
        "win_rate_pct": win_rate,
        "gross_pnl": gross_pnl,
        "total_charges": total_charges,
        "net_pnl": net_pnl,
        "profit_factor": profit_factor,
        "max_drawdown_rs": max_dd_rs,
        "max_drawdown_pct": max_dd_pct,
        "avg_net_win": avg_win,
        "avg_net_loss": avg_loss,
        "rejection_counts": rejection_counts,
        "trades": closed_trades,
    }


def run_intraday_backtest(days: int = 30, train_fraction: float = 0.60) -> dict[str, Any]:
    """Run chronological In-Sample / Out-of-Sample intraday backtest across all eligible candidates."""
    eligible = get_intraday_eligible_candidates()
    symbol_frames: dict[str, pd.DataFrame] = {}
    coverage_rows: list[dict[str, Any]] = []
    all_dates_set = set()

    for sym, info in eligible.items():
        tick_sz = float(info.get("tick_size", 0.05) or 0.05)
        df = _prepare_symbol_bars(sym, tick_sz, days=days)
        if not df.empty:
            df = df[df["candle_ist"].dt.weekday < 5].copy()
        if not df.empty:
            symbol_frames[sym] = df
            dates_sym = sorted(df["ist_date"].dropna().unique())
            all_dates_set.update(dates_sym)
            hist_cnt = int((df["source"] == "historical").sum())
            live_cnt = int((df["source"] == "live").sum())
            coverage_rows.append({
                "symbol": sym,
                "total_5m_bars": len(df),
                "historical_5m_bars": hist_cnt,
                "live_5m_bars": live_cnt,
                "trading_days": len(dates_sym),
                "start_date": str(dates_sym[0]),
                "end_date": str(dates_sym[-1]),
            })

    sorted_dates = sorted(all_dates_set)
    split_idx = max(1, int(len(sorted_dates) * train_fraction)) if len(sorted_dates) > 1 else len(sorted_dates)
    in_sample_dates = set(sorted_dates[:split_idx])
    out_of_sample_dates = set(sorted_dates[split_idx:])

    overall_res = _run_simulation_on_dates(symbol_frames, set(sorted_dates), "OVERALL")
    in_sample_res = _run_simulation_on_dates(symbol_frames, in_sample_dates, "IN_SAMPLE")
    out_of_sample_res = _run_simulation_on_dates(symbol_frames, out_of_sample_dates, "OUT_OF_SAMPLE")

    limitations = [
        f"Total dataset spans only {len(sorted_dates)} IST trading sessions ({sorted_dates[0] if sorted_dates else 'N/A'} to {sorted_dates[-1] if sorted_dates else 'N/A'}); small sample size — not statistically conclusive.",
        "Historical 5m candles contain real volume but NO raw tick stream or 1-minute history; tick uptick/downtick flow and 1m timing confirmation are unavailable in historical replay (uses Candle CLV buying pressure proxy only).",
        "Live 5m candles record LTP tick_count (not traded share volume); source-isolated activity normalization is applied to avoid cross-source scale distortion.",
        "Simulated fills assume execution at next 5m bar open (within 0.5% slippage guard) plus 2 bps modeled slippage per leg, without order-book depth impact.",
    ]

    return {
        "eligible_symbols_count": len(eligible),
        "symbols_with_sufficient_data": len(symbol_frames),
        "total_trading_days": len(sorted_dates),
        "date_range": f"{sorted_dates[0]} to {sorted_dates[-1]}" if sorted_dates else "N/A",
        "coverage": coverage_rows,
        "in_sample": in_sample_res,
        "out_of_sample": out_of_sample_res,
        "overall": overall_res,
        "limitations": limitations,
    }
