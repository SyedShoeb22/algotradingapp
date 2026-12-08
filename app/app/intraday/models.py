"""SQLAlchemy models for the dedicated Intraday Paper Trading Engine.

Completely independent of existing paper trading and watchlist tables.
Tables:
- intraday_accounts: Dedicated virtual capital pool (Rs 1,00,000).
- intraday_positions: Active intraday positions with stop-loss and targets.
- intraday_trades: Executed intraday virtual paper trades with full Indian cost breakdown.
- intraday_daily_metrics: End-of-day summary metrics and circuit breaker tracking.
- intraday_processed_candles: Idempotent duplicate-candle evaluation protection.
- intraday_engine_events: Audit log for intraday engine activities and alerts.
"""

from datetime import datetime, timezone
from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    Integer,
    String,
    UniqueConstraint,
)

from app.core.database import Base


def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


class IntradayAccount(Base):
    __tablename__ = "intraday_accounts"

    id = Column(Integer, primary_key=True)
    account_id = Column(String(50), default="INTRADAY_DEFAULT", unique=True, index=True, nullable=False)
    initial_capital = Column(Float, default=100000.0, nullable=False)
    current_cash = Column(Float, default=100000.0, nullable=False)
    allocated_margin = Column(Float, default=0.0, nullable=False)
    realized_pnl = Column(Float, default=0.0, nullable=False)
    total_charges = Column(Float, default=0.0, nullable=False)
    net_realized_pnl = Column(Float, default=0.0, nullable=False)
    trades_count_today = Column(Integer, default=0, nullable=False)
    circuit_breaker_tripped = Column(Boolean, default=False, nullable=False)
    last_reset_date = Column(String(20), nullable=True)  # YYYY-MM-DD in Asia/Kolkata
    created_at = Column(DateTime, default=utcnow, nullable=False)
    updated_at = Column(DateTime, default=utcnow, nullable=False)


class IntradayPosition(Base):
    __tablename__ = "intraday_positions"

    id = Column(Integer, primary_key=True)
    symbol = Column(String(50), unique=True, index=True, nullable=False)
    side = Column(String(10), default="BUY", nullable=False)
    quantity = Column(Integer, default=0, nullable=False)
    entry_price = Column(Float, nullable=False)
    current_price = Column(Float, nullable=False)
    stop_loss = Column(Float, nullable=False)
    target = Column(Float, nullable=False)
    allocated_margin = Column(Float, nullable=False)
    unrealized_pnl = Column(Float, default=0.0, nullable=False)
    estimated_charges = Column(Float, default=0.0, nullable=False)
    net_unrealized_pnl = Column(Float, default=0.0, nullable=False)
    status = Column(String(20), default="OPEN", nullable=False)  # OPEN, CLOSED
    entry_time = Column(DateTime, default=utcnow, nullable=False)
    updated_at = Column(DateTime, default=utcnow, nullable=False)


class IntradayTrade(Base):
    __tablename__ = "intraday_trades"

    id = Column(Integer, primary_key=True)
    symbol = Column(String(50), index=True, nullable=False)
    side = Column(String(10), nullable=False)  # BUY or SELL
    quantity = Column(Integer, nullable=False)
    entry_price = Column(Float, nullable=True)
    exit_price = Column(Float, nullable=True)
    price = Column(Float, nullable=False)  # Execution price of this leg
    trade_value = Column(Float, nullable=False)
    gross_pnl = Column(Float, default=0.0, nullable=False)
    brokerage = Column(Float, default=0.0, nullable=False)
    stt = Column(Float, default=0.0, nullable=False)
    exchange_charges = Column(Float, default=0.0, nullable=False)
    gst = Column(Float, default=0.0, nullable=False)
    sebi_charges = Column(Float, default=0.0, nullable=False)
    stamp_duty = Column(Float, default=0.0, nullable=False)
    slippage_cost = Column(Float, default=0.0, nullable=False)
    total_charges = Column(Float, default=0.0, nullable=False)
    net_pnl = Column(Float, default=0.0, nullable=False)
    exit_reason = Column(String(50), nullable=True)  # TARGET, STOP_LOSS, AUTO_SQUARE_OFF, MANUAL, BEARISH_REVERSAL
    signal_candle = Column(DateTime, nullable=True)
    strategy = Column(String(100), default="INTRADAY_MOMENTUM_V1", nullable=False)
    status = Column(String(20), default="PAPER", nullable=False)
    executed_at = Column(DateTime, default=utcnow, nullable=False, index=True)


class IntradayDailyMetrics(Base):
    __tablename__ = "intraday_daily_metrics"

    id = Column(Integer, primary_key=True)
    date = Column(String(20), unique=True, index=True, nullable=False)  # YYYY-MM-DD
    starting_capital = Column(Float, default=100000.0, nullable=False)
    ending_capital = Column(Float, default=100000.0, nullable=False)
    realized_pnl = Column(Float, default=0.0, nullable=False)
    total_charges = Column(Float, default=0.0, nullable=False)
    net_pnl = Column(Float, default=0.0, nullable=False)
    total_trades = Column(Integer, default=0, nullable=False)
    winning_trades = Column(Integer, default=0, nullable=False)
    losing_trades = Column(Integer, default=0, nullable=False)
    win_rate = Column(Float, default=0.0, nullable=False)
    max_drawdown = Column(Float, default=0.0, nullable=False)
    circuit_breaker_tripped = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime, default=utcnow, nullable=False)
    updated_at = Column(DateTime, default=utcnow, nullable=False)


class IntradayProcessedCandle(Base):
    """Prevents duplicate signal generation on the same completed candle."""
    __tablename__ = "intraday_processed_candles"

    __table_args__ = (
        UniqueConstraint(
            "symbol",
            "interval",
            "candle_start",
            name="uq_intraday_processed_symbol_interval_start",
        ),
    )

    id = Column(Integer, primary_key=True)
    symbol = Column(String(50), nullable=False, index=True)
    interval = Column(String(10), nullable=False)
    candle_start = Column(DateTime, nullable=False)
    signal = Column(String(20), default="HOLD", nullable=False)
    processed_at = Column(DateTime, default=utcnow, nullable=False)


class IntradayEngineEvent(Base):
    __tablename__ = "intraday_engine_events"

    id = Column(Integer, primary_key=True)
    level = Column(String(10), default="INFO", nullable=False)
    source = Column(String(50), nullable=False, index=True)
    message = Column(String(500), nullable=False)
    created_at = Column(DateTime, default=utcnow, nullable=False, index=True)
