"""Focused Isolated Unit Tests for Phase 2 Intraday Risk-Reduction Controls.

Uses isolated SQLite :memory: databases ONLY; never touches production algo_trading.db.
"""

from __future__ import annotations

import datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pandas as pd
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.database import Base
from app.core.models import MarketTick
from app.intraday.account import (
    MAX_DAILY_NET_LOSS,
    can_enter_intraday_trade,
    close_intraday_position,
    get_daily_trade_stats,
    get_or_create_intraday_account,
    open_intraday_position,
)
from app.intraday.costs import (
    calculate_intraday_costs,
    compute_target_for_net_rr,
    estimate_position_costs,
    evaluate_net_rr,
    worst_case_sl_net_loss,
)
from app.intraday.eligibility import evaluate_candidate_eligibility
from app.intraday.engine import IntradayPaperEngine
from app.intraday.models import IntradayEngineEvent, IntradayPosition, IntradayTrade
from app.intraday.risk import (
    MAX_TOTAL_LOSS_PER_TRADE,
    MIN_NET_RR_RATIO,
    calculate_position_size,
    is_entry_window_active,
    is_square_off_due,
    validate_trade_risk,
)
from app.intraday.strategy import (
    calculate_buying_selling_pressure_proxy,
    calculate_intraday_indicators,
    evaluate_intraday_signal,
    evaluate_position_exit,
)

IST = ZoneInfo("Asia/Kolkata")


@pytest.fixture
def in_memory_db():
    """Create an isolated in-memory SQLite session for unit testing."""
    test_engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=test_engine)
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=test_engine)
    db = TestingSessionLocal()
    try:
        yield db
    finally:
        db.close()


def _make_bullish_candles(n: int = 65, now_utc: datetime.datetime | None = None) -> pd.DataFrame:
    ref = now_utc or datetime.datetime(2026, 12, 1, 5, 0)  # 10:30 IST
    start = ref - datetime.timedelta(minutes=5 * n)
    dates = [start + datetime.timedelta(minutes=5 * i) for i in range(n)]
    opens, highs, lows, closes = [], [], [], []
    px = 100.0
    for i in range(n):
        if i == n - 1:
            o = px
            c = o + 0.65
            h = c + 0.04
            l = o - 0.08
        elif i >= n - 3:
            o = px
            c = o + 0.25
            h = c + 0.08
            l = o - 0.08
        elif i % 2 == 1:
            o = px
            c = o - 0.30
            h = o + 0.08
            l = c - 0.08
        else:
            o = px
            c = o + 0.40
            h = c + 0.08
            l = o - 0.08
        opens.append(round(o, 2))
        highs.append(round(h, 2))
        lows.append(round(l, 2))
        closes.append(round(c, 2))
        px = c
    ticks = [40 + (i % 5) for i in range(n - 1)] + [120]  # Last bar surge
    df = pd.DataFrame({
        "candle_start": pd.to_datetime(dates),
        "open": opens,
        "high": highs,
        "low": lows,
        "close": closes,
        "tick_count": ticks,
        "volume": [0] * n,
        "source": ["live"] * n,
        "activity_raw": [float(t) for t in ticks],
    })
    return df


# ----------------------------------------------------------------------
# 1. Costs & Net R:R Tests
# ----------------------------------------------------------------------
def test_calculate_intraday_costs_profitable_trade():
    costs = calculate_intraday_costs(1000.0, 1020.0, 10, slippage_pct=0.0002)
    assert costs["gross_pnl"] == 200.0
    assert costs["brokerage"] == 6.06
    assert costs["stt"] == 2.55
    assert costs["net_pnl"] < costs["gross_pnl"]


def test_calculate_intraday_costs_brokerage_cap():
    costs = calculate_intraday_costs(2000.0, 2010.0, 100)
    assert costs["brokerage"] == 40.0


def test_estimate_position_costs():
    est = estimate_position_costs(500.0, 510.0, 20)
    assert est["gross_unrealized_pnl"] == 200.0
    assert est["estimated_charges"] > 0
    assert est["net_unrealized_pnl"] < 200.0


def test_net_rr_target_calculation():
    target = compute_target_for_net_rr(entry_price=200.0, stop_loss_price=199.0, quantity=100, min_net_rr=2.5)
    rr = evaluate_net_rr(200.0, 199.0, target, 100)
    assert rr["net_rr_ratio"] >= 2.5
    assert rr["net_reward"] > 0


