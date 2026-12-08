"""Isolated unit tests for Phase 5 causal backtesting, 1m disambiguation, CAS square-off, and risk caps."""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

from app.intraday.research import StrategyConfig, _add_research_features
from app.research.phase5_backtest import (
    MAX_TOTAL_LOSS_PER_TRADE,
    SimExecutionParams,
    run_phase5_simulation,
)

IST = ZoneInfo("Asia/Kolkata")


def _make_5m_and_1m(day: date, bars_5m: int = 72) -> tuple[pd.DataFrame, dict]:
    rows_5m = []
    bars_1m = {}
    start = datetime(day.year, day.month, day.day, 9, 15, tzinfo=IST)
    price = 1000.0
    for i in range(bars_5m):
        b_ts = start + timedelta(minutes=5 * i)
        o = price
        c = price + 1.0
        h = c + 0.5
        l = o - 0.5
        rows_5m.append({
            "symbol": "TEST-EQ",
            "token": "9999",
            "exchange": "NSE",
            "interval": "FIVE_MINUTE",
            "exchange_timestamp": b_ts,
            "candle_start": b_ts,
            "open": o,
            "high": h,
            "low": l,
            "close": c,
            "volume": 50000,
            "tick_count": 0,
            "source": "derived_from_angelone_rest_1min",
            "constituent_bars": 5,
        })
        m_list = []
        for m in range(5):
            m_ts = b_ts + timedelta(minutes=m)
            m_list.append((m_ts, h if m == 2 else c, l if m == 1 else o))
        bars_1m[("TEST-EQ", pd.Timestamp(b_ts))] = m_list
        price = c
    df = pd.DataFrame(rows_5m)
    df = _add_research_features(df)
    df["symbol"] = "TEST-EQ"
    df["tick_size"] = 0.05
    return df, bars_1m


def _force_b0_signal_at(df: pd.DataFrame, day: date, hr: int, mn: int) -> int:
    idx_ent = df[(df["ist_date"] == day) & (df["candle_ist"].dt.hour == hr) & (df["candle_ist"].dt.minute == mn)].index[0]
    df.loc[idx_ent, "p_ema_20"] = 2000.0
    df.loc[idx_ent, "p_ema_20_prev"] = 1999.0
    df.loc[idx_ent, "p_ema_50"] = 1900.0
    df.loc[idx_ent, "p_macd"] = 2.0
    df.loc[idx_ent, "p_macd_signal"] = 1.0
    df.loc[idx_ent, "p_macd_hist"] = 1.0
    df.loc[idx_ent, "p_vwap"] = df.loc[idx_ent, "open"] - 5.0
    df.loc[idx_ent, "p_rsi_14"] = 60.0
    df.loc[idx_ent, "p_rsi_prev"] = 58.0
    df.loc[idx_ent, "p_vol_ratio"] = 1.5
    df.loc[idx_ent, "p_close"] = df.loc[idx_ent, "open"] - 0.1
    df.loc[idx_ent, "p_open"] = df.loc[idx_ent, "open"] - 2.0
    df.loc[idx_ent, "p_clv_buying_pct"] = 90.0
    df.loc[idx_ent, "p_atr_14"] = 5.0
    return int(idx_ent)


def test_1m_disambiguation_sl_first_on_same_1m_bar_and_earlier_target():
    day1 = date(2026, 9, 7)
    day2 = date(2026, 9, 8)
    df1, b1 = _make_5m_and_1m(day1, 72)
    df2, b2 = _make_5m_and_1m(day2, 72)
    df = pd.concat([df1, df2], ignore_index=True)
    df = _add_research_features(df)
    df["symbol"] = "TEST-EQ"
    df["tick_size"] = 0.05
    lookup = {**b1, **b2}

    idx_ent = _force_b0_signal_at(df, day2, 10, 5)
    idx_next = idx_ent + 1
    entry_px = float(df.loc[idx_ent, "open"])
    df.loc[idx_next, "high"] = entry_px + 50.0
    df.loc[idx_next, "low"] = entry_px - 50.0
    b_next_ts = pd.Timestamp(df.loc[idx_next, "candle_ist"])
    lookup[("TEST-EQ", b_next_ts)] = [
        (b_next_ts + timedelta(minutes=0), entry_px + 50.0, entry_px),
        (b_next_ts + timedelta(minutes=3), entry_px, entry_px - 50.0),
    ]

    cfg = StrategyConfig(name="B0_Phase2_Baseline", description="test")
    res_1m = run_phase5_simulation(cfg, {"TEST-EQ": df}, lookup, {day2}, "TEST", SimExecutionParams(use_1m_disambiguation=True))
    assert res_1m["trade_count"] >= 1
    assert res_1m["trades"][0]["exit_reason"] == "TARGET"
    assert res_1m["trades"][0]["worst_case_sl_risk"] <= MAX_TOTAL_LOSS_PER_TRADE

    # Same 1m bar hits both SL and target -> conservative SL-first wins
    lookup[("TEST-EQ", b_next_ts)] = [
        (b_next_ts + timedelta(minutes=0), entry_px + 50.0, entry_px - 50.0),
    ]
    res_same = run_phase5_simulation(cfg, {"TEST-EQ": df}, lookup, {day2}, "TEST", SimExecutionParams(use_1m_disambiguation=True))
    assert res_same["trades"][0]["exit_reason"] == "STOP_LOSS"


