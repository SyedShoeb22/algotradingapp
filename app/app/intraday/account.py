"""Intraday Paper Account Management.

Maintains an isolated virtual capital pool (Rs 1,00,000) specifically for intraday paper trading:
- Real broker orders are permanently disabled.
- Enforces margin allocation and release.
- Uses strict Asia/Kolkata trading-day boundaries for daily P&L, entry counts,
  consecutive stop-loss halt (2), per-symbol SL lockout, and 30-min cooldown.
- Daily net loss limit (circuit breaker): Rs 1,000 per IST trading day.
- Max accepted entries per day: 3.
- Max simultaneous positions: 3, max aggregate exposure: 50%.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.intraday.costs import calculate_intraday_costs, estimate_position_costs
from app.intraday.models import (
    IntradayAccount,
    IntradayDailyMetrics,
    IntradayEngineEvent,
    IntradayPosition,
    IntradayTrade,
    utcnow,
)

IST = ZoneInfo("Asia/Kolkata")
INITIAL_INTRADAY_CAPITAL = 100000.0
MAX_DAILY_NET_LOSS = 1000.0  # Rs 1,000 max daily net loss circuit breaker
MAX_SIMULTANEOUS_POSITIONS = 3
MAX_ENTRIES_PER_DAY = 3
MAX_CONSECUTIVE_STOP_LOSSES = 2
SYMBOL_COOLDOWN_MINUTES = 30
MAX_AGGREGATE_EXPOSURE_PCT = 0.50  # 50% of capital


def get_current_ist_date(now_ist: datetime | None = None) -> str:
    """Return today's date string in Asia/Kolkata (YYYY-MM-DD)."""
    dt = now_ist or datetime.now(IST)
    return dt.strftime("%Y-%m-%d")


def get_ist_day_bounds_utc(
    ist_date_str: str | None = None,
    now_ist: datetime | None = None,
) -> tuple[datetime, datetime]:
    """Return (day_start_utc_naive, day_end_utc_naive) for the IST trading date."""
    if ist_date_str:
        dt_local = datetime.strptime(ist_date_str, "%Y-%m-%d").replace(tzinfo=IST)
    else:
        dt_ref = now_ist or datetime.now(IST)
        dt_local = dt_ref.astimezone(IST).replace(hour=0, minute=0, second=0, microsecond=0)

    day_start_utc = dt_local.astimezone(timezone.utc).replace(tzinfo=None)
    day_end_utc = day_start_utc + timedelta(days=1)
    return day_start_utc, day_end_utc


def log_intraday_event(db: Session, level: str, source: str, message: str) -> None:
    """Record an event into intraday_engine_events."""
    try:
        event = IntradayEngineEvent(
            level=level,
            source=source,
            message=message[:500],
            created_at=utcnow(),
        )
        db.add(event)
        db.commit()
    except Exception:
        db.rollback()