# ----------------------------------------------------------------------
# 2. Candidate Eligibility Tests
# ----------------------------------------------------------------------
def test_candidate_eligibility_eq_series():
    res = evaluate_candidate_eligibility("ETERNAL-EQ", {"series": "EQ", "execution_enabled": True, "approved": True})
    assert res["eligible"] is True


def test_candidate_eligibility_arvee_be_excluded():
    res = evaluate_candidate_eligibility("ARVEE-BE", {"series": "BE", "execution_enabled": True, "approved": True})
    assert res["eligible"] is False
    assert "BE series" in res["reason"]


# ----------------------------------------------------------------------
# 3. Cost-Aware Sizing & Strict Risk Controls
# ----------------------------------------------------------------------
def test_cost_aware_position_sizing_max_250_loss():
    """Worst-case SL loss INCLUDING all charges & slippage must NEVER exceed Rs 250."""
    entry = 250.0
    sl = 248.0  # Rs 2.00 gross risk/share
    qty = calculate_position_size(entry, sl, capital=100000.0, available_cash=100000.0, max_total_loss=MAX_TOTAL_LOSS_PER_TRADE)
    assert qty > 0
    actual_loss = worst_case_sl_net_loss(entry, sl, qty)
    assert actual_loss <= 250.0
    # One more share should exceed Rs 250 (unless capped by 25% allocation = 100 shares)
    if qty < 100:
        assert worst_case_sl_net_loss(entry, sl, qty + 1) > 250.0


def test_entry_window_0930_to_1445_ist():
    """No entries before 09:30 IST; cutoff at 14:45 IST; 15:15 IST square-off."""
    # 09:20 IST -> blocked
    dt_0920 = datetime.datetime(2026, 12, 1, 9, 20, tzinfo=IST)
    ok, msg = is_entry_window_active(dt_0920)
    assert ok is False
    assert "09:30" in msg

    # 09:30 IST -> allowed
    dt_0930 = datetime.datetime(2026, 12, 1, 9, 30, tzinfo=IST)
    ok, _ = is_entry_window_active(dt_0930)
    assert ok is True

    # 14:45 IST -> blocked
    dt_1445 = datetime.datetime(2026, 12, 1, 14, 45, tzinfo=IST)
    ok, _ = is_entry_window_active(dt_1445)
    assert ok is False

    # 15:15 IST -> square off due
    assert is_square_off_due(datetime.datetime(2026, 12, 1, 15, 15, tzinfo=IST)) is True


def test_daily_circuit_breaker_rs_1000_ist_boundary(in_memory_db):
    """Yesterday's losses must NOT trip today's Rs 1,000 daily net loss limit; today's -1000 does."""
    account = get_or_create_intraday_account(in_memory_db)

    # Inject a SELL trade from 2 days ago with -900 loss
    old_trade = IntradayTrade(
        symbol="OLD-EQ",
        side="SELL",
        quantity=100,
        entry_price=100.0,
        exit_price=91.0,
        price=91.0,
        trade_value=9100.0,
        gross_pnl=-900.0,
        total_charges=15.0,
        net_pnl=-915.0,
        exit_reason="STOP_LOSS",
        executed_at=datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None) - datetime.timedelta(days=2),
    )
    in_memory_db.add(old_trade)
    in_memory_db.commit()

    stats = get_daily_trade_stats(in_memory_db)
    assert stats["daily_net_pnl"] == 0.0
    assert stats["entries_count_today"] == 0

    # Today trade loses Rs 1,050 -> trips Rs 1,000 circuit breaker
    open_intraday_position(in_memory_db, "BIGLOSS-EQ", 100, 100.0, 95.0, 115.0)
    close_intraday_position(in_memory_db, "BIGLOSS-EQ", 89.5, "STOP_LOSS")

    assert account.circuit_breaker_tripped is True
    can_enter, reason = can_enter_intraday_trade(in_memory_db, "FRESH-EQ", 5000.0)
    assert can_enter is False
    assert "Circuit breaker" in reason