def test_cas_1510_square_off_closes_open_position_at_1510_close():
    day1 = date(2026, 9, 7)
    day2 = date(2026, 9, 8)
    df1, b1 = _make_5m_and_1m(day1, 72)
    df2, b2 = _make_5m_and_1m(day2, 72)
    df = pd.concat([df1, df2], ignore_index=True)
    df = _add_research_features(df)
    df["symbol"] = "TEST-EQ"
    df["tick_size"] = 0.05
    lookup = {**b1, **b2}

    idx_ent = _force_b0_signal_at(df, day2, 14, 40)
    sub_mask = (df["ist_date"] == day2) & (df.index >= idx_ent)
    ent_px = float(df.loc[idx_ent, "open"])
    df.loc[sub_mask, "open"] = ent_px
    df.loc[sub_mask, "high"] = ent_px + 2.0
    df.loc[sub_mask, "low"] = ent_px - 1.0
    df.loc[sub_mask, "close"] = ent_px + 1.5
    df.loc[sub_mask, "p_close"] = ent_px + 1.5
    df.loc[sub_mask, "p_ema_50"] = ent_px - 10.0
    df.loc[sub_mask, "p_vwap"] = ent_px - 10.0
    idx_1510 = df[(df["ist_date"] == day2) & (df["candle_ist"].dt.hour == 15) & (df["candle_ist"].dt.minute == 10)].index[0]
    df.loc[idx_1510, "close"] = ent_px + 3.25

    cfg = StrategyConfig(name="B0_Phase2_Baseline", description="test")
    res = run_phase5_simulation(cfg, {"TEST-EQ": df}, lookup, {day2}, "CAS_TEST")
    assert res["trade_count"] == 1
    t = res["trades"][0]
    assert t["exit_reason"] == "AUTO_SQUARE_OFF"
    assert t["exit_price"] == round(ent_px + 3.25, 2)
    assert t["exit_time"].endswith("15:14")


def test_elevated_slippage_still_respects_250_sl_risk_cap_and_db_isolation(tmp_path: Path):
    decoy = tmp_path / "algo_trading.db"
    c = sqlite3.connect(decoy)
    c.execute("CREATE TABLE candles (id INTEGER PRIMARY KEY)")
    c.commit()
    c.close()
    mtime_before = decoy.stat().st_mtime_ns

    day1 = date(2026, 9, 7)
    day2 = date(2026, 9, 8)
    df1, b1 = _make_5m_and_1m(day1, 72)
    df2, b2 = _make_5m_and_1m(day2, 72)
    df = pd.concat([df1, df2], ignore_index=True)
    df = _add_research_features(df)
    df["symbol"] = "TEST-EQ"
    df["tick_size"] = 0.05
    lookup = {**b1, **b2}

    idx_ent = _force_b0_signal_at(df, day2, 10, 5)
    entry_px = float(df.loc[idx_ent, "open"])
    df.loc[idx_ent + 1, "low"] = entry_px - 50.0
    df.loc[idx_ent + 1, "high"] = entry_px + 0.5

    cfg = StrategyConfig(name="B0_Phase2_Baseline", description="test")
    res = run_phase5_simulation(
        cfg, {"TEST-EQ": df}, lookup, {day2}, "STRESS",
        SimExecutionParams(slippage_pct=0.0006, cost_multiplier=1.5),
    )
    assert res["trade_count"] == 1
    t = res["trades"][0]
    assert t["worst_case_sl_risk"] <= MAX_TOTAL_LOSS_PER_TRADE
    assert abs(t["net_pnl"]) <= MAX_TOTAL_LOSS_PER_TRADE
    assert res["exposure_and_risk"]["sl_risk_cap_violations"] == 0
    assert decoy.stat().st_mtime_ns == mtime_before