def get_daily_trade_stats(
    db: Session,
    ist_date_str: str | None = None,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Compute accurate IST trading-day statistics directly from persisted IntradayTrade rows."""
    day_start_utc, day_end_utc = get_ist_day_bounds_utc(ist_date_str=ist_date_str)
    rows = (
        db.query(IntradayTrade)
        .filter(
            IntradayTrade.executed_at >= day_start_utc,
            IntradayTrade.executed_at < day_end_utc,
        )
        .order_by(IntradayTrade.executed_at.asc(), IntradayTrade.id.asc())
        .all()
    )

    entries_count = 0
    sells: list[IntradayTrade] = []
    sl_locked_symbols: set[str] = set()
    last_exit_by_symbol: dict[str, tuple[datetime, str | None]] = {}

    for t in rows:
        if t.side == "BUY":
            entries_count += 1
        elif t.side == "SELL":
            sells.append(t)
            if t.exit_reason == "STOP_LOSS":
                sl_locked_symbols.add(t.symbol)
            last_exit_by_symbol[t.symbol] = (t.executed_at, t.exit_reason)

    winning = sum(1 for t in sells if (t.net_pnl or 0.0) > 0)
    losing = sum(1 for t in sells if (t.net_pnl or 0.0) < 0)
    closed_count = len(sells)
    win_rate_pct = round((winning / closed_count * 100.0), 1) if closed_count > 0 else 0.0

    daily_gross_pnl = round(sum(float(t.gross_pnl or 0.0) for t in sells), 2)
    daily_charges = round(sum(float(t.total_charges or 0.0) for t in sells), 2)
    daily_net_pnl = round(sum(float(t.net_pnl or 0.0) for t in sells), 2)

    consecutive_stop_losses = 0
    for t in reversed(sells):
        if t.exit_reason == "STOP_LOSS":
            consecutive_stop_losses += 1
        else:
            break

    return {
        "date_ist": ist_date_str or get_current_ist_date(),
        "entries_count_today": entries_count,
        "closed_trades_today": closed_count,
        "winning_trades": winning,
        "losing_trades": losing,
        "win_rate_pct": win_rate_pct,
        "daily_gross_pnl": daily_gross_pnl,
        "daily_charges": daily_charges,
        "daily_net_pnl": daily_net_pnl,
        "consecutive_stop_losses": consecutive_stop_losses,
        "sl_locked_symbols": sl_locked_symbols,
        "last_exit_by_symbol": last_exit_by_symbol,
    }


def get_or_create_intraday_account(db: Session) -> IntradayAccount:
    """Fetch the singleton intraday paper account, initializing if needed."""
    account = (
        db.query(IntradayAccount)
        .filter(IntradayAccount.account_id == "INTRADAY_DEFAULT")
        .first()
    )
    today_ist = get_current_ist_date()

    if not account:
        account = IntradayAccount(
            account_id="INTRADAY_DEFAULT",
            initial_capital=INITIAL_INTRADAY_CAPITAL,
            current_cash=INITIAL_INTRADAY_CAPITAL,
            allocated_margin=0.0,
            realized_pnl=0.0,
            total_charges=0.0,
            net_realized_pnl=0.0,
            trades_count_today=0,
            circuit_breaker_tripped=False,
            last_reset_date=today_ist,
            created_at=utcnow(),
            updated_at=utcnow(),
        )
        db.add(account)
        db.commit()
        db.refresh(account)
        log_intraday_event(
            db,
            "INFO",
            "ACCOUNT",
            f"Initialized Intraday Paper Account with virtual capital Rs {INITIAL_INTRADAY_CAPITAL:,.2f}",
        )
        return account

    # Check for daily reset on new trading day
    if account.last_reset_date != today_ist:
        _perform_daily_reset(db, account, today_ist)

    return account


def _perform_daily_reset(db: Session, account: IntradayAccount, today_ist: str) -> None:
    """Perform IST day-boundary reset: archive yesterday's metrics and reset daily counters."""
    yesterday_date = account.last_reset_date or today_ist

    if yesterday_date != today_ist:
        prev_metrics = (
            db.query(IntradayDailyMetrics)
            .filter(IntradayDailyMetrics.date == yesterday_date)
            .first()
        )
        y_stats = get_daily_trade_stats(db, ist_date_str=yesterday_date)
        if not prev_metrics and (y_stats["entries_count_today"] > 0 or y_stats["closed_trades_today"] > 0):
            daily_row = IntradayDailyMetrics(
                date=yesterday_date,
                starting_capital=account.initial_capital,
                ending_capital=round(account.current_cash + account.allocated_margin, 2),
                realized_pnl=y_stats["daily_gross_pnl"],
                total_charges=y_stats["daily_charges"],
                net_pnl=y_stats["daily_net_pnl"],
                total_trades=y_stats["closed_trades_today"],
                winning_trades=y_stats["winning_trades"],
                losing_trades=y_stats["losing_trades"],
                win_rate=y_stats["win_rate_pct"],
                max_drawdown=0.0,
                circuit_breaker_tripped=account.circuit_breaker_tripped,
                created_at=utcnow(),
                updated_at=utcnow(),
            )
            db.add(daily_row)

    account.trades_count_today = 0
    account.circuit_breaker_tripped = False
    account.last_reset_date = today_ist
    account.updated_at = utcnow()
    db.commit()
    log_intraday_event(
        db,
        "INFO",
        "ACCOUNT",
        f"Reset intraday daily counters for {today_ist}. Cash: Rs {account.current_cash:,.2f}",
    )


def check_circuit_breaker(
    account: IntradayAccount,
    total_unrealized_pnl: float = 0.0,
    db: Session | None = None,
) -> bool:
    """Determine if daily loss circuit breaker has tripped (Rs 1,000 daily net loss limit)."""
    if account.circuit_breaker_tripped:
        return True

    if db is not None:
        daily_stats = get_daily_trade_stats(db)
        daily_net = daily_stats["daily_net_pnl"]
    else:
        daily_net = account.net_realized_pnl

    effective_daily_pnl = daily_net + total_unrealized_pnl

    if effective_daily_pnl <= -MAX_DAILY_NET_LOSS:
        account.circuit_breaker_tripped = True
        return True
    return False


def check_symbol_entry_eligibility(
    db: Session,
    symbol: str,
    now_utc: datetime | None = None,
) -> tuple[bool, str | None]:
    """Check persistent per-day global and symbol-specific entry restrictions."""
    now_ref = now_utc or utcnow()
    daily_stats = get_daily_trade_stats(db, now_utc=now_ref)

    if daily_stats["entries_count_today"] >= MAX_ENTRIES_PER_DAY:
        return False, f"Daily limit reached: maximum {MAX_ENTRIES_PER_DAY} accepted entries per day."

    if daily_stats["consecutive_stop_losses"] >= MAX_CONSECUTIVE_STOP_LOSSES:
        return (
            False,
            f"Consecutive stop-loss halt triggered ({daily_stats['consecutive_stop_losses']} consecutive STOP_LOSS exits today).",
        )

    if symbol in daily_stats["sl_locked_symbols"]:
        return False, f"Symbol {symbol} locked out for rest of trading day after STOP_LOSS."

    last_exit = daily_stats["last_exit_by_symbol"].get(symbol)
    if last_exit is not None:
        exit_ts, exit_reason = last_exit
        exit_naive = exit_ts.replace(tzinfo=None) if exit_ts.tzinfo else exit_ts
        elapsed_seconds = (now_ref - exit_naive).total_seconds()
        cooldown_seconds = SYMBOL_COOLDOWN_MINUTES * 60
        if elapsed_seconds < cooldown_seconds:
            mins_left = max(1, int((cooldown_seconds - elapsed_seconds + 59) // 60))
            return (
                False,
                f"Cooldown active for {symbol}: {mins_left}m remaining after {exit_reason or 'EXIT'} (30m minimum).",
            )

    return True, None


def can_enter_intraday_trade(
    db: Session,
    symbol: str,
    required_margin: float,
    now_utc: datetime | None = None,
) -> tuple[bool, str | None]:
    """Validate all intraday risk constraints before allowing a new virtual trade entry."""
    account = get_or_create_intraday_account(db)

    # 1. Daily net loss circuit breaker check (Rs 1,000)
    if account.circuit_breaker_tripped or check_circuit_breaker(account, db=db):
        account.circuit_breaker_tripped = True
        db.commit()
        return False, f"Circuit breaker tripped: daily net loss limit (Rs {MAX_DAILY_NET_LOSS:,.0f}) reached."

    # 2. Persistent daily cap, consecutive SL halt, SL lockout, and 30m cooldown
    sym_ok, sym_reason = check_symbol_entry_eligibility(db, symbol, now_utc=now_utc)
    if not sym_ok:
        return False, sym_reason

    # 3. Existing position for symbol check (no averaging down)
    existing_pos = (
        db.query(IntradayPosition)
        .filter(IntradayPosition.symbol == symbol, IntradayPosition.status == "OPEN")
        .first()
    )
    if existing_pos and existing_pos.quantity > 0:
        return False, f"Position already open for {symbol}. Averaging down is not permitted."

    # 4. Simultaneous positions count check
    open_positions = (
        db.query(IntradayPosition)
        .filter(IntradayPosition.status == "OPEN", IntradayPosition.quantity > 0)
        .all()
    )
    if len(open_positions) >= MAX_SIMULTANEOUS_POSITIONS:
        return False, f"Max simultaneous positions reached ({MAX_SIMULTANEOUS_POSITIONS})."

    # 5. Margin availability check
    if account.current_cash < required_margin:
        return False, f"Insufficient cash margin: requires Rs {required_margin:,.2f}, available Rs {account.current_cash:,.2f}."

    # 6. Aggregate exposure limit check (max 50% of total capital)
    total_capital = account.initial_capital + account.net_realized_pnl
    max_allowed_exposure = total_capital * MAX_AGGREGATE_EXPOSURE_PCT
    proposed_exposure = account.allocated_margin + required_margin

    if proposed_exposure > max_allowed_exposure:
        return False, f"Aggregate exposure limit exceeded: proposed Rs {proposed_exposure:,.2f} exceeds 50% cap (Rs {max_allowed_exposure:,.2f})."

    return True, None


def open_intraday_position(
    db: Session,
    symbol: str,
    quantity: int,
    price: float,
    stop_loss: float,
    target: float,
    signal_candle: datetime | None = None,
    strategy_name: str = "INTRADAY_MOMENTUM_V2",
) -> IntradayPosition:
    """Execute virtual paper BUY, allocate margin, and open position."""
    account = get_or_create_intraday_account(db)
    required_margin = round(price * quantity, 2)

    # Deduct cash, allocate margin
    account.current_cash = round(account.current_cash - required_margin, 2)
    account.allocated_margin = round(account.allocated_margin + required_margin, 2)

    # Record trade leg (BUY)
    trade = IntradayTrade(
        symbol=symbol,
        side="BUY",
        quantity=quantity,
        entry_price=price,
        price=price,
        trade_value=required_margin,
        gross_pnl=0.0,
        total_charges=0.0,
        net_pnl=0.0,
        signal_candle=signal_candle,
        strategy=strategy_name,
        status="PAPER",
        executed_at=utcnow(),
    )
    db.add(trade)
    db.flush()

    daily_stats = get_daily_trade_stats(db)
    account.trades_count_today = daily_stats["entries_count_today"]
    account.updated_at = utcnow()

    # Estimate initial position charges
    cost_est = estimate_position_costs(price, price, quantity)

    position = (
        db.query(IntradayPosition)
        .filter(IntradayPosition.symbol == symbol)
        .first()
    )
    if position:
        position.side = "BUY"
        position.quantity = quantity
        position.entry_price = price
        position.current_price = price
        position.stop_loss = stop_loss
        position.target = target
        position.allocated_margin = required_margin
        position.unrealized_pnl = 0.0
        position.estimated_charges = cost_est["estimated_charges"]
        position.net_unrealized_pnl = cost_est["net_unrealized_pnl"]
        position.status = "OPEN"
        position.entry_time = utcnow()
        position.updated_at = utcnow()
    else:
        position = IntradayPosition(
            symbol=symbol,
            side="BUY",
            quantity=quantity,
            entry_price=price,
            current_price=price,
            stop_loss=stop_loss,
            target=target,
            allocated_margin=required_margin,
            unrealized_pnl=0.0,
            estimated_charges=cost_est["estimated_charges"],
            net_unrealized_pnl=cost_est["net_unrealized_pnl"],
            status="OPEN",
            entry_time=utcnow(),
            updated_at=utcnow(),
        )
        db.add(position)

    db.commit()
    db.refresh(position)

    log_intraday_event(
        db,
        "INFO",
        "EXECUTION",
        f"VIRTUAL BUY {quantity}x {symbol} @ Rs {price:,.2f} | SL: {stop_loss:.2f} | TGT: {target:.2f} | Margin: Rs {required_margin:,.2f}",
    )
    return position


def close_intraday_position(
    db: Session,
    symbol: str,
    exit_price: float,
    exit_reason: str,
    signal_candle: datetime | None = None,
    strategy_name: str = "INTRADAY_MOMENTUM_V2",
) -> IntradayTrade | None:
    """Execute virtual paper SELL, calculate exact Indian costs, release margin, and credit/debit P&L."""
    position = (
        db.query(IntradayPosition)
        .filter(IntradayPosition.symbol == symbol, IntradayPosition.status == "OPEN")
        .first()
    )
    if not position or position.quantity <= 0:
        return None

    account = get_or_create_intraday_account(db)
    quantity = position.quantity
    entry_price = position.entry_price

    # Exact Indian cost calculation
    costs = calculate_intraday_costs(
        buy_price=entry_price,
        sell_price=exit_price,
        quantity=quantity,
    )

    trade_value = round(exit_price * quantity, 2)
    allocated_margin = position.allocated_margin

    # Update account: release margin, apply net P&L
    account.allocated_margin = round(max(0.0, account.allocated_margin - allocated_margin), 2)
    account.current_cash = round(account.current_cash + allocated_margin + costs["net_pnl"], 2)
    account.realized_pnl = round(account.realized_pnl + costs["gross_pnl"], 2)
    account.total_charges = round(account.total_charges + costs["total_charges"], 2)
    account.net_realized_pnl = round(account.net_realized_pnl + costs["net_pnl"], 2)

    # Record trade leg (SELL)
    trade = IntradayTrade(
        symbol=symbol,
        side="SELL",
        quantity=quantity,
        entry_price=entry_price,
        exit_price=exit_price,
        price=exit_price,
        trade_value=trade_value,
        gross_pnl=costs["gross_pnl"],
        brokerage=costs["brokerage"],
        stt=costs["stt"],
        exchange_charges=costs["exchange_charges"],
        gst=costs["gst"],
        sebi_charges=costs["sebi_charges"],
        stamp_duty=costs["stamp_duty"],
        slippage_cost=costs["slippage_cost"],
        total_charges=costs["total_charges"],
        net_pnl=costs["net_pnl"],
        exit_reason=exit_reason,
        signal_candle=signal_candle,
        strategy=strategy_name,
        status="PAPER",
        executed_at=utcnow(),
    )
    db.add(trade)
    db.flush()

    # Check daily circuit breaker using today's IST net P&L
    was_tripped = account.circuit_breaker_tripped
    check_circuit_breaker(account, db=db)
    account.updated_at = utcnow()

    # Close position record
    position.quantity = 0
    position.current_price = exit_price
    position.unrealized_pnl = 0.0
    position.estimated_charges = 0.0
    position.net_unrealized_pnl = 0.0
    position.allocated_margin = 0.0
    position.status = "CLOSED"
    position.updated_at = utcnow()

    db.commit()

    log_intraday_event(
        db,
        "INFO",
        "EXECUTION",
        f"VIRTUAL SELL {quantity}x {symbol} @ Rs {exit_price:,.2f} ({exit_reason}) | Gross P&L: Rs {costs['gross_pnl']:+,.2f} | Charges: Rs {costs['total_charges']:,.2f} | Net P&L: Rs {costs['net_pnl']:+,.2f}",
    )

    if account.circuit_breaker_tripped and not was_tripped:
        log_intraday_event(
            db,
            "WARNING",
            "RISK",
            f"Daily net loss limit (Rs {MAX_DAILY_NET_LOSS:,.0f}) reached. Circuit breaker tripped for today.",
        )

    return trade


def refresh_open_positions_mtm(db: Session, symbol_prices: dict[str, float]) -> None:
    """Update mark-to-market prices and unrealized P&L for all open intraday positions."""
    open_positions = (
        db.query(IntradayPosition)
        .filter(IntradayPosition.status == "OPEN", IntradayPosition.quantity > 0)
        .all()
    )
    if not open_positions:
        return

    account = get_or_create_intraday_account(db)
    total_unrealized = 0.0

    for pos in open_positions:
        ltp = symbol_prices.get(pos.symbol)
        if ltp and ltp > 0:
            pos.current_price = ltp
            costs = estimate_position_costs(pos.entry_price, ltp, pos.quantity)
            pos.unrealized_pnl = costs["gross_unrealized_pnl"]
            pos.estimated_charges = costs["estimated_charges"]
            pos.net_unrealized_pnl = costs["net_unrealized_pnl"]
            pos.updated_at = utcnow()
            total_unrealized += pos.net_unrealized_pnl

    check_circuit_breaker(account, total_unrealized, db=db)
    db.commit()