def test_symbol_sl_lockout_cooldown_consecutive_sl_and_max3(in_memory_db):
    """Test same-day SL lockout, 30-min cooldown, 2 consecutive SLs halt, and max 3 entries/day."""
    get_or_create_intraday_account(in_memory_db)

    # 1. Trade A hits STOP_LOSS -> A is locked out for rest of day
    open_intraday_position(in_memory_db, "AAA-EQ", 10, 100.0, 99.0, 103.0)
    close_intraday_position(in_memory_db, "AAA-EQ", 99.0, "STOP_LOSS")

    ok_a, msg_a = can_enter_intraday_trade(in_memory_db, "AAA-EQ", 1000.0)
    assert ok_a is False
    assert "locked out" in msg_a.lower()

    # 2. Trade B exits at TARGET -> B blocked for 30m cooldown, allowed after 31m
    open_intraday_position(in_memory_db, "BBB-EQ", 10, 100.0, 99.0, 103.0)
    close_intraday_position(in_memory_db, "BBB-EQ", 103.0, "TARGET")

    ok_b_now, msg_b = can_enter_intraday_trade(in_memory_db, "BBB-EQ", 1000.0)
    assert ok_b_now is False
    assert "cooldown" in msg_b.lower()

    future_utc = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None) + datetime.timedelta(minutes=31)
    ok_b_later, _ = can_enter_intraday_trade(in_memory_db, "BBB-EQ", 1000.0, now_utc=future_utc)
    assert ok_b_later is True

    # 3. 3rd entry today -> hits MAX_ENTRIES_PER_DAY = 3
    open_intraday_position(in_memory_db, "CCC-EQ", 10, 100.0, 99.0, 103.0)
    close_intraday_position(in_memory_db, "CCC-EQ", 99.0, "STOP_LOSS")

    ok_4th, msg_4th = can_enter_intraday_trade(in_memory_db, "DDD-EQ", 1000.0, now_utc=future_utc)
    assert ok_4th is False
    assert "3" in msg_4th


def test_two_consecutive_stop_losses_halt(in_memory_db):
    """Halt all new entries after 2 consecutive STOP_LOSS exits."""
    get_or_create_intraday_account(in_memory_db)

    open_intraday_position(in_memory_db, "S1-EQ", 10, 100.0, 99.0, 103.0)
    close_intraday_position(in_memory_db, "S1-EQ", 99.0, "STOP_LOSS")

    open_intraday_position(in_memory_db, "S2-EQ", 10, 100.0, 99.0, 103.0)
    close_intraday_position(in_memory_db, "S2-EQ", 99.0, "STOP_LOSS")

    ok, msg = can_enter_intraday_trade(in_memory_db, "S3-EQ", 1000.0)
    assert ok is False
    assert "consecutive stop-loss" in msg.lower()


# ----------------------------------------------------------------------
# 4. Strategy, Stale-Tick Rejection, Pressure Proxy & Volume Norm
# ----------------------------------------------------------------------
def test_stale_tick_never_falls_back_to_close(in_memory_db):
    now_utc = datetime.datetime(2026, 12, 1, 5, 0)
    df = _make_bullish_candles(65, now_utc=now_utc)
    res = evaluate_intraday_signal(
        db=in_memory_db,
        symbol="TEST-EQ",
        df_candles=df,
        recent_ticks=[112.0, 112.2, 112.4, 112.5, 112.7, 112.9],
        live_tick_override=(112.9, 12.0, "STALE"),
        now_utc=now_utc,
    )
    assert res["signal"] == "HOLD"
    assert "STALE" in res["reason"]


def test_buying_selling_pressure_proxy_and_80_20_gate(in_memory_db):
    now_utc = datetime.datetime(2026, 12, 1, 5, 0)
    df = _make_bullish_candles(65, now_utc=now_utc)
    last_price = float(df.iloc[-1]["close"])

    # Strong upticks -> buying proxy >= 80%, selling <= 20% -> BUY
    upticks = [last_price - 0.5, last_price - 0.4, last_price - 0.3, last_price - 0.2, last_price - 0.1, last_price]
    res_buy = evaluate_intraday_signal(
        db=in_memory_db,
        symbol="STRONG-EQ",
        df_candles=df,
        recent_ticks=upticks,
        live_tick_override=(last_price, 1.0, "LIVE_CONNECTED"),
        now_utc=now_utc,
    )
    assert res_buy["buying_pressure_proxy"] >= 80.0
    assert res_buy["selling_pressure_proxy"] <= 20.0
    assert "not order-book" in calculate_buying_selling_pressure_proxy(df.iloc[-1], upticks)["proxy_disclaimer"]
    assert res_buy["signal"] == "BUY"

    # Weak downtick flow -> drops buying pressure below 80% -> HOLD
    downticks = [last_price + 0.5, last_price + 0.4, last_price + 0.3, last_price + 0.2, last_price + 0.1, last_price]
    res_hold = evaluate_intraday_signal(
        db=in_memory_db,
        symbol="WEAK-EQ",
        df_candles=df,
        recent_ticks=downticks,
        live_tick_override=(last_price, 1.0, "LIVE_CONNECTED"),
        now_utc=now_utc,
    )
    assert res_hold["buying_pressure_proxy"] < 80.0
    assert res_hold["signal"] == "HOLD"


