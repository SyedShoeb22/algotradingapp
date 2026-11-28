"""Paper-trading engine.

For every watchlist symbol the engine:

1. Claims the newest completed candle (duplicate protection via the
   UNIQUE constraint on ``paper_processed_candles``).
2. Runs the stale-data check -- candles older than
   ``MAX_CANDLE_AGE_MINUTES`` are skipped.
3. Evaluates the strategy (EMA/RSI/MACD) on that candle.
4. Executes paper trades against the symbol's *own* paper account,
   honouring per-symbol and global risk limits.

Real order execution is never performed.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy.exc import IntegrityError

from app.core.config import (
    GLOBAL_MAX_OPEN_POSITIONS,
    MAX_CANDLE_AGE_MINUTES,
    MIN_CANDLES_FOR_SIGNAL,
    STRATEGY_NAME,
)
from app.core.database import SessionLocal
from app.core.events import log_event
from app.core.models import (
    Candle,
    MarketTick,
    PaperAccount,
    PaperPosition,
    PaperTrade,
    ProcessedCandle,
    WatchlistSymbol,
)
from app.strategy.indicators import calculate_indicators, load_candles
from app.strategy.signals import signal_for_row


def _utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


# Global paper-account safeguards. These limits block new BUYs only.
DAILY_REALIZED_LOSS_LIMIT_PCT = 0.02
MAX_TOTAL_OPEN_EXPOSURE_PCT = 0.50


def _buy_risk_rejection(db, proposed_value: float) -> str | None:
    """Return a rejection reason when a proposed BUY breaches global limits."""
    accounts = db.query(PaperAccount).all()
    total_capital = sum(
        max(float(account.initial_capital or 0), 0)
        for account in accounts
    )

    if total_capital <= 0:
        return "Global paper capital is unavailable; BUY blocked."

    # Daily boundary is midnight Asia/Kolkata, converted to UTC-naive
    # to match the database's stored timestamps.
    local_now = datetime.now(ZoneInfo("Asia/Kolkata"))
    local_midnight = local_now.replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    day_start_utc = (
        local_midnight.astimezone(timezone.utc).replace(tzinfo=None)
    )

    todays_sells = (
        db.query(PaperTrade)
        .filter(
            PaperTrade.side == "SELL",
            PaperTrade.status == "PAPER",
            PaperTrade.executed_at >= day_start_utc,
        )
        .all()
    )
    daily_realized_pnl = sum(
        float(trade.pnl or 0) for trade in todays_sells
    )
    daily_loss_limit = total_capital * DAILY_REALIZED_LOSS_LIMIT_PCT

    if daily_realized_pnl <= -daily_loss_limit:
        return (
            f"Daily realized-loss limit reached "
            f"(P&L ₹{daily_realized_pnl:,.2f}; "
            f"limit ₹{daily_loss_limit:,.2f})."
        )

    open_positions = (
        db.query(PaperPosition)
        .filter(PaperPosition.quantity > 0)
        .all()
    )
    current_exposure = sum(
        int(position.quantity or 0)
        * float(position.last_price or position.average_price or 0)
        for position in open_positions
    )
    exposure_limit = total_capital * MAX_TOTAL_OPEN_EXPOSURE_PCT

    if current_exposure + proposed_value > exposure_limit:
        return (
            f"Global exposure limit would be exceeded "
            f"(current ₹{current_exposure:,.2f} + "
            f"proposed ₹{proposed_value:,.2f}; "
            f"limit ₹{exposure_limit:,.2f})."
        )

    return None


def is_t2t_same_day_exit_blocked(
    db,
    symbol: str,
    position: PaperPosition | None = None,
    current_dt_utc: datetime | None = None,
) -> tuple[bool, str]:
    """Check if a Trade-for-Trade (BE series) symbol is blocked from same-day paper SELL.

    On NSE, Trade-for-Trade (BE series) stocks mandate 100% upfront margin and gross delivery
    settlement. Intraday squaring off (selling on the same day as purchase) is disallowed.
    Exit is permitted only on a subsequent trading day.
    Applies specifically to ARVEE-BE and any -BE series stocks. Other candidate stocks (-EQ) are untouched.
    """
    if not (symbol == "ARVEE-BE" or symbol.endswith("-BE")):
        return False, ""

    current_utc = current_dt_utc or _utcnow()
    current_ist = current_utc.replace(tzinfo=timezone.utc).astimezone(ZoneInfo("Asia/Kolkata"))

    opened_dt = None

    # Check the latest BUY trade in paper_trades
    latest_buy = (
        db.query(PaperTrade)
        .filter(
            PaperTrade.symbol == symbol,
            PaperTrade.side == "BUY",
            PaperTrade.status == "PAPER",
        )
        .order_by(PaperTrade.executed_at.desc())
        .first()
    )
    if latest_buy and latest_buy.executed_at:
        opened_dt = latest_buy.executed_at
    elif position and position.opened_at:
        opened_dt = position.opened_at

    if opened_dt:
        if opened_dt.tzinfo is None:
            opened_utc = opened_dt.replace(tzinfo=timezone.utc)
        else:
            opened_utc = opened_dt.astimezone(timezone.utc)
        opened_ist = opened_utc.astimezone(ZoneInfo("Asia/Kolkata"))

        if opened_ist.date() >= current_ist.date():
            return True, (
                f"Trade-for-Trade (BE series) delivery restriction: same-day SELL blocked for {symbol}. "
                f"Position opened on {opened_ist.strftime('%Y-%m-%d %H:%M:%S')} IST; "
                f"exit permitted only on a subsequent trading day."
            )

    return False, ""


# Empty until each stock passes documented AAOIFI business and
# financial-ratio screening. Never infer approval from an index or label.
AAOIFI_APPROVED_SYMBOLS = frozenset()


def _latest_fresh_live_tick(db, symbol: str, max_age_seconds: int = 5):
    """Return a fresh NSE tick only for the active LIVE engine and token."""
    try:
        from app.paper.runner import get_engine
        engine = get_engine()
        if engine is None or engine.simulate:
            return None
    except Exception:
        return None

    watch = (
        db.query(WatchlistSymbol)
        .filter(WatchlistSymbol.symbol == symbol)
        .first()
    )
    if not watch or not watch.token or str(watch.token).startswith("SIM-"):
        from app.core.candidates import get_candidate_by_symbol
        cand = get_candidate_by_symbol(symbol)
        if not cand or not cand.get("token") or str(cand["token"]).startswith("SIM-"):
            return None
        token_str = str(cand["token"])
    else:
        token_str = str(watch.token)

    cutoff = _utcnow() - timedelta(seconds=max_age_seconds)
    return (
        db.query(MarketTick)
        .filter(
            MarketTick.symbol == symbol,
            MarketTick.token == token_str,
            MarketTick.exchange == "NSE",
            MarketTick.ltp > 0,
            MarketTick.received_at >= cutoff,
        )
        .order_by(MarketTick.received_at.desc())
        .first()
    )


def _claim_candle(db, symbol: str, interval: str, candle_start) -> bool:
    """Atomically claim a candle. False => already processed (duplicate)."""

    db.add(
        ProcessedCandle(
            symbol=symbol,
            interval=interval,
            candle_start=candle_start,
            signal="PENDING",
        )
    )
    try:
        db.commit()
        return True
    except IntegrityError:
        db.rollback()
        return False


def _set_claimed_signal(db, symbol, interval, candle_start, signal):
    row = (
        db.query(ProcessedCandle)
        .filter_by(
            symbol=symbol,
            interval=interval,
            candle_start=candle_start,
        )
        .first()
    )
    if row:
        row.signal = signal
        db.commit()


def open_position_count(db) -> int:
    return (
        db.query(PaperPosition)
        .filter(PaperPosition.quantity > 0)
        .count()
    )


def evaluate_symbol(
    symbol: str,
    interval: str = "5min",
    db=None,
) -> dict:
    """Evaluate one symbol on its newest completed candle.

    Returns a result dict with ``status`` in
    {TRADED, SIGNAL_ONLY, DUPLICATE, STALE, NO_DATA, WARMUP, SKIPPED, ERROR}.
    """

    own_session = db is None
    db = db or SessionLocal()

    try:
        entry = (
            db.query(WatchlistSymbol)
            .filter(
                WatchlistSymbol.symbol == symbol,
                WatchlistSymbol.interval == interval,
            )
            .first()
        )
        if entry is None or not entry.enabled:
            from app.core.candidates import is_candidate_approved
            if is_candidate_approved(symbol):
                initial_capital = 100000.0
                max_position_value = 20000.0
                max_position_pct = 0.20
            else:
                return {"status": "SKIPPED", "reason": "symbol not enabled"}
        else:
            initial_capital = entry.initial_capital
            max_position_value = entry.max_position_value
            max_position_pct = entry.max_position_pct

        from app.paper.runner import get_engine
        active_engine = get_engine()
        simulation_mode = bool(active_engine and active_engine.simulate)
        required_source = "simulated" if simulation_mode else "live"

        latest = (
            db.query(Candle)
            .filter(
                Candle.symbol == symbol,
                Candle.interval == interval,
                Candle.source == required_source,
            )
            .order_by(Candle.candle_start.desc())
            .first()
        )
        if latest is None:
            return {"status": "NO_DATA", "reason": "no candles yet"}

        # ---- Stale-data check -------------------------------------
        age_minutes = (_utcnow() - latest.candle_start).total_seconds() / 60
        if age_minutes > MAX_CANDLE_AGE_MINUTES:
            log_event(
                "WARN", "paper",
                f"{symbol}: skipped stale candle "
                f"{latest.candle_start} (age {age_minutes:.1f} min)",
            )
            return {
                "status": "STALE",
                "reason": f"candle age {age_minutes:.1f} min",
            }

        # ---- Indicators / signal -----------------------------------
        allowed_sources = (
            ("simulated",) if simulation_mode else ("historical", "live")
        )
        df = calculate_indicators(
            load_candles(symbol, interval, days=30, sources=allowed_sources)
        )
        if df.empty:
            return {"status": "WARMUP", "reason": "no permitted candles"}
        df = df[df["candle_start"] <= latest.candle_start]

        # The evaluated candle itself must be the exact required source.
        if df.empty or df.iloc[-1]["candle_start"] != latest.candle_start:
            return {
                "status": "WAITING_FOR_LIVE_CANDLE" if not simulation_mode
                else "WAITING_FOR_SIMULATED_CANDLE",
                "reason": "latest completed candle is not from the active feed",
            }

        if len(df) < MIN_CANDLES_FOR_SIGNAL:
            if not _claim_candle(db, symbol, interval, latest.candle_start):
                return {"status": "DUPLICATE", "reason": "candle already processed"}
            _set_claimed_signal(db, symbol, interval, latest.candle_start, "HOLD")
            return {
                "status": "WARMUP",
                "reason": f"only {len(df)} candles (need {MIN_CANDLES_FOR_SIGNAL})",
            }

        row = df.iloc[-1]
        signal, reason = signal_for_row(row)

        if signal == "BUY":
            from app.core.candidates import is_candidate_approved, is_execution_enabled
            is_approved = (symbol in AAOIFI_APPROVED_SYMBOLS) or is_candidate_approved(symbol)
            if not is_approved:
                return {
                    "status": "SHARIAH_BLOCKED",
                    "signal": signal,
                    "reason": (
                        "AAOIFI screening / candidate approval is not verified for this symbol; "
                        "BUY is disabled."
                    ),
                }

            if is_candidate_approved(symbol) and not is_execution_enabled(symbol):
                return {
                    "status": "EXECUTION_DISABLED",
                    "signal": signal,
                    "reason": (
                        f"Paper execution is disabled for approved candidate {symbol}."
                    ),
                }

        candle_price = float(row["close"])

        live_tick = None
        if signal in ("BUY", "SELL") and not simulation_mode:
            live_tick = _latest_fresh_live_tick(db, symbol)
            if live_tick is None:
                return {
                    "status": "STALE_PRICE",
                    "signal": signal,
                    "reason": "No fresh matching LIVE NSE tick (max age 5 seconds)",
                    "candle_start": str(latest.candle_start),
                }
            price = round(float(live_tick.ltp), 2)
        else:
            price = candle_price

        if not _claim_candle(db, symbol, interval, latest.candle_start):
            return {"status": "DUPLICATE", "reason": "candle already processed"}

        _set_claimed_signal(db, symbol, interval, latest.candle_start, signal)

        result = {
            "status": "SIGNAL_ONLY",
            "signal": signal,
            "reason": reason,
            "price": price,
            "candle_start": str(latest.candle_start),
        }

        if signal == "HOLD":
            if not simulation_mode:
                hold_tick = _latest_fresh_live_tick(db, symbol)
                if hold_tick is not None:
                    _mark_position_price(db, symbol, round(float(hold_tick.ltp), 2))
            return result

        # ---- Execution against the symbol's own paper account ------
        # (queried inside THIS session; never mix sessions mid-trade)
        account = (
            db.query(PaperAccount)
            .filter(PaperAccount.symbol == symbol)
            .first()
        )
        if account is None:
            account = PaperAccount(
                symbol=symbol,
                initial_capital=initial_capital,
                cash=initial_capital,
            )
            db.add(account)
            db.commit()
            db.refresh(account)
            log_event(
                "INFO", "paper",
                f"Opened paper account for {symbol} "
                f"with Rs.{initial_capital:,.0f}",
            )

        position = (
            db.query(PaperPosition)
            .filter(PaperPosition.symbol == symbol)
            .first()
        )

        if signal == "BUY":
            if position is not None and position.quantity > 0:
                return result  # already invested; HOLD effectively
            if open_position_count(db) >= GLOBAL_MAX_OPEN_POSITIONS:
                log_event(
                    "WARN", "paper",
                    f"{symbol}: BUY rejected - global limit of "
                    f"{GLOBAL_MAX_OPEN_POSITIONS} open positions reached",
                )
                return {**result, "status": "SKIPPED",
                        "reason": "global position limit reached"}

            budget = min(max_position_value,
                           account.cash * max_position_pct)
            quantity = int(budget // price)
            if quantity < 1:
                log_event(
                    "WARN", "paper",
                    f"{symbol}: BUY rejected - insufficient cash "
                    f"(cash={account.cash:.2f}, price={price:.2f})",
                )
                return {**result, "status": "SKIPPED",
                        "reason": "insufficient cash"}

            trade_value = round(quantity * price, 2)
            risk_rejection = _buy_risk_rejection(db, trade_value)
            if risk_rejection:
                log_event("WARN", "paper", f"{symbol}: BUY blocked - {risk_rejection}")
                return {**result, "status": "RISK_BLOCKED",
                        "reason": risk_rejection}

            account.cash = round(account.cash - trade_value, 2)
            account.updated_at = _utcnow()

            old_qty = position.quantity if position else 0
            if position is None:
                position = PaperPosition(symbol=symbol, quantity=0)
                db.add(position)
            position.quantity = quantity
            position.average_price = price
            position.last_price = price
            position.unrealized_pnl = 0.0
            if old_qty == 0 or not position.opened_at:
                position.opened_at = _utcnow()
            position.updated_at = _utcnow()

            db.add(
                PaperTrade(
                    symbol=symbol,
                    side="BUY",
                    quantity=quantity,
                    price=price,
                    trade_value=trade_value,
                    signal_candle=latest.candle_start,
                    strategy=STRATEGY_NAME,
                    status="PAPER",
                    executed_at=_utcnow(),
                )
            )
            db.commit()

            log_event(
                "INFO", "paper",
                f"{symbol}: BUY {quantity} @ {price:.2f} "
                f"(value Rs.{trade_value:,.0f})",
            )
            return {
                **result,
                "status": "TRADED",
                "quantity": quantity,
                "cash": account.cash,
            }

        if signal == "SELL":
            if position is None or position.quantity <= 0:
                return result  # nothing to exit

            # ---- Trade-for-Trade (BE series) delivery restriction ----
            t2t_blocked, t2t_reason = is_t2t_same_day_exit_blocked(db, symbol, position)
            if t2t_blocked:
                log_event("WARN", "paper", f"{symbol}: SELL blocked - {t2t_reason}")
                _set_claimed_signal(db, symbol, interval, latest.candle_start, "HOLD")
                if not simulation_mode:
                    _mark_position_price(db, symbol, price)
                return {
                    **result,
                    "status": "T2T_HOLD",
                    "signal": "HOLD",
                    "reason": t2t_reason,
                }

            quantity = position.quantity
            trade_value = round(quantity * price, 2)
            pnl = round((price - (position.average_price or price)) * quantity, 2)

            account.cash = round(account.cash + trade_value, 2)
            account.realized_pnl = round(account.realized_pnl + pnl, 2)
            account.updated_at = _utcnow()

            position.quantity = 0
            position.unrealized_pnl = 0.0
            position.last_price = price
            position.opened_at = None
            position.updated_at = _utcnow()

            db.add(
                PaperTrade(
                    symbol=symbol,
                    side="SELL",
                    quantity=quantity,
                    price=price,
                    trade_value=trade_value,
                    pnl=pnl,
                    signal_candle=latest.candle_start,
                    strategy=STRATEGY_NAME,
                    status="PAPER",
                )
            )
            db.commit()

            log_event(
                "INFO", "paper",
                f"{symbol}: SELL {quantity} @ {price:.2f} "
                f"(P&L Rs.{pnl:+,.0f})",
            )
            return {
                **result,
                "status": "TRADED",
                "quantity": quantity,
                "pnl": pnl,
                "cash": account.cash,
            }

        return result

    except Exception as error:  # noqa: BLE001
        db.rollback()
        log_event("ERROR", "paper", f"{symbol} evaluation failed: {error}")
        return {"status": "ERROR", "reason": str(error)}

    finally:
        if own_session:
            db.close()


def _mark_position_price(db, symbol: str, price: float):
    position = (
        db.query(PaperPosition)
        .filter(PaperPosition.symbol == symbol)
        .first()
    )
    if position and position.quantity > 0:
        position.last_price = price
        if position.average_price:
            position.unrealized_pnl = round(
                (price - position.average_price) * position.quantity, 2
            )
        db.commit()


def refresh_position_prices():
    """Mark open positions only from fresh, matching LIVE NSE ticks."""

    with SessionLocal() as db:
        positions = (
            db.query(PaperPosition)
            .filter(PaperPosition.quantity > 0)
            .all()
        )
        if not positions:
            return

        changed = False
        for position in positions:
            tick = _latest_fresh_live_tick(db, position.symbol)
            if tick is None:
                continue

            position.last_price = round(float(tick.ltp), 2)
            if position.average_price:
                position.unrealized_pnl = round(
                    (position.last_price - position.average_price)
                    * position.quantity,
                    2,
                )
            changed = True

        if changed:
            db.commit()


def evaluate_all(
    interval: str = "5min",
    use_candidates: bool = False,
) -> dict[str, dict]:
    """Evaluate every enabled watchlist symbol or candidate symbol once."""
    if use_candidates:
        from app.core.candidates import get_candidate_symbols
        symbols = get_candidate_symbols()
    else:
        with SessionLocal() as db:
            symbols = [
                row.symbol
                for row in db.query(WatchlistSymbol)
                .filter(
                    WatchlistSymbol.enabled == 1,
                    WatchlistSymbol.interval == interval,
                )
                .all()
            ]

    return {symbol: evaluate_symbol(symbol, interval) for symbol in symbols}


def normalize_symbol(symbol: str) -> str:
    """Normalize user-entered symbol, e.g. TCS -> TCS-EQ or ARVEE -> ARVEE-BE."""
    s = symbol.strip().upper()
    if not s:
        raise ValueError("Symbol cannot be empty")
    from app.core.candidates import get_candidate_by_symbol
    cand = get_candidate_by_symbol(s)
    if cand:
        return cand["symbol"]
    with SessionLocal() as db:
        exact = db.query(WatchlistSymbol).filter(WatchlistSymbol.symbol == s).first()
        if exact:
            return exact.symbol
        if "-" not in s:
            suffixed = db.query(WatchlistSymbol).filter(WatchlistSymbol.symbol == f"{s}-EQ").first()
            if suffixed:
                return suffixed.symbol
            return f"{s}-EQ"
    return s


def get_current_stock_price(symbol: str, db=None) -> float:
    """Get price only from the active watchlist token; never fake LIVE prices."""
    own_session = db is None
    db = db or SessionLocal()
    try:
        watch = (
            db.query(WatchlistSymbol)
            .filter(WatchlistSymbol.symbol == symbol)
            .first()
        )
        if watch is None or not watch.token:
            from app.core.candidates import get_candidate_by_symbol
            cand = get_candidate_by_symbol(symbol)
            if not cand or not cand.get("token"):
                return 0.0
            token_str = str(cand["token"])
            exchange_str = str(cand.get("exchange", "NSE"))
        else:
            token_str = str(watch.token)
            exchange_str = watch.exchange

        from app.paper.runner import get_engine
        active_engine = get_engine()
        simulation_mode = bool(active_engine and active_engine.simulate)

        tick = (
            db.query(MarketTick)
            .filter(
                MarketTick.symbol == symbol,
                MarketTick.token == token_str,
                MarketTick.exchange == exchange_str,
            )
            .order_by(MarketTick.received_at.desc())
            .first()
        )
        if tick and tick.ltp > 0:
            return round(tick.ltp, 2)

        allowed_source = "simulated" if simulation_mode else "live"
        candle = (
            db.query(Candle)
            .filter(
                Candle.symbol == symbol,
                Candle.source == allowed_source,
            )
            .order_by(Candle.candle_start.desc())
            .first()
        )
        if candle and candle.close > 0:
            return round(candle.close, 2)

        return 0.0
    finally:
        if own_session:
            db.close()

def execute_paper_order(
    symbol: str,
    side: str,
    quantity: int,
    price: float | None = None,
    strategy: str = "MANUAL",
    enable_auto_trading: bool | None = False,
    initial_capital: float = 100000.0,
    db=None,
) -> dict:
    """Execute an immediate paper trade for the specified stock.
    
    Creates/updates paper account, position, and trade history.
    Never executes real broker orders.
    """
    if quantity <= 0:
        raise ValueError("Quantity must be greater than 0")

    side = side.strip().upper()
    if side not in ("BUY", "SELL"):
        raise ValueError(f"Invalid order side: {side}. Must be BUY or SELL")

    norm_symbol = normalize_symbol(symbol)
    own_session = db is None
    db = db or SessionLocal()

    try:
        # Preflight first: no watchlist/account/position mutation before
        # engine, LIVE feed, symbol and compliance checks have passed.
        from app.paper.runner import get_engine
        active_engine = get_engine()

        if active_engine is None or active_engine._stop.is_set():
            raise ValueError(
                "Trading engine is not running; paper order rejected."
            )

        if active_engine.simulate:
            raise ValueError(
                "SIMULATION mode is disabled; order rejected."
            )

        live_mode = True

        watchlist_entry = (
            db.query(WatchlistSymbol)
            .filter(WatchlistSymbol.symbol == norm_symbol)
            .first()
        )
        from app.core.candidates import is_candidate_approved, is_execution_enabled
        is_cand = is_candidate_approved(norm_symbol)

        if watchlist_entry is None and not is_cand:
            raise ValueError(
                "Unknown symbol: add and verify it in the watchlist or approved candidate universe first."
            )

        if side == "BUY":
            is_approved = (norm_symbol in AAOIFI_APPROVED_SYMBOLS) or is_cand
            if not is_approved:
                raise ValueError(
                    "BUY blocked: AAOIFI Shariah screening / candidate approval is not verified "
                    "for this symbol."
                )
            if is_cand and not is_execution_enabled(norm_symbol):
                raise ValueError(
                    f"BUY blocked: Paper execution is disabled for approved candidate {norm_symbol}."
                )
            if watchlist_entry and not watchlist_entry.enabled:
                raise ValueError(
                    "BUY blocked: symbol is not enabled in the watchlist."
                )

        live_tick = _latest_fresh_live_tick(db, norm_symbol)
        if live_tick is None:
            raise ValueError(
                "LIVE paper order rejected: no fresh matching NSE tick "
                "(maximum age 5 seconds)."
            )

        # 2. Ensure PaperAccount exists
        # 2. Ensure PaperAccount exists
        account = (
            db.query(PaperAccount)
            .filter(PaperAccount.symbol == norm_symbol)
            .first()
        )
        if not account:
            account = PaperAccount(
                symbol=norm_symbol,
                initial_capital=initial_capital,
                cash=initial_capital,
                realized_pnl=0.0,
            )
            db.add(account)
            db.commit()
            db.refresh(account)

        # 3. Get / ensure PaperPosition
        position = (
            db.query(PaperPosition)
            .filter(PaperPosition.symbol == norm_symbol)
            .first()
        )
        if not position:
            position = PaperPosition(
                symbol=norm_symbol,
                quantity=0,
                average_price=0.0,
                last_price=0.0,
                unrealized_pnl=0.0,
            )
            db.add(position)
            db.commit()
            db.refresh(position)

        # 4. Resolve execution price
        # LIVE fills always use the validated Angel One tick.
        # User-supplied prices and candle/simulated fallbacks are SIMULATION-only.
        if live_mode:
            exec_price = round(float(live_tick.ltp), 2)
        else:
            exec_price = float(
                price if price and price > 0
                else get_current_stock_price(norm_symbol, db)
            )
        trade_value = round(quantity * exec_price, 2)

        # 5. Execute BUY or SELL
        if side == "BUY":
            risk_rejection = _buy_risk_rejection(db, trade_value)
            if risk_rejection:
                raise ValueError(f"BUY blocked by global risk controls: {risk_rejection}")

            if account.cash < trade_value:
                raise ValueError(
                    f"Insufficient paper cash: required ₹{trade_value:,.2f}, available ₹{account.cash:,.2f}"
                )

            account.cash = round(account.cash - trade_value, 2)
            account.updated_at = _utcnow()

            old_qty = position.quantity or 0
            new_qty = old_qty + quantity
            old_cost = (position.average_price or 0.0) * old_qty
            new_cost = exec_price * quantity
            new_avg = round((old_cost + new_cost) / new_qty, 2)

            position.quantity = new_qty
            position.average_price = new_avg
            position.last_price = exec_price
            position.unrealized_pnl = round((exec_price - new_avg) * new_qty, 2)
            position.updated_at = _utcnow()
            if old_qty == 0 or not position.opened_at:
                position.opened_at = _utcnow()

            trade = PaperTrade(
                symbol=norm_symbol,
                side="BUY",
                quantity=quantity,
                price=exec_price,
                trade_value=trade_value,
                pnl=None,
                strategy=strategy,
                status="PAPER",
                executed_at=_utcnow(),
            )
            db.add(trade)
            db.commit()
            db.refresh(trade)

            log_event(
                "INFO", "paper",
                f"[{strategy}] {norm_symbol}: BUY {quantity} @ {exec_price:.2f} (Total Rs.{trade_value:,.2f})"
            )

        else:  # SELL
            if (position.quantity or 0) <= 0:
                raise ValueError(f"No open position in {norm_symbol} to sell")
            if quantity > position.quantity:
                raise ValueError(
                    f"Cannot sell {quantity} shares; current holding is {position.quantity} shares of {norm_symbol}"
                )

            # ---- Trade-for-Trade (BE series) delivery restriction ----
            t2t_blocked, t2t_reason = is_t2t_same_day_exit_blocked(db, norm_symbol, position)
            if t2t_blocked:
                raise ValueError(t2t_reason)

            avg_price = position.average_price or exec_price
            pnl = round((exec_price - avg_price) * quantity, 2)

            account.cash = round(account.cash + trade_value, 2)
            account.realized_pnl = round(account.realized_pnl + pnl, 2)
            account.updated_at = _utcnow()

            new_qty = position.quantity - quantity
            position.quantity = new_qty
            position.last_price = exec_price
            if new_qty == 0:
                position.average_price = 0.0
                position.unrealized_pnl = 0.0
                position.opened_at = None
            else:
                position.unrealized_pnl = round((exec_price - position.average_price) * new_qty, 2)
            position.updated_at = _utcnow()

            trade = PaperTrade(
                symbol=norm_symbol,
                side="SELL",
                quantity=quantity,
                price=exec_price,
                trade_value=trade_value,
                pnl=pnl,
                strategy=strategy,
                status="PAPER",
                executed_at=_utcnow(),
            )
            db.add(trade)
            db.commit()
            db.refresh(trade)

            log_event(
                "INFO", "paper",
                f"[{strategy}] {norm_symbol}: SELL {quantity} @ {exec_price:.2f} (P&L Rs.{pnl:+,.2f})"
            )

        return {
            "success": True,
            "trade": {
                "id": trade.id,
                "symbol": trade.symbol,
                "side": trade.side,
                "quantity": trade.quantity,
                "price": trade.price,
                "trade_value": trade.trade_value,
                "pnl": trade.pnl,
                "strategy": trade.strategy,
                "executed_at": str(trade.executed_at),
            },
            "account": {
                "symbol": account.symbol,
                "initial_capital": account.initial_capital,
                "cash": account.cash,
                "realized_pnl": account.realized_pnl,
            },
            "position": {
                "quantity": position.quantity,
                "average_price": position.average_price,
                "last_price": position.last_price,
                "unrealized_pnl": position.unrealized_pnl,
            },
        }

    except Exception:
        db.rollback()
        raise
    finally:
        if own_session:
            db.close()


def get_stock_quote(symbol: str) -> dict:
    """Get current price, account and position for a symbol."""
    norm_symbol = normalize_symbol(symbol)
    with SessionLocal() as db:
        price = get_current_stock_price(norm_symbol, db)
        watchlist_entry = (
            db.query(WatchlistSymbol)
            .filter(WatchlistSymbol.symbol == norm_symbol)
            .first()
        )
        account = (
            db.query(PaperAccount)
            .filter(PaperAccount.symbol == norm_symbol)
            .first()
        )
        position = (
            db.query(PaperPosition)
            .filter(PaperPosition.symbol == norm_symbol)
            .first()
        )

        return {
            "symbol": norm_symbol,
            "input_symbol": symbol.strip().upper(),
            "price": price,
            "exists_in_watchlist": watchlist_entry is not None,
            "auto_trading_enabled": bool(watchlist_entry.enabled) if watchlist_entry else False,
            "account": {
                "initial_capital": account.initial_capital if account else 100000.0,
                "cash": account.cash if account else 100000.0,
                "realized_pnl": account.realized_pnl if account else 0.0,
            },
            "position": (
                {
                    "quantity": position.quantity,
                    "average_price": position.average_price,
                    "last_price": price,
                    "unrealized_pnl": position.unrealized_pnl,
                }
                if position and position.quantity > 0
                else None
            ),
        }
