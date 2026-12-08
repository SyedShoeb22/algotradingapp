"""Phase 5 Isolated Research-Only Backtester & Robustness Validator.

Strictly isolated from production `app/intraday/*`, `algo_trading.db`, live
WebSocket collectors, and candidate configs. Reads only validated Parquet data
under `research_data/nifty50_5min/` and `research_data/nifty50_1min/` and
writes outputs strictly under `research_data/phase5/`.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict, dataclass
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from app.core.config import BASE_DIR, SCRIP_MASTER_FILE
from app.intraday.costs import (
    DEFAULT_SLIPPAGE_PCT,
    calculate_intraday_costs,
    compute_target_for_net_rr,
)
from app.intraday.research import StrategyConfig, _add_research_features, _check_entry_signal
from app.intraday.risk import MAX_SINGLE_STOCK_ALLOCATION_PCT
from app.research.nifty50 import resolve_nifty50_universe

IST = ZoneInfo("Asia/Kolkata")
UTC = timezone.utc

DEFAULT_1M_DIR = BASE_DIR / "research_data" / "nifty50_1min"
DEFAULT_5M_DIR = BASE_DIR / "research_data" / "nifty50_5min"
DEFAULT_PHASE5_DIR = BASE_DIR / "research_data" / "phase5"

INITIAL_CAPITAL = 100000.0
MAX_TOTAL_LOSS_PER_TRADE = 250.0
MAX_DAILY_NET_LOSS = 1000.0
MAX_ENTRIES_PER_DAY = 3
MAX_CONSECUTIVE_SL = 2
COOLDOWN_MINUTES = 30
MAX_SIMULTANEOUS_POSITIONS = 3
MAX_AGGREGATE_EXPOSURE_PCT = 0.50
CAS_LAST_5M_BAR_TIME = time(15, 10)
MANDATORY_SQUARE_OFF = time(15, 15)

PHASE5_PARTITIONS: dict[str, tuple[date, date]] = {
    "TRAINING": (date(2026, 9, 7), date(2026, 10, 21)),
    "VALIDATION": (date(2026, 10, 22), date(2026, 11, 12)),
    "PREVIOUSLY_OBSERVED_HISTORICAL_EVALUATION": (date(2026, 11, 13), date(2026, 12, 4)),
    "COMBINED": (date(2026, 9, 7), date(2026, 12, 4)),
}

PHASE3_OVERLAP_DATES = {
    "2026-11-11", "2026-11-12", "2026-11-13", "2026-11-16", "2026-11-17",
    "2026-11-18", "2026-11-19", "2026-11-20", "2026-11-23", "2026-11-25",
    "2026-11-26", "2026-11-27", "2026-11-30", "2026-12-01",
}


@dataclass(frozen=True)
class SimExecutionParams:
    slippage_pct: float = DEFAULT_SLIPPAGE_PCT
    cost_multiplier: float = 1.0
    use_1m_disambiguation: bool = True
    min_trade_count_threshold: int = 30


def get_phase5_strategies() -> tuple[StrategyConfig, list[StrategyConfig]]:
    """Return fixed B0_Phase2_Baseline and separately labeled Phase 3 benchmark variants."""
    b0 = StrategyConfig(
        name="B0_Phase2_Baseline",
        description="Fixed Phase 2 baseline (EMA20>50 rising, MACD>Sig>0, RSI[52,68] rising, CLV>=80%, SL 1.5*ATR [0.4-0.8%], 1:2.5 net R:R, BearishReversal)",
        signal_fn_name="baseline",
    )
    phase3_variants = [
        StrategyConfig(
            name="C1_AntiChase_Pullback",
            description="[Prior Phase 3 Variant] Pullback bounce near EMA20 in ADX>=18 uptrend + rising VWAP, RSI[45,62] rising, CLV>=70%, no BearishReversal",
            entry_start=time(9, 45),
            entry_cutoff=time(13, 30),
            min_clv_pct=70.0,
            use_bearish_reversal=False,
            signal_fn_name="anti_chase_pullback",
        ),
        StrategyConfig(
            name="C2_ORB_Breakout_Retest",
            description="[Prior Phase 3 Variant] 30m ORB breakout after 09:50 IST, ADX>=20, Vol>=1.25x, CLV>=75%, VWAP slope>0, trailing BE",
            entry_start=time(9, 50),
            entry_cutoff=time(13, 30),
            min_clv_pct=75.0,
            use_bearish_reversal=False,
            use_trailing_be=True,
            signal_fn_name="orb_breakout",
        ),
        StrategyConfig(
            name="C3_Regime_EarlySession_2_5R",
            description="[Prior Phase 3 Variant] Trending regime (ADX>=22, +DI>-DI, ATR>=0.4%, VWAP slope>0, <=1.5ATR) 09:45-13:00 IST, 1:2.5 net R:R",
            entry_start=time(9, 45),
            entry_cutoff=time(13, 0),
            min_clv_pct=80.0,
            use_bearish_reversal=False,
            signal_fn_name="regime_early_antichase",
        ),
        StrategyConfig(
            name="C4_WiderATR_SL_2_5R_Trail",
            description="[Prior Phase 3 Variant] 2.0*ATR SL [0.8-1.4%], 1:2.5 net R:R, trailing BE, regime/early filter",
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
            description="[Prior Phase 3 Variant] 2.0*ATR SL [0.8-1.4%], 1:1.8 net R:R, trailing BE, regime/early filter",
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
            description="[Prior Phase 3 Variant] Mean-reversion dip (RSI[32,46] hook up below EMA20, CLV>=75%, Vol>=1.1x) 10:00-14:00 IST",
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
            description="[Prior Phase 3 Variant] 6-bar high breakout, ADX>=20, Vol>=1.3x, Body>=55%, CLV>=75%, trailing BE, 1:2.0 net R:R",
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
    return b0, phase3_variants


def _calc_scaled_costs(
    buy_price: float,
    sell_price: float,
    quantity: int,
    exec_params: SimExecutionParams,
) -> dict[str, Any]:
    c = calculate_intraday_costs(
        buy_price=buy_price,
        sell_price=sell_price,
        quantity=quantity,
        slippage_pct=exec_params.slippage_pct,
    )
    if exec_params.cost_multiplier == 1.0:
        return c

    non_slippage = round(
        (c["brokerage"] + c["stt"] + c["exchange_charges"] + c["sebi_charges"] + c["gst"] + c["stamp_duty"])
        * exec_params.cost_multiplier,
        2,
    )
    total_charges = round(non_slippage + c["slippage_cost"], 2)
    net_pnl = round(c["gross_pnl"] - total_charges, 2)
    out = dict(c)
    out["total_charges"] = total_charges
    out["net_pnl"] = net_pnl
    return out


def _size_position_for_exec(
    entry_price: float,
    stop_loss_price: float,
    capital: float,
    available_cash: float,
    max_total_loss: float,
    exec_params: SimExecutionParams,
) -> int:
    if entry_price <= 0 or stop_loss_price >= entry_price or capital <= 0 or available_cash <= 0:
        return 0
    rps = entry_price - stop_loss_price
    if rps <= 0:
        return 0

    shares_by_risk = int(max_total_loss / rps)
    shares_by_alloc = int((capital * MAX_SINGLE_STOCK_ALLOCATION_PCT) / entry_price)
    shares_by_cash = int(available_cash / entry_price)
    qty = max(0, min(shares_by_risk, shares_by_alloc, shares_by_cash))
    while qty > 0:
        sl_loss = max(0.0, -_calc_scaled_costs(entry_price, stop_loss_price, qty, exec_params)["net_pnl"])
        if sl_loss <= max_total_loss:
            break
        qty -= 1
    return max(0, qty)


def _evaluate_rr_for_exec(
    entry_price: float,
    stop_loss_price: float,
    target_price: float,
    quantity: int,
    exec_params: SimExecutionParams,
) -> dict[str, float]:
    if quantity <= 0 or entry_price <= 0 or stop_loss_price >= entry_price or target_price <= entry_price:
        return {"net_risk": 0.0, "net_reward": 0.0, "net_rr_ratio": 0.0}
    net_risk = round(max(0.0, -_calc_scaled_costs(entry_price, stop_loss_price, quantity, exec_params)["net_pnl"]), 2)
    net_reward = round(_calc_scaled_costs(entry_price, target_price, quantity, exec_params)["net_pnl"], 2)
    ratio = round(net_reward / net_risk, 4) if net_risk > 0 else 0.0
    return {"net_risk": net_risk, "net_reward": net_reward, "net_rr_ratio": ratio}


def _compute_target_for_exec(
    entry_price: float,
    stop_loss_price: float,
    quantity: int,
    min_net_rr: float,
    tick_size: float,
    exec_params: SimExecutionParams,
) -> float:
    candidate = compute_target_for_net_rr(
        entry_price, stop_loss_price, quantity=quantity,
        min_net_rr=min_net_rr, tick_size=tick_size, slippage_pct=exec_params.slippage_pct,
    )
    if exec_params.cost_multiplier == 1.0:
        return candidate
    step = tick_size if tick_size > 0 else 0.05
    for _ in range(500):
        rr = _evaluate_rr_for_exec(entry_price, stop_loss_price, candidate, quantity, exec_params)
        if rr["net_rr_ratio"] >= min_net_rr and rr["net_reward"] > 0:
            break
        candidate = round(candidate + step, 2)
    return candidate

class Lazy1mBucketStore:
    """Memory-lean lazy 1-minute bucket lookup backed by monthly Parquet partitions."""

    def __init__(self, dir_1m: Path = DEFAULT_1M_DIR) -> None:
        self.candles_1m_dir = dir_1m / "candles"
        self._cache: dict[tuple[str, int, int], dict[pd.Timestamp, list[tuple[pd.Timestamp, float, float]]]] = {}

    def get(self, key: tuple[str, pd.Timestamp], default=None):
        sym, b_ts = key
        ym = (sym, int(b_ts.year), int(b_ts.month))
        if ym not in self._cache:
            part = self.candles_1m_dir / f"symbol={sym}" / f"year={ym[1]}" / f"month={ym[2]:02d}" / "part-0.parquet"
            bucket_map: dict[pd.Timestamp, list[tuple[pd.Timestamp, float, float]]] = {}
            if part.exists():
                df1 = pq.read_table(part, columns=["exchange_timestamp", "high", "low"]).to_pandas()
                df1 = df1.sort_values("exchange_timestamp").drop_duplicates(subset=["exchange_timestamp"])
                ts1 = pd.to_datetime(df1["exchange_timestamp"]).dt.tz_convert(IST)
                df1["_ts"] = ts1
                df1["_bucket"] = ts1.dt.floor("5min")
                for bt, grp in df1.groupby("_bucket", sort=False):
                    bucket_map[bt] = [
                        (r_ts, float(r_high), float(r_low))
                        for r_ts, r_high, r_low in zip(grp["_ts"], grp["high"], grp["low"])
                    ]
            self._cache[ym] = bucket_map
        return self._cache[ym].get(b_ts, default)


def load_phase5_parquet_datasets(
    *,
    dir_5m: Path = DEFAULT_5M_DIR,
    dir_1m: Path = DEFAULT_1M_DIR,
    master_file: Path = SCRIP_MASTER_FILE,
    equity_l_file: Path = BASE_DIR / "data" / "EQUITY_L.csv",
) -> tuple[dict[str, pd.DataFrame], Lazy1mBucketStore, list[date]]:
    universe = resolve_nifty50_universe(master_file=master_file, equity_l_file=equity_l_file)
    tick_map = {inst["symbol"]: float(inst.get("tick_size", 0.05) or 0.05) for inst in universe["instruments"]}

    frames_5m: dict[str, pd.DataFrame] = {}
    all_dates: set[date] = set()
    candles_5m_dir = dir_5m / "candles"

    keep_cols = [
        "symbol", "tick_size", "candle_ist", "ist_date", "open", "high", "low", "close", "day_open",
        "p_close", "p_open", "p_high", "p_low", "p_ema_20", "p_ema_20_prev", "p_ema_50",
        "p_macd", "p_macd_signal", "p_macd_hist", "p_rsi_14", "p_rsi_prev", "p_vwap",
        "p_vol_ratio", "p_atr_14", "p_clv_buying_pct", "p_ist_date",
        "p_adx_14", "p_plus_di", "p_minus_di", "p_vwap_slope_3", "p_body_ratio", "p_roll_high_6", "p_orb_high",
    ]

    for sym_dir in sorted(candles_5m_dir.glob("symbol=*")):
        sym = sym_dir.name.split("symbol=", 1)[1]
        files_5m = sorted(sym_dir.rglob("*.parquet"))
        if not files_5m:
            continue
        df5 = pd.concat([pq.read_table(f).to_pandas() for f in files_5m], ignore_index=True)
        df5 = df5.sort_values("exchange_timestamp").drop_duplicates(subset=["symbol", "exchange_timestamp"]).reset_index(drop=True)
        df5["candle_start"] = pd.to_datetime(df5["exchange_timestamp"]).dt.tz_convert(IST)
        df5["tick_count"] = 0
        df5 = _add_research_features(df5)
        df5["symbol"] = sym
        df5["tick_size"] = tick_map.get(sym, 0.05)
        frames_5m[sym] = df5[keep_cols].copy()
        all_dates.update(df5["ist_date"].dropna().unique())

    return frames_5m, Lazy1mBucketStore(dir_1m=dir_1m), sorted(all_dates)


def _resolve_sl_target_in_bar(
    sym: str,
    bucket_ist: pd.Timestamp,
    bar_high: float,
    bar_low: float,
    stop_loss: float,
    target: float,
    bars_1m_lookup: dict[tuple[str, pd.Timestamp], list[tuple[pd.Timestamp, float, float]]],
    use_1m_disambiguation: bool,
) -> tuple[str | None, float | None, datetime | None, bool]:
    hit_sl = bar_low <= stop_loss
    hit_tgt = bar_high >= target

    if not hit_sl and not hit_tgt:
        return None, None, None, False
    if hit_sl and not hit_tgt:
        return "STOP_LOSS", stop_loss, None, False
    if hit_tgt and not hit_sl:
        return "TARGET", target, None, False

    if use_1m_disambiguation:
        m_bars = bars_1m_lookup.get((sym, bucket_ist), [])
        for m_ts, m_high, m_low in m_bars:
            m_sl = m_low <= stop_loss
            m_tgt = m_high >= target
            if m_sl:
                return "STOP_LOSS", stop_loss, m_ts.to_pydatetime(), True
            if m_tgt:
                return "TARGET", target, m_ts.to_pydatetime(), True

    return "STOP_LOSS", stop_loss, None, False

def _summarize_trades(
    *,
    strategy_name: str,
    description: str,
    period_label: str,
    allowed_dates: set[date],
    closed_trades: list[dict[str, Any]],
    max_dd_rs: float,
    max_dd_pct: float,
    rejection_counts: dict[str, int],
    max_concurrent_positions: int,
    max_allocated_margin_rs: float,
    max_allocated_exposure_pct: float,
    disambiguated_collisions: int,
    min_trade_count_threshold: int,
) -> dict[str, Any]:
    total_trades = len(closed_trades)
    wins = [t for t in closed_trades if t["net_pnl"] > 0]
    losses = [t for t in closed_trades if t["net_pnl"] < 0]
    breakevens = [t for t in closed_trades if t["net_pnl"] == 0]

    gross_pnl = round(sum(t["gross_pnl"] for t in closed_trades), 2)
    total_charges = round(sum(t["total_charges"] for t in closed_trades), 2)
    net_pnl = round(sum(t["net_pnl"] for t in closed_trades), 2)
    win_rate = round(len(wins) / total_trades * 100.0, 2) if total_trades > 0 else 0.0

    gross_wins_net = sum(t["net_pnl"] for t in wins)
    gross_losses_net = abs(sum(t["net_pnl"] for t in losses))
    profit_factor = round(gross_wins_net / gross_losses_net, 3) if gross_losses_net > 0 else (999.0 if gross_wins_net > 0 else 0.0)
    avg_win = round(gross_wins_net / len(wins), 2) if wins else 0.0
    avg_loss = round(-gross_losses_net / len(losses), 2) if losses else 0.0
    expectancy = round(net_pnl / total_trades, 2) if total_trades > 0 else 0.0
    avg_hold_min = round(sum(t["holding_minutes"] for t in closed_trades) / total_trades, 2) if total_trades > 0 else 0.0

    exit_counts: dict[str, int] = {"STOP_LOSS": 0, "TARGET": 0, "AUTO_SQUARE_OFF": 0, "BEARISH_REVERSAL": 0}
    for t in closed_trades:
        r = t["exit_reason"]
        exit_counts[r] = exit_counts.get(r, 0) + 1

    cost_breakdown = {
        "brokerage": round(sum(t["brokerage"] for t in closed_trades), 2),
        "stt": round(sum(t["stt"] for t in closed_trades), 2),
        "exchange_charges": round(sum(t["exchange_charges"] for t in closed_trades), 2),
        "sebi_charges": round(sum(t["sebi_charges"] for t in closed_trades), 4),
        "gst": round(sum(t["gst"] for t in closed_trades), 2),
        "stamp_duty": round(sum(t["stamp_duty"] for t in closed_trades), 2),
        "slippage_cost": round(sum(t["slippage_cost"] for t in closed_trades), 2),
        "total_charges": total_charges,
    }

    by_symbol: dict[str, dict[str, Any]] = {}
    for t in closed_trades:
        s = t["symbol"]
        rec = by_symbol.setdefault(s, {"trades": 0, "wins": 0, "losses": 0, "gross_pnl": 0.0, "total_charges": 0.0, "net_pnl": 0.0})
        rec["trades"] += 1
        rec["wins"] += 1 if t["net_pnl"] > 0 else 0
        rec["losses"] += 1 if t["net_pnl"] < 0 else 0
        rec["gross_pnl"] = round(rec["gross_pnl"] + t["gross_pnl"], 2)
        rec["total_charges"] = round(rec["total_charges"] + t["total_charges"], 2)
        rec["net_pnl"] = round(rec["net_pnl"] + t["net_pnl"], 2)

    sorted_wins = sorted((t["net_pnl"] for t in wins), reverse=True)
    top1_win = round(sorted_wins[0], 2) if sorted_wins else 0.0
    top3_win = round(sum(sorted_wins[:3]), 2) if sorted_wins else 0.0
    top1_pct_of_gross_wins = round((top1_win / gross_wins_net) * 100.0, 2) if gross_wins_net > 0 else 0.0
    top3_pct_of_gross_wins = round((top3_win / gross_wins_net) * 100.0, 2) if gross_wins_net > 0 else 0.0

    trade_dates = {t["date"] for t in closed_trades}
    zero_trade_sessions = sum(1 for d in allowed_dates if d.isoformat() not in trade_dates)

    max_sl_risk_observed = max((t["worst_case_sl_risk"] for t in closed_trades), default=0.0)
    risk_cap_violations = sum(1 for t in closed_trades if t["worst_case_sl_risk"] > MAX_TOTAL_LOSS_PER_TRADE + 1e-6)
    overlap_dates = sorted(d.isoformat() for d in allowed_dates if d.isoformat() in PHASE3_OVERLAP_DATES)

    return {
        "strategy": strategy_name,
        "description": description,
        "period": period_label,
        "trading_days": len(allowed_dates),
        "dates": [d.isoformat() for d in sorted(allowed_dates)],
        "phase3_overlap_sessions": len(overlap_dates),
        "phase3_overlap_dates": overlap_dates,
        "trade_count": total_trades,
        "sufficient_sample_min30": total_trades >= min_trade_count_threshold,
        "winning_trades": len(wins),
        "losing_trades": len(losses),
        "breakeven_trades": len(breakevens),
        "win_rate_pct": win_rate,
        "gross_pnl": gross_pnl,
        "total_charges": total_charges,
        "net_pnl": net_pnl,
        "profit_factor": profit_factor,
        "avg_net_win": avg_win,
        "avg_net_loss": avg_loss,
        "expectancy_per_trade": expectancy,
        "max_drawdown_rs": max_dd_rs,
        "max_drawdown_pct": max_dd_pct,
        "avg_holding_minutes": avg_hold_min,
        "zero_trade_sessions": zero_trade_sessions,
        "exit_reason_counts": exit_counts,
        "cost_breakdown": cost_breakdown,
        "winner_concentration": {
            "top1_win_net_pnl": top1_win,
            "top3_wins_net_pnl": top3_win,
            "top1_pct_of_gross_wins": top1_pct_of_gross_wins,
            "top3_pct_of_gross_wins": top3_pct_of_gross_wins,
        },
        "exposure_and_risk": {
            "max_concurrent_positions": max_concurrent_positions,
            "max_allocated_margin_rs": max_allocated_margin_rs,
            "max_allocated_exposure_pct": max_allocated_exposure_pct,
            "max_worst_case_sl_risk_rs": round(max_sl_risk_observed, 2),
            "sl_risk_cap_violations": risk_cap_violations,
            "disambiguated_5m_collisions": disambiguated_collisions,
            "rejection_counts": rejection_counts,
        },
        "by_symbol": by_symbol,
        "trades": closed_trades,
    }


def build_sorted_timeline(frames_5m: dict[str, pd.DataFrame]) -> list[tuple[pd.Timestamp, str, dict[str, Any]]]:
    timeline: list[tuple[pd.Timestamp, str, dict[str, Any]]] = []
    for sym, df in frames_5m.items():
        for row in df.to_dict(orient="records"):
            timeline.append((row["candle_ist"], sym, row))
    timeline.sort(key=lambda x: (x[0], x[1]))
    return timeline


def run_phase5_simulation(
    cfg: StrategyConfig,
    frames_5m: dict[str, pd.DataFrame],
    bars_1m_lookup: Any,
    allowed_dates: set[date],
    period_label: str,
    exec_params: SimExecutionParams | None = None,
    precomputed_timeline: list[tuple[pd.Timestamp, str, dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    params = exec_params or SimExecutionParams()
    if not allowed_dates:
        return _summarize_trades(
            strategy_name=cfg.name,
            description=cfg.description,
            period_label=period_label,
            allowed_dates=allowed_dates,
            closed_trades=[],
            max_dd_rs=0.0,
            max_dd_pct=0.0,
            rejection_counts={},
            max_concurrent_positions=0,
            max_allocated_margin_rs=0.0,
            max_allocated_exposure_pct=0.0,
            disambiguated_collisions=0,
            min_trade_count_threshold=params.min_trade_count_threshold,
        )

    if precomputed_timeline is not None:
        timeline = [item for item in precomputed_timeline if item[2]["ist_date"] in allowed_dates]
    else:
        timeline = []
        for sym, df in frames_5m.items():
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
    max_concurrent = 0
    max_alloc_rs = 0.0
    max_alloc_pct = 0.0
    disambiguated_collisions = 0

    open_positions: dict[str, dict[str, Any]] = {}
    closed_trades: list[dict[str, Any]] = []
    rejection_counts: dict[str, int] = {}

    current_date: date | None = None
    daily_net_pnl = 0.0
    entries_today = 0
    consecutive_sl = 0
    sl_locked_symbols: set[str] = set()
    last_exit_by_symbol: dict[str, datetime] = {}
    circuit_tripped = False

    def _reject(k: str) -> None:
        rejection_counts[k] = rejection_counts.get(k, 0) + 1

    def _close_pos(sym: str, exit_px: float, reason: str, exit_ts: datetime) -> None:
        nonlocal cash, allocated_margin, net_realized_cumulative
        nonlocal daily_net_pnl, consecutive_sl, circuit_tripped, peak_equity, max_dd_rs, max_dd_pct

        pos = open_positions.pop(sym)
        qty = pos["quantity"]
        costs = _calc_scaled_costs(pos["entry_price"], exit_px, qty, params)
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

        last_exit_by_symbol[sym] = exit_ts

        equity = cash + allocated_margin
        if equity > peak_equity:
            peak_equity = equity
        dd_rs = max(0.0, peak_equity - equity)
        dd_pct = (dd_rs / peak_equity * 100.0) if peak_equity > 0 else 0.0
        if dd_rs > max_dd_rs:
            max_dd_rs = round(dd_rs, 2)
        if dd_pct > max_dd_pct:
            max_dd_pct = round(dd_pct, 2)

        hold_min = max(0.0, round((exit_ts - pos["entry_time"]).total_seconds() / 60.0, 2))
        closed_trades.append(
            {
                "date": str(pos["entry_time"].date()),
                "symbol": sym,
                "quantity": qty,
                "entry_price": pos["entry_price"],
                "exit_price": round(exit_px, 2),
                "stop_loss": pos["initial_stop_loss"],
                "target": pos["target"],
                "worst_case_sl_risk": pos["worst_case_sl_risk"],
                "entry_time": pos["entry_time"].strftime("%Y-%m-%d %H:%M"),
                "exit_time": exit_ts.strftime("%Y-%m-%d %H:%M"),
                "holding_minutes": hold_min,
                "exit_reason": reason,
                "gross_pnl": costs["gross_pnl"],
                "brokerage": costs["brokerage"],
                "stt": costs["stt"],
                "exchange_charges": costs["exchange_charges"],
                "sebi_charges": costs["sebi_charges"],
                "gst": costs["gst"],
                "stamp_duty": costs["stamp_duty"],
                "slippage_cost": costs["slippage_cost"],
                "total_charges": costs["total_charges"],
                "net_pnl": costs["net_pnl"],
                "adx_regime": pos["entry_adx_regime"],
                "trend_regime": pos["entry_trend_regime"],
                "atr_pct_regime": pos["entry_atr_regime"],
                "session_dir_regime": pos["entry_session_dir"],
            }
        )

    for ts_ist, sym, row in timeline:
        bar_date = row["ist_date"]
        bar_time = ts_ist.time()
        ts_py = ts_ist.to_pydatetime()

        if current_date != bar_date:
            for leftover_sym in list(open_positions.keys()):
                _close_pos(leftover_sym, open_positions[leftover_sym]["last_known_close"], "AUTO_SQUARE_OFF", ts_py)
            current_date = bar_date
            daily_net_pnl = 0.0
            entries_today = 0
            consecutive_sl = 0
            sl_locked_symbols = set()
            last_exit_by_symbol = {}
            circuit_tripped = False

        if sym in open_positions:
            pos = open_positions[sym]
            pos["last_known_close"] = float(row["close"])

            if bar_time >= MANDATORY_SQUARE_OFF:
                _close_pos(sym, float(row["open"]), "AUTO_SQUARE_OFF", ts_py)
                continue

            exit_reason, exit_px, m1_ts, used_1m = _resolve_sl_target_in_bar(
                sym, ts_ist, float(row["high"]), float(row["low"]),
                pos["stop_loss"], pos["target"], bars_1m_lookup, params.use_1m_disambiguation,
            )
            if used_1m:
                disambiguated_collisions += 1
            if exit_reason is not None and exit_px is not None:
                _close_pos(sym, exit_px, exit_reason, m1_ts or (ts_py + timedelta(minutes=5)))
                continue

            if cfg.use_trailing_be:
                one_r_price = pos["entry_price"] + pos["risk_per_share"]
                if float(row["high"]) >= one_r_price:
                    be_floor = round(pos["entry_price"] + pos["cost_per_share"] + 0.05, 2)
                    if pos["stop_loss"] < be_floor:
                        pos["stop_loss"] = be_floor
                trail_floor = round(float(row["high"]) - 1.5 * pos["atr"], 2)
                if float(row["high"]) >= pos["entry_price"] + 1.5 * pos["risk_per_share"] and trail_floor > pos["stop_loss"]:
                    pos["stop_loss"] = trail_floor

            if bar_time >= CAS_LAST_5M_BAR_TIME:
                _close_pos(sym, float(row["close"]), "AUTO_SQUARE_OFF", ts_py + timedelta(minutes=4))
                continue

            if cfg.use_bearish_reversal:
                p_close = row.get("p_close")
                p_ema50 = row.get("p_ema_50")
                p_vwap = row.get("p_vwap")
                if row.get("p_ist_date") == bar_date and pd.notna(p_close) and pd.notna(p_ema50) and pd.notna(p_vwap):
                    if float(p_close) < float(p_ema50) and float(p_close) < float(p_vwap):
                        _close_pos(sym, float(row["open"]), "BEARISH_REVERSAL", ts_py)
                        continue
            continue

        if not (cfg.entry_start <= bar_time < cfg.entry_cutoff):
            continue
        if row.get("p_ist_date") != bar_date:
            continue
        if circuit_tripped:
            _reject("CIRCUIT_BREAKER")
            continue
        if entries_today >= MAX_ENTRIES_PER_DAY:
            _reject("MAX_DAILY_ENTRIES")
            continue
        if consecutive_sl >= MAX_CONSECUTIVE_SL:
            _reject("CONSECUTIVE_SL_HALT")
            continue
        if sym in sl_locked_symbols:
            _reject("SYMBOL_SL_LOCKOUT")
            continue
        if len(open_positions) >= MAX_SIMULTANEOUS_POSITIONS:
            _reject("MAX_SIMULTANEOUS_POSITIONS")
            continue

        last_exit = last_exit_by_symbol.get(sym)
        if last_exit is not None and (ts_py - last_exit).total_seconds() < COOLDOWN_MINUTES * 60:
            _reject("COOLDOWN_30M")
            continue

        entry_px = float(row["open"])
        ok, gate_reason = _check_entry_signal(cfg, row, entry_px)
        if not ok:
            if gate_reason in ("SLIPPAGE_GUARD", "PRICE_FILTER"):
                _reject(gate_reason)
            continue

        p_atr = row.get("p_atr_14")
        eff_atr = float(p_atr) if (pd.notna(p_atr) and float(p_atr) > 0) else (entry_px * 0.004)
        rps = min(max(cfg.atr_sl_mult * eff_atr, entry_px * cfg.min_sl_pct), entry_px * cfg.max_sl_pct)
        stop_loss = round(entry_px - rps, 2)
        tick_sz = float(row.get("tick_size", 0.05) or 0.05)
        total_cap = INITIAL_CAPITAL + net_realized_cumulative
        qty = _size_position_for_exec(entry_px, stop_loss, total_cap, cash, cfg.max_total_loss, params)
        if qty < 1:
            _reject("LOSS_CAP_250_QTY_0")
            continue

        target = _compute_target_for_exec(
            entry_px, stop_loss, qty, cfg.min_net_rr, tick_sz, params
        )

        sl_risk = round(max(0.0, -_calc_scaled_costs(entry_px, stop_loss, qty, params)["net_pnl"]), 2)
        if sl_risk > cfg.max_total_loss + 1e-6:
            _reject("LOSS_CAP_EXCEEDED")
            continue

        rr = _evaluate_rr_for_exec(entry_px, stop_loss, target, qty, params)
        if rr["net_rr_ratio"] < cfg.min_net_rr or rr["net_reward"] <= 0:
            _reject("NET_RR_BELOW_TARGET")
            continue

        margin = round(entry_px * qty, 2)
        if allocated_margin + margin > total_cap * MAX_AGGREGATE_EXPOSURE_PCT:
            _reject("EXPOSURE_CAP_50")
            continue

        adx_val = float(row.get("p_adx_14") or 0.0) if pd.notna(row.get("p_adx_14")) else 0.0
        adx_regime = "TRENDING(ADX>=22)" if adx_val >= 22.0 else "SIDEWAYS(ADX<22)"
        p_ema20 = float(row.get("p_ema_20") or 0.0)
        p_ema50 = float(row.get("p_ema_50") or 0.0)
        trend_regime = "UPTREND(EMA20>50)" if p_ema20 > p_ema50 else "COUNTERTREND(EMA20<=50)"
        atr_pct_regime = "HIGH_VOL(ATR>=0.4%)" if (eff_atr / entry_px) >= 0.004 else "LOW_VOL(ATR<0.4%)"
        day_open = float(row.get("day_open") or entry_px)
        session_dir = "INTRADAY_UP(>=Open)" if entry_px >= day_open else "INTRADAY_DOWN(<Open)"

        est_costs = _calc_scaled_costs(entry_px, entry_px, qty, params)["total_charges"]
        cash = round(cash - margin, 2)
        allocated_margin = round(allocated_margin + margin, 2)
        entries_today += 1

        max_concurrent = max(max_concurrent, len(open_positions) + 1)
        max_alloc_rs = max(max_alloc_rs, round(allocated_margin, 2))
        if total_cap > 0:
            max_alloc_pct = max(max_alloc_pct, round((allocated_margin / total_cap) * 100.0, 2))

        open_positions[sym] = {
            "entry_price": entry_px,
            "last_known_close": float(row["close"]),
            "quantity": qty,
            "stop_loss": stop_loss,
            "initial_stop_loss": stop_loss,
            "target": target,
            "worst_case_sl_risk": sl_risk,
            "margin": margin,
            "risk_per_share": rps,
            "atr": eff_atr,
            "cost_per_share": est_costs / qty,
            "entry_time": ts_py,
            "entry_adx_regime": adx_regime,
            "entry_trend_regime": trend_regime,
            "entry_atr_regime": atr_pct_regime,
            "entry_session_dir": session_dir,
        }

        exit_reason, exit_px, m1_ts, used_1m = _resolve_sl_target_in_bar(
            sym, ts_ist, float(row["high"]), float(row["low"]),
            stop_loss, target, bars_1m_lookup, params.use_1m_disambiguation,
        )
        if used_1m:
            disambiguated_collisions += 1
        if exit_reason is not None and exit_px is not None:
            _close_pos(sym, exit_px, exit_reason, m1_ts or (ts_py + timedelta(minutes=5)))

    for leftover_sym in list(open_positions.keys()):
        pos = open_positions[leftover_sym]
        _close_pos(leftover_sym, pos["last_known_close"], "AUTO_SQUARE_OFF", pos["entry_time"])

    return _summarize_trades(
        strategy_name=cfg.name,
        description=cfg.description,
        period_label=period_label,
        allowed_dates=allowed_dates,
        closed_trades=closed_trades,
        max_dd_rs=max_dd_rs,
        max_dd_pct=max_dd_pct,
        rejection_counts=rejection_counts,
        max_concurrent_positions=max_concurrent,
        max_allocated_margin_rs=max_alloc_rs,
        max_allocated_exposure_pct=max_alloc_pct,
        disambiguated_collisions=disambiguated_collisions,
        min_trade_count_threshold=params.min_trade_count_threshold,
    )

def _compute_leave_one_out_and_regimes(trades: list[dict[str, Any]]) -> dict[str, Any]:
    if not trades:
        return {
            "total_net_pnl": 0.0,
            "best_symbol": None,
            "net_pnl_excluding_best_symbol": 0.0,
            "largest_win_net_pnl": 0.0,
            "net_pnl_excluding_largest_win": 0.0,
            "net_pnl_excluding_top3_wins": 0.0,
            "by_regime": {},
        }

    total_net = round(sum(t["net_pnl"] for t in trades), 2)
    sym_pnl: dict[str, float] = {}
    for t in trades:
        sym_pnl[t["symbol"]] = round(sym_pnl.get(t["symbol"], 0.0) + t["net_pnl"], 2)
    best_sym = max(sym_pnl.items(), key=lambda kv: kv[1])[0]
    excl_best_sym = round(sum(t["net_pnl"] for t in trades if t["symbol"] != best_sym), 2)

    sorted_by_pnl = sorted(trades, key=lambda t: t["net_pnl"], reverse=True)
    largest_win = sorted_by_pnl[0]["net_pnl"] if sorted_by_pnl[0]["net_pnl"] > 0 else 0.0
    excl_top1 = round(total_net - largest_win, 2)
    top3_pos = sum(t["net_pnl"] for t in sorted_by_pnl[:3] if t["net_pnl"] > 0)
    excl_top3 = round(total_net - top3_pos, 2)

    regimes: dict[str, dict[str, dict[str, Any]]] = {
        "adx_regime": {},
        "atr_pct_regime": {},
        "session_dir_regime": {},
    }
    for t in trades:
        for dim in regimes:
            val = t.get(dim, "UNKNOWN")
            rec = regimes[dim].setdefault(val, {"trades": 0, "wins": 0, "net_pnl": 0.0})
            rec["trades"] += 1
            rec["wins"] += 1 if t["net_pnl"] > 0 else 0
            rec["net_pnl"] = round(rec["net_pnl"] + t["net_pnl"], 2)

    return {
        "total_net_pnl": total_net,
        "best_symbol": best_sym,
        "best_symbol_net_pnl": sym_pnl[best_sym],
        "net_pnl_excluding_best_symbol": excl_best_sym,
        "largest_win_net_pnl": round(largest_win, 2),
        "net_pnl_excluding_largest_win": excl_top1,
        "net_pnl_excluding_top3_wins": excl_top3,
        "by_regime": regimes,
    }


def _strip_trades(res: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in res.items() if k != "trades"}


def run_phase5_research(
    *,
    dir_5m: Path = DEFAULT_5M_DIR,
    dir_1m: Path = DEFAULT_1M_DIR,
    output_dir: Path = DEFAULT_PHASE5_DIR,
) -> dict[str, Any]:
    output_dir.mkdir(parents=True, exist_ok=True)
    frames_5m, bars_1m_lookup, sorted_dates = load_phase5_parquet_datasets(dir_5m=dir_5m, dir_1m=dir_1m)
    master_timeline = build_sorted_timeline(frames_5m)

    part_dates: dict[str, set[date]] = {}
    for pname, (d_start, d_end) in PHASE5_PARTITIONS.items():
        part_dates[pname] = {d for d in sorted_dates if d_start <= d <= d_end}

    b0, phase3_variants = get_phase5_strategies()
    all_strats = [b0] + phase3_variants

    strategy_summaries = []
    all_trades_by_strategy: dict[str, dict[str, list[dict[str, Any]]]] = {}

    for cfg in all_strats:
        per_part: dict[str, Any] = {}
        trades_map: dict[str, list[dict[str, Any]]] = {}
        for pname in ("TRAINING", "VALIDATION", "PREVIOUSLY_OBSERVED_HISTORICAL_EVALUATION", "COMBINED"):
            res = run_phase5_simulation(cfg, frames_5m, bars_1m_lookup, part_dates[pname], pname, precomputed_timeline=master_timeline)
            trades_map[pname] = res["trades"]
            per_part[pname] = _strip_trades(res)
        all_trades_by_strategy[cfg.name] = trades_map
        strategy_summaries.append(
            {
                "name": cfg.name,
                "role": "PRIMARY_FIXED_BASELINE" if cfg.name == b0.name else "PRIOR_PHASE3_VARIANT_BENCHMARK",
                "prior_phase3_dates": None if cfg.name == b0.name else "2026-11-11..2026-12-01",
                "config": {k: str(v) if isinstance(v, time) else v for k, v in asdict(cfg).items()},
                "partitions": per_part,
            }
        )

    stress_scenarios = [
        ("BASELINE_2BPS_1X", SimExecutionParams(slippage_pct=0.0002, cost_multiplier=1.0, use_1m_disambiguation=True)),
        ("PURE_5M_SL_FIRST_NO_1M", SimExecutionParams(slippage_pct=0.0002, cost_multiplier=1.0, use_1m_disambiguation=False)),
        ("SLIPPAGE_2X_4BPS", SimExecutionParams(slippage_pct=0.0004, cost_multiplier=1.0, use_1m_disambiguation=True)),
        ("SLIPPAGE_3X_6BPS", SimExecutionParams(slippage_pct=0.0006, cost_multiplier=1.0, use_1m_disambiguation=True)),
        ("COSTS_1_5X_PLUS_SLIP_2X", SimExecutionParams(slippage_pct=0.0004, cost_multiplier=1.5, use_1m_disambiguation=True)),
    ]
    cost_stress_results = {}
    for label, sp in stress_scenarios:
        cost_stress_results[label] = {
            pname: _strip_trades(run_phase5_simulation(b0, frames_5m, bars_1m_lookup, part_dates[pname], pname, sp, precomputed_timeline=master_timeline))
            for pname in ("TRAINING", "VALIDATION", "PREVIOUSLY_OBSERVED_HISTORICAL_EVALUATION", "COMBINED")
        }

    perturbations = [
        ("B0_CLV_75", StrategyConfig(name="B0_CLV_75", description="Perturb CLV=75%", min_clv_pct=75.0)),
        ("B0_CLV_85", StrategyConfig(name="B0_CLV_85", description="Perturb CLV=85%", min_clv_pct=85.0)),
        ("B0_NO_BEARISH_REV", StrategyConfig(name="B0_NO_BEARISH_REV", description="Perturb use_bearish_reversal=False", use_bearish_reversal=False)),
        ("B0_ATR_1_25X", StrategyConfig(name="B0_ATR_1_25X", description="Perturb ATR SL=1.25x", atr_sl_mult=1.25)),
        ("B0_ATR_1_75X", StrategyConfig(name="B0_ATR_1_75X", description="Perturb ATR SL=1.75x", atr_sl_mult=1.75)),
        ("B0_RR_2_0", StrategyConfig(name="B0_RR_2_0", description="Perturb Net RR=2.0", min_net_rr=2.0)),
        ("B0_RR_3_0", StrategyConfig(name="B0_RR_3_0", description="Perturb Net RR=3.0", min_net_rr=3.0)),
    ]
    perturbation_results = {}
    for label, pcfg in perturbations:
        perturbation_results[label] = {
            pname: _strip_trades(run_phase5_simulation(pcfg, frames_5m, bars_1m_lookup, part_dates[pname], pname, precomputed_timeline=master_timeline))
            for pname in ("TRAINING", "VALIDATION", "PREVIOUSLY_OBSERVED_HISTORICAL_EVALUATION", "COMBINED")
        }

    b0_loo_and_regimes = {
        pname: _compute_leave_one_out_and_regimes(all_trades_by_strategy[b0.name][pname])
        for pname in ("TRAINING", "VALIDATION", "PREVIOUSLY_OBSERVED_HISTORICAL_EVALUATION", "COMBINED")
    }

    payload = {
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "experiment_designation": "PREVIOUSLY_OBSERVED_HISTORICAL_EVALUATION",
        "untouched_oos_claimed": False,
        "dataset": {
            "symbols_count": len(frames_5m),
            "sessions_count": len(sorted_dates),
            "date_range": f"{sorted_dates[0].isoformat()}..{sorted_dates[-1].isoformat()}" if sorted_dates else None,
            "dir_5m": str(dir_5m),
            "dir_1m": str(dir_1m),
        },
        "partitions": {
            pname: {
                "count": len(dates_set),
                "dates": [d.isoformat() for d in sorted(dates_set)],
                "phase3_overlap_count": sum(1 for d in dates_set if d.isoformat() in PHASE3_OVERLAP_DATES),
            }
            for pname, dates_set in part_dates.items()
        },
        "strategies": strategy_summaries,
        "robustness": {
            "b0_cost_and_slippage_stress": cost_stress_results,
            "b0_parameter_perturbations": perturbation_results,
            "b0_leave_one_out_and_regimes": b0_loo_and_regimes,
        },
    }

    (output_dir / "phase5_results.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    (output_dir / "phase5_trades.json").write_text(json.dumps(all_trades_by_strategy, indent=2), encoding="utf-8")
    return payload


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.research.phase5_backtest")
    parser.add_argument("--output-dir", default=str(DEFAULT_PHASE5_DIR))
    args = parser.parse_args(argv)
    res = run_phase5_research(output_dir=Path(args.output_dir))
    b0 = res["strategies"][0]
    print(json.dumps({
        "experiment": res["experiment_designation"],
        "symbols": res["dataset"]["symbols_count"],
        "sessions": res["dataset"]["sessions_count"],
        "b0": {p: {k: v for k, v in m.items() if k in ("trade_count", "win_rate_pct", "gross_pnl", "total_charges", "net_pnl", "profit_factor", "max_drawdown_rs")} for p, m in b0["partitions"].items()},
    }, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())