def test_historical_live_volume_normalization():
    """Large historical share volumes must NOT suppress live tick_count SMA comparisons."""
    dates_hist = pd.date_range("2026-11-30 03:45", periods=25, freq="5min")
    dates_live = pd.date_range("2026-12-01 03:45", periods=25, freq="5min")
    df = pd.DataFrame({
        "candle_start": list(dates_hist) + list(dates_live),
        "open": [100.0] * 50,
        "high": [101.0] * 50,
        "low": [99.0] * 50,
        "close": [100.5] * 50,
        "volume": [50000] * 25 + [0] * 25,
        "tick_count": [0] * 25 + [40] * 24 + [80],  # 2x live activity surge on final bar!
        "source": ["historical"] * 25 + ["live"] * 25,
    })
    res = calculate_intraday_indicators(df)
    assert res.iloc[-1]["vol_ratio"] > 1.5


def test_evaluate_position_exit_includes_bearish_reversal():
    pos = IntradayPosition(
        symbol="TEST-EQ",
        quantity=10,
        entry_price=100.0,
        current_price=100.5,
        stop_loss=98.0,
        target=106.0,
        status="OPEN",
    )
    exit_needed, reason = evaluate_position_exit(
        pos,
        current_ltp=100.2,
        is_square_off_time=False,
        latest_candle={"close": 99.0, "ema_50": 100.0, "vwap": 100.5},
    )
    assert exit_needed is True
    assert reason == "BEARISH_REVERSAL"


# ----------------------------------------------------------------------
# 5. Safe 15:15 Square-Off & Restart Recovery Tests
# ----------------------------------------------------------------------
def test_square_off_blocks_stale_price_and_alerts(in_memory_db):
    """At 15:15 IST, stale/missing live tick MUST block close and emit CRITICAL alert."""
    open_intraday_position(in_memory_db, "STALE-EQ", 10, 100.0, 98.0, 106.0)
    # Insert stale tick (2 minutes old)
    stale_time = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None) - datetime.timedelta(minutes=2)
    in_memory_db.add(MarketTick(symbol="STALE-EQ", token="123", exchange="NSE", ltp=99.5, received_at=stale_time))
    in_memory_db.commit()

    eng = IntradayPaperEngine()
    open_positions = in_memory_db.query(IntradayPosition).filter(IntradayPosition.status == "OPEN").all()
    sq_time = datetime.datetime(2026, 12, 1, 15, 16, tzinfo=IST)

    eng._monitor_open_positions(in_memory_db, open_positions, sq_time)

    # Position must remain OPEN (never closed on stale price!)
    pos = in_memory_db.query(IntradayPosition).filter(IntradayPosition.symbol == "STALE-EQ").first()
    assert pos.status == "OPEN"
    assert pos.quantity == 10
    assert "STALE-EQ" in eng._unresolved_square_off

    alerts = in_memory_db.query(IntradayEngineEvent).filter(IntradayEngineEvent.level == "CRITICAL").all()
    assert len(alerts) >= 1


def test_intraday_engine_stopped_by_default_and_restart_recovery(in_memory_db):
    """Engine is STOPPED by default; if OPEN positions exist on restart, guard monitors exits without enabling new entries."""
    eng = IntradayPaperEngine()
    assert eng.is_running() is False

    # Inject an OPEN position in isolated DB and verify recover_existing_positions activates guard ONLY
    open_intraday_position(in_memory_db, "RECOV-EQ", 10, 100.0, 99.0, 103.0)

    class _CtxSession:
        def __enter__(self):
            return in_memory_db
        def __exit__(self, *args):
            pass

    with patch("app.intraday.engine.SessionLocal", return_value=_CtxSession()):
        recovered = eng.recover_existing_positions()
        assert recovered is True
        assert eng.is_running() is False  # New entries remain STOPPED!
        assert eng._protection_running is True
        eng._stop_protection_monitor()
