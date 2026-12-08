"""Phase 3 Isolated Intraday Strategy Research & Walk-Forward Validation.

Strictly isolated from production `app/intraday/strategy.py`, `engine.py`,
`risk.py`, and `account.py`. Reads historical + live `candles` read-only
and never modifies any database records or activates any trading strategy.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time
from typing import Any, Callable
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from app.intraday.costs import (
    calculate_intraday_costs,
    compute_target_for_net_rr,
    evaluate_net_rr,
)
from app.intraday.eligibility import get_intraday_eligible_candidates
from app.intraday.risk import calculate_position_size
from app.intraday.strategy import calculate_intraday_indicators, load_intraday_candles

IST = ZoneInfo("Asia/Kolkata")
INITIAL_CAPITAL = 100000.0
MAX_DAILY_NET_LOSS = 1000.0
MAX_ENTRIES_PER_DAY = 3
MAX_CONSECUTIVE_SL = 2
COOLDOWN_MINUTES = 30
MAX_SIMULTANEOUS_POSITIONS = 3
MAX_AGGREGATE_EXPOSURE_PCT = 0.50
MANDATORY_SQUARE_OFF = time(15, 15)


@dataclass(frozen=True)
class StrategyConfig:
    name: str
    description: str
    entry_start: time = time(9, 30)
    entry_cutoff: time = time(14, 45)
    min_clv_pct: float = 80.0
    max_total_loss: float = 250.0
    min_net_rr: float = 2.5
    atr_sl_mult: float = 1.5
    min_sl_pct: float = 0.004
    max_sl_pct: float = 0.008
    use_bearish_reversal: bool = True
    use_trailing_be: bool = False
    min_price_filter: float = 0.0
    signal_fn_name: str = "baseline"


def _add_research_features(df: pd.DataFrame) -> pd.DataFrame:
    """Compute purely causal technical features (all indicators use bars <= i)."""
    df = calculate_intraday_indicators(df)
    h, l, c = df["high"], df["low"], df["close"]

    # ADX(14), +DI, -DI
    up_move = h.diff()
    dn_move = -l.diff()
    plus_dm = np.where((up_move > dn_move) & (up_move > 0), up_move, 0.0)
    minus_dm = np.where((dn_move > up_move) & (dn_move > 0), dn_move, 0.0)
    tr = pd.concat([h - l, (h - c.shift(1)).abs(), (l - c.shift(1)).abs()], axis=1).max(axis=1)
    atr14 = tr.ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()
    plus_di = 100.0 * pd.Series(plus_dm, index=df.index).ewm(alpha=1 / 14, adjust=False, min_periods=14).mean() / atr14.replace(0, np.nan)
    minus_di = 100.0 * pd.Series(minus_dm, index=df.index).ewm(alpha=1 / 14, adjust=False, min_periods=14).mean() / atr14.replace(0, np.nan)
    dx = 100.0 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan)
    df["adx_14"] = dx.ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()
    df["plus_di"] = plus_di
    df["minus_di"] = minus_di

    # VWAP slope over 3 bars, body ratio, rolling 6-bar high (excluding current bar for breakout check)
    df["vwap_slope_3"] = df["vwap"] - df["vwap"].shift(3)
    rng = (h - l).replace(0, np.nan)
    df["body_ratio"] = (c - df["open"]).abs() / rng
    df["roll_high_6"] = h.shift(1).rolling(6, min_periods=6).max()

    # Opening Range High (09:15 - 09:45 IST strictly causal per day: running max during 09:15-09:40 bars, fixed after 09:45)
    ist_times = df["candle_ist"].dt.time
    is_orb_bar = (ist_times >= time(9, 15)) & (ist_times < time(9, 45))
    df["_orb_hi_cand"] = np.where(is_orb_bar, df["high"], np.nan)
    df["orb_high"] = df.groupby("ist_date", sort=False)["_orb_hi_cand"].cummax().ffill()
    df = df.drop(columns=["_orb_hi_cand"])

    # Session open price for daily market condition tagging
    df["day_open"] = df.groupby("ist_date", sort=False)["open"].transform("first")

    # Shift all signal features by 1 so bar i checks ONLY completed bar i-1 before filling at bar i.open
    cols_to_shift = [
        "close", "open", "high", "low", "ema_20", "ema_20_prev", "ema_50",
        "macd", "macd_signal", "macd_hist", "rsi_14", "rsi_prev", "vwap",
        "vol_ratio", "atr_14", "clv_buying_pct", "ist_date",
        "adx_14", "plus_di", "minus_di", "vwap_slope_3", "body_ratio", "roll_high_6", "orb_high",
    ]
    for col in cols_to_shift:
        df[f"p_{col}"] = df[col].shift(1)

    return df


def prepare_research_dataset(days: int = 30, exclude_incomplete_today: bool = True) -> tuple[dict[str, pd.DataFrame], list]:
    """Load eligible EQ candidate candles and compute causal research features."""
    eligible = get_intraday_eligible_candidates()
    frames: dict[str, pd.DataFrame] = {}
    all_dates = set()

    for sym, info in eligible.items():
        df_5m = load_intraday_candles(sym, interval="5min", days=days)
        if df_5m.empty or len(df_5m) < 55:
            continue
        df = _add_research_features(df_5m)
        df = df[df["candle_ist"].dt.day_of_week < 5].copy()
        if exclude_incomplete_today:
            # Exclude incomplete sessions with < 60 bars (~5h of 5m candles)
            day_counts = df.groupby("ist_date")["close"].count()
            complete_days = set(day_counts[day_counts >= 60].index)
            df = df[df["ist_date"].isin(complete_days)].copy()
        if not df.empty:
            df["symbol"] = sym
            df["tick_size"] = float(info.get("tick_size", 0.05) or 0.05)
            frames[sym] = df
            all_dates.update(df["ist_date"].dropna().unique())

    return frames, sorted(all_dates)


def _check_entry_signal(cfg: StrategyConfig, row: dict[str, Any], entry_px: float) -> tuple[bool, str]:
    """Evaluate isolated candidate signal rules on completed previous bar row."""
    p_close = row.get("p_close")
    p_open = row.get("p_open")
    p_low = row.get("p_low")
    p_ema20 = row.get("p_ema_20")
    p_ema20_prev = row.get("p_ema_20_prev")
    p_ema50 = row.get("p_ema_50")
    p_macd = row.get("p_macd")
    p_macd_sig = row.get("p_macd_signal")
    p_macd_hist = row.get("p_macd_hist")
    p_rsi = row.get("p_rsi_14")
    p_rsi_prev = row.get("p_rsi_prev")
    p_vwap = row.get("p_vwap")
    p_vol_ratio = row.get("p_vol_ratio")
    p_atr = row.get("p_atr_14")
    p_clv = row.get("p_clv_buying_pct")
    p_adx = row.get("p_adx_14")
    p_plus_di = row.get("p_plus_di")
    p_minus_di = row.get("p_minus_di")
    p_vwap_slope = row.get("p_vwap_slope_3")
    p_body_ratio = row.get("p_body_ratio")
    p_roll_high_6 = row.get("p_roll_high_6")
    p_orb_high = row.get("p_orb_high")

    core_vals = [p_close, p_open, p_ema20, p_ema20_prev, p_ema50, p_macd, p_macd_sig, p_rsi, p_rsi_prev, p_vwap, p_vol_ratio, p_atr, p_clv]
    if any(pd.isna(v) for v in core_vals):
        return False, "WARMUP"

    prev_c = float(p_close)
    if entry_px <= 0 or abs(entry_px - prev_c) / prev_c > 0.005:
        return False, "SLIPPAGE_GUARD"
    if cfg.min_price_filter > 0 and entry_px < cfg.min_price_filter:
        return False, "PRICE_FILTER"

    atr_val = float(p_atr) if float(p_atr) > 0 else entry_px * 0.004
    dist_ema20_atr = (entry_px - float(p_ema20)) / atr_val

    mode = cfg.signal_fn_name

    if mode == "baseline":
        ok = (
            float(p_ema20) > float(p_ema50)
            and float(p_ema20) > float(p_ema20_prev)
            and float(p_macd) > float(p_macd_sig)
            and float(p_macd_hist) > 0
            and entry_px > float(p_vwap)
            and 52.0 <= float(p_rsi) <= 68.0
            and float(p_rsi) > float(p_rsi_prev)
            and float(p_vol_ratio) >= 1.0
            and prev_c > float(p_open)
            and float(p_clv) >= cfg.min_clv_pct
        )
        return ok, "OK" if ok else "SIGNAL_GATE"

    if mode == "anti_chase_pullback":
        # Uptrend + rising VWAP, but buy pullback/bounce near EMA20 rather than stretched breakouts
        if pd.isna(p_adx) or pd.isna(p_vwap_slope):
            return False, "WARMUP"
        ok = (
            float(p_ema20) > float(p_ema50)
            and float(p_adx) >= 18.0
            and float(p_vwap_slope) > 0
            and entry_px > float(p_vwap)
            and float(p_low) <= float(p_ema20) * 1.003
            and 0.0 <= dist_ema20_atr <= 1.2
            and 45.0 <= float(p_rsi) <= 62.0
            and float(p_rsi) > float(p_rsi_prev)
            and prev_c > float(p_open)
            and float(p_clv) >= cfg.min_clv_pct
        )
        return ok, "OK" if ok else "SIGNAL_GATE"

    if mode == "orb_breakout":
        if pd.isna(p_orb_high) or pd.isna(p_adx) or pd.isna(p_vwap_slope):
            return False, "WARMUP"
        ok = (
            float(p_ema20) > float(p_ema50)
            and float(p_adx) >= 20.0
            and float(p_vwap_slope) > 0
            and prev_c > float(p_orb_high)
            and entry_px > float(p_vwap)
            and float(p_vol_ratio) >= 1.25
            and 52.0 <= float(p_rsi) <= 68.0
            and float(p_clv) >= cfg.min_clv_pct
            and dist_ema20_atr <= 1.8
        )
        return ok, "OK" if ok else "SIGNAL_GATE"

    if mode == "regime_early_antichase":
        if pd.isna(p_adx) or pd.isna(p_plus_di) or pd.isna(p_minus_di) or pd.isna(p_vwap_slope):
            return False, "WARMUP"
        ok = (
            float(p_ema20) > float(p_ema50)
            and float(p_ema20) > float(p_ema20_prev)
            and float(p_adx) >= 22.0
            and float(p_plus_di) > float(p_minus_di)
            and (atr_val / entry_px) >= 0.004
            and float(p_vwap_slope) > 0
            and float(p_macd) > float(p_macd_sig)
            and entry_px > float(p_vwap)
            and dist_ema20_atr <= 1.5
            and 50.0 <= float(p_rsi) <= 65.0
            and float(p_rsi) > float(p_rsi_prev)
            and float(p_vol_ratio) >= 1.1
            and prev_c > float(p_open)
            and float(p_clv) >= cfg.min_clv_pct
        )
        return ok, "OK" if ok else "SIGNAL_GATE"

    if mode == "mean_reversion_dip":
        # Intraday dip below EMA20/VWAP that hooks back up in non-downtrend regime
        if pd.isna(p_body_ratio):
            return False, "WARMUP"
        ok = (
            float(p_ema20) >= float(p_ema50) * 0.996
            and prev_c < float(p_ema20)
            and (float(p_ema20) - prev_c) >= 0.6 * atr_val
            and 32.0 <= float(p_rsi) <= 46.0
            and float(p_rsi) > float(p_rsi_prev)
            and prev_c > float(p_open)
            and float(p_body_ratio) >= 0.50
            and float(p_clv) >= cfg.min_clv_pct
            and float(p_vol_ratio) >= 1.1
        )
        return ok, "OK" if ok else "SIGNAL_GATE"

    if mode == "roll6_breakout_clean":
        if pd.isna(p_roll_high_6) or pd.isna(p_adx) or pd.isna(p_body_ratio):
            return False, "WARMUP"
        ok = (
            float(p_ema20) > float(p_ema50)
            and float(p_adx) >= 20.0
            and prev_c > float(p_roll_high_6)
            and entry_px > float(p_vwap)
            and float(p_vol_ratio) >= 1.3
            and float(p_body_ratio) >= 0.55
            and float(p_clv) >= cfg.min_clv_pct
            and dist_ema20_atr <= 1.5
        )
        return ok, "OK" if ok else "SIGNAL_GATE"

    return False, "UNKNOWN_MODE"


def run_candidate_on_dates(
    cfg: StrategyConfig,
    frames: dict[str, pd.DataFrame],
    allowed_dates: set,
    period_label: str,
) -> dict[str, Any]:
    """Run causal simulation with exact Indian costs and all Phase 2 portfolio controls."""
    if not allowed_dates:
        return {"period": period_label, "strategy": cfg.name, "trade_count": 0}

    timeline = []
    for sym, df in frames.items():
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

    current_date = None
    daily_net_pnl = 0.0
    entries_today = 0
    consecutive_sl = 0
    sl_locked_symbols: set[str] = set()
    last_exit_by_symbol: dict[str, datetime] = {}
    circuit_tripped = False

    def _close_pos(sym: str, exit_px: float, reason: str, ts_ist: datetime, regime_adx: float | None, regime_trend: str) -> None:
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
            "exit_reason": reason,
            "gross_pnl": costs["gross_pnl"],
            "total_charges": costs["total_charges"],
            "net_pnl": costs["net_pnl"],
            "adx_regime": pos["entry_adx_regime"],
            "trend_regime": pos["entry_trend_regime"],
        })

    for ts_ist, sym, row in timeline:
        bar_date = row["ist_date"]
        bar_time = ts_ist.time()

        if current_date != bar_date:
            for leftover_sym in list(open_positions.keys()):
                _close_pos(leftover_sym, open_positions[leftover_sym]["entry_price"], "AUTO_SQUARE_OFF", ts_ist, None, "UNKNOWN")
            current_date = bar_date
            daily_net_pnl = 0.0
            entries_today = 0
            consecutive_sl = 0
            sl_locked_symbols = set()
            last_exit_by_symbol = {}
            circuit_tripped = False

        if sym in open_positions:
            pos = open_positions[sym]
            if bar_time >= MANDATORY_SQUARE_OFF:
                _close_pos(sym, float(row["open"]), "AUTO_SQUARE_OFF", ts_ist, None, "")
                continue
            if float(row["low"]) <= pos["stop_loss"]:
                _close_pos(sym, pos["stop_loss"], "STOP_LOSS", ts_ist, None, "")
                continue
            if float(row["high"]) >= pos["target"]:
                _close_pos(sym, pos["target"], "TARGET", ts_ist, None, "")
                continue

            # Optional trailing breakeven at +1.0R
            if cfg.use_trailing_be:
                one_r_price = pos["entry_price"] + pos["risk_per_share"]
                if float(row["high"]) >= one_r_price:
                    be_floor = round(pos["entry_price"] + pos["cost_per_share"] + 0.05, 2)
                    if pos["stop_loss"] < be_floor:
                        pos["stop_loss"] = be_floor
                # Trail 1.5*ATR below high once beyond +1.5R
                trail_floor = round(float(row["high"]) - 1.5 * pos["atr"], 2)
                if float(row["high"]) >= pos["entry_price"] + 1.5 * pos["risk_per_share"] and trail_floor > pos["stop_loss"]:
                    pos["stop_loss"] = trail_floor

            if cfg.use_bearish_reversal:
                p_close = row.get("p_close")
                p_ema50 = row.get("p_ema_50")
                p_vwap = row.get("p_vwap")
                if row.get("p_ist_date") == bar_date and pd.notna(p_close) and pd.notna(p_ema50) and pd.notna(p_vwap):
                    if float(p_close) < float(p_ema50) and float(p_close) < float(p_vwap):
                        _close_pos(sym, float(row["open"]), "BEARISH_REVERSAL", ts_ist, None, "")
                        continue
            continue

        if not (cfg.entry_start <= bar_time < cfg.entry_cutoff):
            continue
        if row.get("p_ist_date") != bar_date:
            continue
        if circuit_tripped or entries_today >= MAX_ENTRIES_PER_DAY or consecutive_sl >= MAX_CONSECUTIVE_SL:
            continue
        if sym in sl_locked_symbols or len(open_positions) >= MAX_SIMULTANEOUS_POSITIONS:
            continue

        last_exit = last_exit_by_symbol.get(sym)
        if last_exit is not None and (ts_ist.to_pydatetime() - last_exit).total_seconds() < COOLDOWN_MINUTES * 60:
            continue

        entry_px = float(row["open"])
        ok, _ = _check_entry_signal(cfg, row, entry_px)
        if not ok:
            continue

        p_atr = row.get("p_atr_14")
        eff_atr = float(p_atr) if (pd.notna(p_atr) and float(p_atr) > 0) else (entry_px * 0.004)
        rps = min(max(cfg.atr_sl_mult * eff_atr, entry_px * cfg.min_sl_pct), entry_px * cfg.max_sl_pct)
        stop_loss = round(entry_px - rps, 2)
        tick_sz = float(row.get("tick_size", 0.05) or 0.05)
        target = compute_target_for_net_rr(entry_px, stop_loss, min_net_rr=cfg.min_net_rr, tick_size=tick_sz)

        total_cap = INITIAL_CAPITAL + net_realized_cumulative
        qty = calculate_position_size(entry_px, stop_loss, total_cap, cash, cfg.max_total_loss)
        if qty < 1:
            continue

        rr = evaluate_net_rr(entry_px, stop_loss, target, qty)
        if rr["net_rr_ratio"] < cfg.min_net_rr or rr["net_reward"] <= 0:
            continue

        margin = round(entry_px * qty, 2)
        if allocated_margin + margin > total_cap * MAX_AGGREGATE_EXPOSURE_PCT:
            continue

        adx_val = float(row.get("p_adx_14") or 0.0) if pd.notna(row.get("p_adx_14")) else 0.0
        adx_regime = "TRENDING(ADX>=22)" if adx_val >= 22.0 else "SIDEWAYS(ADX<22)"
        p_ema20 = float(row.get("p_ema_20") or 0.0)
        p_ema50 = float(row.get("p_ema_50") or 0.0)
        trend_regime = "UPTREND(EMA20>50)" if p_ema20 > p_ema50 else "COUNTERTREND(EMA20<=50)"

        est_costs = calculate_intraday_costs(entry_px, entry_px, qty)["total_charges"]
        cash = round(cash - margin, 2)
        allocated_margin = round(allocated_margin + margin, 2)
        entries_today += 1
        open_positions[sym] = {
            "entry_price": entry_px,
            "quantity": qty,
            "stop_loss": stop_loss,
            "target": target,
            "margin": margin,
            "risk_per_share": rps,
            "atr": eff_atr,
            "cost_per_share": est_costs / qty,
            "entry_adx_regime": adx_regime,
            "entry_trend_regime": trend_regime,
        }

        if float(row["low"]) <= stop_loss:
            _close_pos(sym, stop_loss, "STOP_LOSS", ts_ist, None, "")
        elif float(row["high"]) >= target:
            _close_pos(sym, target, "TARGET", ts_ist, None, "")

    # Compile required metrics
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
    expectancy = round(net_pnl / total_trades, 2) if total_trades > 0 else 0.0

    # Max consecutive losses
    max_consec_losses = 0
    cur_consec = 0
    for t in closed_trades:
        if t["net_pnl"] < 0:
            cur_consec += 1
            max_consec_losses = max(max_consec_losses, cur_consec)
        else:
            cur_consec = 0

    trading_days = len(allowed_dates)
    trade_freq = round(total_trades / trading_days, 2) if trading_days > 0 else 0.0

    # Breakdown by symbol & market condition
    by_symbol: dict[str, dict[str, Any]] = {}
    by_condition: dict[str, dict[str, Any]] = {}
    for t in closed_trades:
        s = t["symbol"]
        rec = by_symbol.setdefault(s, {"trades": 0, "wins": 0, "net_pnl": 0.0, "charges": 0.0})
        rec["trades"] += 1
        rec["wins"] += 1 if t["net_pnl"] > 0 else 0
        rec["net_pnl"] = round(rec["net_pnl"] + t["net_pnl"], 2)
        rec["charges"] = round(rec["charges"] + t["total_charges"], 2)

        cond = f"{t['adx_regime']} | {t['trend_regime']}"
        crec = by_condition.setdefault(cond, {"trades": 0, "wins": 0, "net_pnl": 0.0})
        crec["trades"] += 1
        crec["wins"] += 1 if t["net_pnl"] > 0 else 0
        crec["net_pnl"] = round(crec["net_pnl"] + t["net_pnl"], 2)

    return {
        "strategy": cfg.name,
        "description": cfg.description,
        "period": period_label,
        "trading_days": trading_days,
        "trade_count": total_trades,
        "trade_frequency_per_day": trade_freq,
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
        "expectancy_per_trade": expectancy,
        "max_consecutive_losses": max_consec_losses,
        "by_symbol": by_symbol,
        "by_market_condition": by_condition,
    }


def get_candidate_strategies() -> list[StrategyConfig]:
    """Return controlled candidate strategies for Phase 3 research."""
    return [
        StrategyConfig(
            name="B0_Phase2_Baseline",
            description="Phase 2 production baseline (EMA20>50 rising, MACD>Sig>0, RSI[52,68] rising, CLV>=80%, SL 1.5*ATR [0.4-0.8%], 1:2.5 net R:R)",
            signal_fn_name="baseline",
        ),
        StrategyConfig(
            name="C1_AntiChase_Pullback",
            description="Pullback bounce near EMA20 in ADX>=18 uptrend + rising VWAP, RSI[45,62] rising, CLV>=70%, no BearishReversal",
            entry_start=time(9, 45),
            entry_cutoff=time(13, 30),
            min_clv_pct=70.0,
            use_bearish_reversal=False,
            signal_fn_name="anti_chase_pullback",
        ),
        StrategyConfig(
            name="C2_ORB_Breakout_Retest",
            description="30m Opening Range Breakout (>ORB_High) after 09:45 IST, ADX>=20, Vol>=1.25x, CLV>=75%, VWAP slope>0, trailing BE",
            entry_start=time(9, 50),
            entry_cutoff=time(13, 30),
            min_clv_pct=75.0,
            use_bearish_reversal=False,
            use_trailing_be=True,
            signal_fn_name="orb_breakout",
        ),
        StrategyConfig(
            name="C3_Regime_EarlySession_2_5R",
            description="Strict trending regime (ADX>=22, +DI>-DI, ATR>=0.4%, VWAP slope>0, anti-chase <=1.5ATR) 09:45-13:00 IST, 1:2.5 net R:R",
            entry_start=time(9, 45),
            entry_cutoff=time(13, 0),
            min_clv_pct=80.0,
            use_bearish_reversal=False,
            signal_fn_name="regime_early_antichase",
        ),
        StrategyConfig(
            name="C4_WiderATR_SL_2_5R_Trail",
            description="Wider 2.0*ATR SL [0.8-1.4%] under strict Rs 250 loss cap + 1:2.5 net R:R + trailing BE + regime/early filter",
            entry_start=time(9, 45),
            entry_cutoff=time(13, 0),
            min_clv_pct=75.0,
            atr_sl_mult=2.0,
            min_sl_pct=0.008,
            max_sl_pct=0.014,
            min_net_rr=2.5,
            use_bearish_reversal=False,
            use_trailing_be=True,
            signal_fn_name="regime_early_antichase",
        ),
        StrategyConfig(
            name="C5_WiderATR_SL_1_8R_Trail",
            description="Same regime/early filter + wider 2.0*ATR SL [0.8-1.4%] + achievable 1:1.8 net R:R + trailing BE",
            entry_start=time(9, 45),
            entry_cutoff=time(13, 0),
            min_clv_pct=75.0,
            atr_sl_mult=2.0,
            min_sl_pct=0.008,
            max_sl_pct=0.014,
            min_net_rr=1.8,
            use_bearish_reversal=False,
            use_trailing_be=True,
            signal_fn_name="regime_early_antichase",
        ),
        StrategyConfig(
            name="C6_MeanReversion_Dip_1_8R",
            description="Intraday pullback/mean-reversion dip (RSI[32,46] hook up below EMA20, bullish CLV>=75%, Vol>=1.1x) 10:00-14:00 IST",
            entry_start=time(10, 0),
            entry_cutoff=time(14, 0),
            min_clv_pct=75.0,
            atr_sl_mult=1.5,
            min_sl_pct=0.005,
            max_sl_pct=0.010,
            min_net_rr=1.8,
            use_bearish_reversal=False,
            use_trailing_be=True,
            signal_fn_name="mean_reversion_dip",
        ),
        StrategyConfig(
            name="C7_Roll6_Breakout_Trail",
            description="6-bar high breakout with ADX>=20, Vol>=1.3x, Body>=55%, CLV>=75%, 09:45-13:30 IST, trailing BE, 1:2.0 net R:R",
            entry_start=time(9, 45),
            entry_cutoff=time(13, 30),
            min_clv_pct=75.0,
            atr_sl_mult=1.8,
            min_sl_pct=0.006,
            max_sl_pct=0.012,
            min_net_rr=2.0,
            use_bearish_reversal=False,
            use_trailing_be=True,
            signal_fn_name="roll6_breakout_clean",
        ),
    ]


def run_walk_forward_research(days: int = 30) -> dict[str, Any]:
    """Run strict chronological Train / Validation / Untouched OOS + Rolling Walk-Forward evaluation."""
    frames, dates = prepare_research_dataset(days=days, exclude_incomplete_today=True)
    n_days = len(dates)

    # Chronological 3-way split (e.g. 6 train / 4 val / 4 OOS for 14 sessions)
    t_end = max(1, int(n_days * 0.43))
    v_end = max(t_end + 1, int(n_days * 0.72))
    train_dates = set(dates[:t_end])
    val_dates = set(dates[t_end:v_end])
    oos_dates = set(dates[v_end:])

    # Rolling walk-forward windows across the 14 days
    wf_windows = [
        ("WF_1", set(dates[4:8]) if n_days >= 8 else set()),
        ("WF_2", set(dates[8:11]) if n_days >= 11 else set()),
        ("WF_3", set(dates[11:]) if n_days >= 12 else set()),
    ]

    results = []
    for cfg in get_candidate_strategies():
        train_res = run_candidate_on_dates(cfg, frames, train_dates, "TRAIN")
        val_res = run_candidate_on_dates(cfg, frames, val_dates, "VALIDATION")
        oos_res = run_candidate_on_dates(cfg, frames, oos_dates, "UNTOUCHED_OOS")
        overall_res = run_candidate_on_dates(cfg, frames, set(dates), "OVERALL")
        wf_res = [
            run_candidate_on_dates(cfg, frames, w_dates, w_name)
            for w_name, w_dates in wf_windows if w_dates
        ]
        results.append({
            "name": cfg.name,
            "description": cfg.description,
            "train": train_res,
            "validation": val_res,
            "oos": oos_res,
            "overall": overall_res,
            "walk_forward": wf_res,
        })

    return {
        "total_complete_sessions": n_days,
        "dates": [str(d) for d in dates],
        "split": {
            "train": [str(d) for d in sorted(train_dates)],
            "validation": [str(d) for d in sorted(val_dates)],
            "untouched_oos": [str(d) for d in sorted(oos_dates)],
        },
        "strategies": results,
    }
