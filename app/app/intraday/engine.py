"""Dedicated Intraday Paper Trading Engine.

Key Architectural Guarantees:
1. Virtual Paper Trading ONLY: Real broker orders permanently disabled.
2. Read-Only Shared Data: Consumes ticks and candles from SQLite database
   produced by the continuously running candidate collector.
   Never attempts to acquire the Angel One WebSocket lock or create a second WS client.
3. Strict Approved Risk Controls:
   - Min buyer pressure proxy >= 80%, max seller pressure proxy <= 20%.
   - Max total estimated loss per trade (incl. charges & slippage): Rs 250.
   - Min net R:R after all estimated costs: 1:2.5.
   - Max daily net loss: Rs 1,000 (IST trading-day boundary).
   - Max 3 accepted entries/day; halt after 2 consecutive stop-losses.
   - Same-day symbol lockout after STOP_LOSS; min 30-min cooldown after any exit.
   - Entry window: 09:30 - 14:45 IST; mandatory square-off at 15:15 IST.
4. Auto Square-Off Safety: Never uses stale prices; alerts & retries if live pricing unavailable.
5. Restart Recovery: Existing OPEN positions retain SL/Target/15:15 square-off monitoring
   even when new entries remain STOPPED.
6. Default State: STOPPED by default for new entries.
"""

from __future__ import annotations

import logging
import os
import threading
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.database import SessionLocal
from app.intraday.account import (
    MAX_CONSECUTIVE_STOP_LOSSES,
    MAX_DAILY_NET_LOSS,
    MAX_ENTRIES_PER_DAY,
    MAX_SIMULTANEOUS_POSITIONS,
    SYMBOL_COOLDOWN_MINUTES,
    check_symbol_entry_eligibility,
    close_intraday_position,
    get_daily_trade_stats,
    get_or_create_intraday_account,
    log_intraday_event,
    open_intraday_position,
    refresh_open_positions_mtm,
)
from app.intraday.eligibility import get_intraday_eligible_candidates
from app.intraday.models import (
    IntradayPosition,
    IntradayProcessedCandle,
    utcnow,
)
from app.intraday.risk import (
    MAX_TOTAL_LOSS_PER_TRADE,
    MIN_NET_RR_RATIO,
    get_current_ist_time,
    is_entry_window_active,
    is_square_off_due,
    validate_trade_risk,
)
from app.intraday.strategy import (
    MAX_SELLER_STRENGTH_PCT,
    MIN_BUYER_STRENGTH_PCT,
    calculate_intraday_indicators,
    evaluate_intraday_signal,
    evaluate_position_exit,
    get_latest_live_tick,
    load_intraday_candles,
)

logger = logging.getLogger(__name__)
IST = ZoneInfo("Asia/Kolkata")


class IntradayPaperEngine:
    """Independent Intraday Paper Execution Engine."""

    def __init__(self, loop_interval_seconds: float = 3.0):
        self.loop_interval = loop_interval_seconds
        self._running = False
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._started_at: datetime | None = None
        self._lock = threading.Lock()
        self._last_square_off_date: str | None = None

        # Restart-recovery protection monitor for pre-existing OPEN positions
        self._protection_running = False
        self._protection_stop_event = threading.Event()
        self._protection_thread: threading.Thread | None = None

        # Diagnostics caches
        self._latest_evaluations: dict[str, dict[str, Any]] = {}
        self._last_rejection_reasons: dict[str, str] = {}
        self._unresolved_square_off: dict[str, dict[str, Any]] = {}
        self._last_alert_ts: dict[str, float] = {}

    def is_running(self) -> bool:
        return self._running

    def _rate_limited_event(
        self,
        db: Session,
        key: str,
        level: str,
        source: str,
        message: str,
        min_interval_seconds: float = 30.0,
    ) -> None:
        """Emit an event at most once per min_interval_seconds for a given dedup key."""
        now_mono = datetime.now().timestamp()
        last_ts = self._last_alert_ts.get(key, 0.0)
        if (now_mono - last_ts) >= min_interval_seconds:
            self._last_alert_ts[key] = now_mono
            log_intraday_event(db, level, source, message)

    def recover_existing_positions(self) -> bool:
        """Ensure open intraday positions retain SL/square-off monitoring across service restarts.

        Does NOT enable new entries (_running stays False).
        """
        try:
            with SessionLocal() as db:
                open_positions = (
                    db.query(IntradayPosition)
                    .filter(IntradayPosition.status == "OPEN", IntradayPosition.quantity > 0)
                    .all()
                )
                if not open_positions:
                    return False

                symbols = [p.symbol for p in open_positions]
                with self._lock:
                    if self._running or self._protection_running:
                        return True
                    self._protection_stop_event.clear()
                    self._protection_running = True
                    self._protection_thread = threading.Thread(
                        target=self._run_protection_loop,
                        name="IntradayPositionGuard",
                        daemon=True,
                    )
                    self._protection_thread.start()

                log_intraday_event(
                    db,
                    "WARNING",
                    "RECOVERY",
                    f"Restart recovery: {len(symbols)} open intraday position(s) ({', '.join(symbols)}) attached to SL/Target/15:15 square-off monitor. New entries remain STOPPED.",
                )
                return True
        except Exception as exc:
            logger.warning("Intraday restart recovery skipped: %s", exc)
            return False

    def _stop_protection_monitor(self) -> None:
        self._protection_stop_event.set()
        self._protection_running = False
        if self._protection_thread and self._protection_thread.is_alive():
            if threading.current_thread() is not self._protection_thread:
                self._protection_thread.join(timeout=3.0)
        self._protection_thread = None

    def _run_protection_loop(self) -> None:
        """Monitor ONLY existing open positions for SL/Target/Bearish/15:15 square-off while STOPPED."""
        while not self._protection_stop_event.is_set() and not self._running:
            try:
                with SessionLocal() as db:
                    open_positions = (
                        db.query(IntradayPosition)
                        .filter(IntradayPosition.status == "OPEN", IntradayPosition.quantity > 0)
                        .all()
                    )
                    if not open_positions:
                        self._protection_running = False
                        break
                    self._monitor_open_positions(db, open_positions, get_current_ist_time())
            except Exception as exc:
                logger.exception("Error in intraday position protection loop: %s", exc)
            self._protection_stop_event.wait(timeout=self.loop_interval)
        self._protection_running = False

    def start(self) -> dict[str, Any]:
        """Start the intraday paper evaluation loop in a background thread."""
        with self._lock:
            if self._running:
                return {"status": "ALREADY_RUNNING", "message": "Intraday engine is already running."}

            # Hand over from exit-only recovery monitor cleanly
            self._stop_protection_monitor()

            self._stop_event.clear()
            self._running = True
            self._started_at = utcnow()

            self._thread = threading.Thread(
                target=self._run_loop,
                name="IntradayEngineLoop",
                daemon=True,
            )
            self._thread.start()

            with SessionLocal() as db:
                log_intraday_event(
                    db,
                    "INFO",
                    "ENGINE",
                    "Intraday Paper Trading Engine started successfully in background thread.",
                )

            logger.info("Intraday Paper Trading Engine started.")
            return {"status": "STARTED", "started_at": self._started_at.isoformat()}

    def stop(self) -> dict[str, Any]:
        """Stop the intraday paper evaluation loop (retains protection guard if positions are open)."""
        with self._lock:
            if not self._running:
                return {"status": "ALREADY_STOPPED", "message": "Intraday engine is already stopped."}

            self._stop_event.set()
            self._running = False

            if self._thread and self._thread.is_alive():
                self._thread.join(timeout=5.0)

            self._thread = None
            stop_time = utcnow()

            with SessionLocal() as db:
                log_intraday_event(
                    db,
                    "INFO",
                    "ENGINE",
                    "Intraday Paper Trading Engine stopped by user request.",
                )

        # If any positions are still open, keep SL/square-off monitor alive without enabling entries
        self.recover_existing_positions()

        logger.info("Intraday Paper Trading Engine stopped.")
        return {"status": "STOPPED", "stopped_at": stop_time.isoformat()}

    def _run_loop(self) -> None:
        """Continuous evaluation cycle."""
        logger.info("Intraday evaluation loop started.")

        while not self._stop_event.is_set():
            try:
                self._evaluate_cycle()
            except Exception as e:
                logger.exception("Error in intraday evaluation cycle: %s", e)
                try:
                    with SessionLocal() as db:
                        log_intraday_event(
                            db,
                            "ERROR",
                            "ENGINE",
                            f"Exception in evaluation cycle: {str(e)[:300]}",
                        )
                except Exception:
                    pass

            self._stop_event.wait(timeout=self.loop_interval)

        logger.info("Intraday evaluation loop exited.")

    def _latest_candle_dict_for_exit(self, symbol: str) -> dict[str, Any] | None:
        """Load latest completed 5m candle + indicators so BEARISH_REVERSAL exit works accurately."""
        try:
            df = load_intraday_candles(symbol, interval="5min", days=5)
            if df.empty or len(df) < 50:
                return None
            df = calculate_intraday_indicators(df)
            last = df.iloc[-1]
            return {
                "close": float(last["close"]),
                "ema_20": float(last["ema_20"]) if last["ema_20"] == last["ema_20"] else 0.0,
                "ema_50": float(last["ema_50"]) if last["ema_50"] == last["ema_50"] else 0.0,
                "vwap": float(last["vwap"]) if last["vwap"] == last["vwap"] else 0.0,
                "macd": float(last["macd"]) if last["macd"] == last["macd"] else None,
                "macd_signal": float(last["macd_signal"]) if last["macd_signal"] == last["macd_signal"] else None,
            }
        except Exception:
            return None

    def _monitor_open_positions(
        self,
        db: Session,
        open_positions: list[IntradayPosition],
        now_ist: datetime,
    ) -> bool:
        """Monitor open positions for MTM, mandatory 15:15 square-off, SL, Target, and Reversal.

        Returns True if square-off time is active (caller must not enter new positions).
        """
        square_off_due = is_square_off_due(now_ist)
        today_ist_str = now_ist.strftime("%Y-%m-%d")

        if not open_positions:
            return square_off_due

        live_prices: dict[str, float] = {}
        tick_diagnostics: dict[str, tuple[float | None, float | None, str]] = {}

        for pos in open_positions:
            ltp, tick_age, tick_status = get_latest_live_tick(db, pos.symbol)
            tick_diagnostics[pos.symbol] = (ltp, tick_age, tick_status)
            if tick_status == "LIVE_CONNECTED" and ltp and ltp > 0:
                live_prices[pos.symbol] = ltp

        # Refresh MTM ONLY with genuine live prices
        if live_prices:
            refresh_open_positions_mtm(db, live_prices)

        # Mandatory 15:15 IST Auto Square-Off (NEVER uses stale/cached prices)
        if square_off_due:
            closed_count = 0
            for pos in open_positions:
                ltp, tick_age, tick_status = tick_diagnostics[pos.symbol]
                if tick_status == "LIVE_CONNECTED" and ltp and ltp > 0:
                    trade = close_intraday_position(
                        db=db,
                        symbol=pos.symbol,
                        exit_price=ltp,
                        exit_reason="AUTO_SQUARE_OFF",
                    )
                    if trade:
                        closed_count += 1
                        self._unresolved_square_off.pop(pos.symbol, None)
                else:
                    age_txt = f"{tick_age:.1f}s" if tick_age is not None else "N/A"
                    self._unresolved_square_off[pos.symbol] = {
                        "symbol": pos.symbol,
                        "tick_status": tick_status,
                        "tick_age": tick_age,
                        "last_checked_ist": now_ist.strftime("%H:%M:%S IST"),
                    }
                    self._rate_limited_event(
                        db,
                        key=f"sqoff_stale_{pos.symbol}",
                        level="CRITICAL",
                        source="SQUARE_OFF",
                        message=(
                            f"CRITICAL: 15:15 AUTO_SQUARE_OFF blocked for {pos.symbol} — "
                            f"live tick {tick_status} (age={age_txt}). Retrying safely without stale fallback."
                        ),
                        min_interval_seconds=20.0,
                    )

            if closed_count > 0:
                self._last_square_off_date = today_ist_str
                log_intraday_event(
                    db,
                    "WARNING",
                    "SQUARE_OFF",
                    f"15:15 IST Auto Square-Off closed {closed_count} position(s) using fresh live prices.",
                )
            return True

        # Check SL / Target / BEARISH_REVERSAL during active session (requires fresh live tick)
        for pos in open_positions:
            ltp, tick_age, tick_status = tick_diagnostics[pos.symbol]
            if tick_status != "LIVE_CONNECTED" or not ltp or ltp <= 0:
                self._rate_limited_event(
                    db,
                    key=f"exit_stale_{pos.symbol}",
                    level="WARNING",
                    source="MONITOR",
                    message=f"Open position {pos.symbol} live tick {tick_status}; waiting for fresh price to evaluate exit.",
                    min_interval_seconds=60.0,
                )
                continue

            latest_candle = self._latest_candle_dict_for_exit(pos.symbol)
            should_exit, reason = evaluate_position_exit(
                position=pos,
                current_ltp=ltp,
                is_square_off_time=False,
                latest_candle=latest_candle,
            )
            if should_exit:
                close_intraday_position(
                    db=db,
                    symbol=pos.symbol,
                    exit_price=ltp,
                    exit_reason=reason,
                )

        return False

    def _evaluate_cycle(self) -> None:
        """Single evaluation cycle: MTM refresh -> Square-Off -> SL/TP/Reversal -> New Entries."""
        now_ist = get_current_ist_time()

        with SessionLocal() as db:
            open_positions = (
                db.query(IntradayPosition)
                .filter(IntradayPosition.status == "OPEN", IntradayPosition.quantity > 0)
                .all()
            )

            # 1. Monitor open positions (always prioritized)
            square_off_active = self._monitor_open_positions(db, open_positions, now_ist)
            if square_off_active:
                self._update_scanner_telemetry(db)
                return

            # 2. Entry time window check (09:30 - 14:45 IST)
            in_window, window_reason = is_entry_window_active(now_ist)
            if not in_window:
                self._update_scanner_telemetry(db)
                return

            # 3. Account & daily limit gates BEFORE scanning (prevents REJECTED candle spam)
            account = get_or_create_intraday_account(db)
            daily_stats = get_daily_trade_stats(db)

            if account.circuit_breaker_tripped:
                self._last_rejection_reasons["_GLOBAL"] = f"Daily circuit breaker tripped (Rs {MAX_DAILY_NET_LOSS:,.0f} net loss limit)."
                self._update_scanner_telemetry(db)
                return

            if daily_stats["entries_count_today"] >= MAX_ENTRIES_PER_DAY:
                self._last_rejection_reasons["_GLOBAL"] = f"Daily limit reached ({MAX_ENTRIES_PER_DAY} accepted entries today)."
                self._update_scanner_telemetry(db)
                return

            if daily_stats["consecutive_stop_losses"] >= MAX_CONSECUTIVE_STOP_LOSSES:
                self._last_rejection_reasons["_GLOBAL"] = f"Entry halt after {MAX_CONSECUTIVE_STOP_LOSSES} consecutive STOP_LOSS exits."
                self._update_scanner_telemetry(db)
                return

            current_open_count = (
                db.query(IntradayPosition)
                .filter(IntradayPosition.status == "OPEN", IntradayPosition.quantity > 0)
                .count()
            )
            if current_open_count >= MAX_SIMULTANEOUS_POSITIONS:
                self._last_rejection_reasons["_GLOBAL"] = f"Max simultaneous positions reached ({MAX_SIMULTANEOUS_POSITIONS})."
                return

            self._last_rejection_reasons.pop("_GLOBAL", None)

            # 4. Scan eligible EQ candidates
            eligible_candidates = get_intraday_eligible_candidates()
            for symbol, info in eligible_candidates.items():
                pos = (
                    db.query(IntradayPosition)
                    .filter(IntradayPosition.symbol == symbol, IntradayPosition.status == "OPEN")
                    .first()
                )
                if pos and pos.quantity > 0:
                    continue

                # Check per-symbol persistent blocks (SL lockout / 30m cooldown) before scoring
                sym_ok, sym_block_reason = check_symbol_entry_eligibility(db, symbol)

                df_5m = load_intraday_candles(symbol, interval="5min", days=7)
                df_1m = load_intraday_candles(symbol, interval="1min", days=2)
                eval_res = evaluate_intraday_signal(
                    db=db,
                    symbol=symbol,
                    df_candles=df_5m,
                    df_1min=df_1m,
                    tick_size=float(info.get("tick_size", 0.05)),
                )

                if not sym_ok and sym_block_reason:
                    self._last_rejection_reasons[symbol] = sym_block_reason
                    if eval_res.get("signal") == "BUY":
                        eval_res["signal"] = "HOLD"
                        eval_res["reason"] = f"Blocked: {sym_block_reason}"
                    self._latest_evaluations[symbol] = eval_res
                    continue

                self._latest_evaluations[symbol] = eval_res

                if eval_res.get("signal") != "BUY":
                    self._last_rejection_reasons[symbol] = str(eval_res.get("reason", "Signal HOLD"))
                    continue

                candle_start = eval_res.get("candle_start")
                if not candle_start:
                    continue

                # Claim completed candle atomically (duplicate protection)
                processed = IntradayProcessedCandle(
                    symbol=symbol,
                    interval="5min",
                    candle_start=candle_start,
                    signal="EVALUATING",
                    processed_at=utcnow(),
                )
                try:
                    db.add(processed)
                    db.commit()
                except IntegrityError:
                    db.rollback()
                    continue

                entry_price = float(eval_res["ltp"])
                stop_loss = float(eval_res["stop_loss"])
                target = float(eval_res["target"])

                valid, qty, risk_msg = validate_trade_risk(
                    db=db,
                    symbol=symbol,
                    entry_price=entry_price,
                    stop_loss_price=stop_loss,
                    target_price=target,
                    now_ist=now_ist,
                )

                if valid and qty > 0:
                    open_intraday_position(
                        db=db,
                        symbol=symbol,
                        quantity=qty,
                        price=entry_price,
                        stop_loss=stop_loss,
                        target=target,
                        signal_candle=candle_start,
                    )
                    processed.signal = "BUY"
                    db.commit()
                    self._last_rejection_reasons.pop(symbol, None)
                else:
                    processed.signal = "REJECTED"
                    db.commit()
                    self._last_rejection_reasons[symbol] = risk_msg
                    eval_res["signal"] = "HOLD"
                    eval_res["reason"] = f"Rejected by risk controls: {risk_msg}"
                    self._latest_evaluations[symbol] = eval_res
                    self._rate_limited_event(
                        db,
                        key=f"risk_reject_{symbol}",
                        level="INFO",
                        source="RISK",
                        message=f"Rejected {symbol} BUY: {risk_msg}",
                        min_interval_seconds=60.0,
                    )

    def _update_scanner_telemetry(self, db: Session) -> None:
        """Refresh indicator and diagnostic scanner cache for UI outside entry window."""
        eligible_candidates = get_intraday_eligible_candidates()
        for symbol, info in eligible_candidates.items():
            df_5m = load_intraday_candles(symbol, interval="5min", days=7)
            df_1m = load_intraday_candles(symbol, interval="1min", days=2)
            eval_res = evaluate_intraday_signal(
                db=db,
                symbol=symbol,
                df_candles=df_5m,
                df_1min=df_1m,
                tick_size=float(info.get("tick_size", 0.05)),
            )
            sym_ok, sym_block_reason = check_symbol_entry_eligibility(db, symbol)
            if not sym_ok and sym_block_reason:
                eval_res["reason"] = f"{sym_block_reason} | {eval_res.get('reason', '')}"
                self._last_rejection_reasons[symbol] = sym_block_reason
            else:
                self._last_rejection_reasons[symbol] = str(eval_res.get("reason", ""))
            self._latest_evaluations[symbol] = eval_res

    def manual_square_off(self, symbol: str | None = None) -> dict[str, Any]:
        """Manually square off one or all open intraday positions using fresh live ticks."""
        with SessionLocal() as db:
            query = db.query(IntradayPosition).filter(
                IntradayPosition.status == "OPEN", IntradayPosition.quantity > 0
            )
            if symbol:
                query = query.filter(IntradayPosition.symbol == symbol)

            positions = query.all()
            if not positions:
                return {"status": "NO_OPEN_POSITIONS", "message": f"No open positions found{' for ' + symbol if symbol else ''}."}

            closed = []
            blocked = []
            for pos in positions:
                ltp, tick_age, tick_status = get_latest_live_tick(db, pos.symbol)
                if tick_status != "LIVE_CONNECTED" or not ltp or ltp <= 0:
                    blocked.append({
                        "symbol": pos.symbol,
                        "tick_status": tick_status,
                        "tick_age": tick_age,
                        "reason": f"Live price {tick_status} (age={tick_age}); refusing stale exit.",
                    })
                    log_intraday_event(
                        db,
                        "CRITICAL",
                        "MANUAL_OVERRIDE",
                        f"Manual square-off blocked for {pos.symbol}: live tick {tick_status} (age={tick_age}).",
                    )
                    continue

                trade = close_intraday_position(
                    db=db,
                    symbol=pos.symbol,
                    exit_price=ltp,
                    exit_reason="MANUAL",
                )
                if trade:
                    self._unresolved_square_off.pop(pos.symbol, None)
                    closed.append({
                        "symbol": pos.symbol,
                        "quantity": trade.quantity,
                        "exit_price": trade.exit_price,
                        "net_pnl": trade.net_pnl,
                    })

            if closed:
                log_intraday_event(
                    db,
                    "WARNING",
                    "MANUAL_OVERRIDE",
                    f"Manual square-off executed for {len(closed)} position(s).",
                )
            return {
                "status": "SUCCESS" if not blocked else ("PARTIAL" if closed else "BLOCKED_STALE_PRICE"),
                "closed_positions": closed,
                "blocked_positions": blocked,
            }

    def get_status(self) -> dict[str, Any]:
        """Return comprehensive status of intraday engine, IST today metrics, risk controls, and rejections."""
        now_ist = get_current_ist_time()
        in_window, window_reason = is_entry_window_active(now_ist)
        square_off_due = is_square_off_due(now_ist)

        with SessionLocal() as db:
            account = get_or_create_intraday_account(db)
            daily_stats = get_daily_trade_stats(db)
            open_positions = (
                db.query(IntradayPosition)
                .filter(IntradayPosition.status == "OPEN", IntradayPosition.quantity > 0)
                .all()
            )

            total_unrealized_pnl = sum(p.unrealized_pnl for p in open_positions)
            total_estimated_charges = sum(p.estimated_charges for p in open_positions)
            total_net_unrealized = sum(p.net_unrealized_pnl for p in open_positions)

            # Strict IST today P&L (fixes old bug that mixed previous days)
            today_net_pnl = round(daily_stats["daily_net_pnl"] + total_net_unrealized, 2)

            uptime = 0.0
            if self._started_at and self._running:
                uptime = (utcnow() - self._started_at).total_seconds()

            time_status = "ACTIVE_ENTRY"
            if now_ist.weekday() >= 5:
                time_status = "WEEKEND_CLOSED"
            elif square_off_due:
                time_status = "POST_SQUARE_OFF"
            elif not in_window:
                time_status = "ENTRY_CLOSED"

            return {
                "running": self._running,
                "position_protection_active": self._protection_running,
                "mode": "PAPER",
                "started_at": self._started_at.isoformat() if self._started_at else None,
                "uptime_seconds": uptime,
                "time_status": time_status,
                "current_time_ist": now_ist.strftime("%Y-%m-%d %H:%M:%S IST"),
                "entry_window_active": in_window,
                "entry_window_reason": window_reason,
                "square_off_scheduled": "15:15:00 IST",
                "square_off_due": square_off_due,
                "account": {
                    "account_id": account.account_id,
                    "initial_capital": account.initial_capital,
                    "current_cash": account.current_cash,
                    "allocated_margin": account.allocated_margin,
                    "total_equity": round(account.current_cash + account.allocated_margin + total_net_unrealized, 2),
                    "gross_realized_pnl": daily_stats["daily_gross_pnl"],
                    "total_charges": daily_stats["daily_charges"],
                    "net_realized_pnl": daily_stats["daily_net_pnl"],
                    "cumulative_gross_realized_pnl": account.realized_pnl,
                    "cumulative_total_charges": account.total_charges,
                    "cumulative_net_realized_pnl": account.net_realized_pnl,
                    "gross_unrealized_pnl": round(total_unrealized_pnl, 2),
                    "estimated_open_charges": round(total_estimated_charges, 2),
                    "net_unrealized_pnl": round(total_net_unrealized, 2),
                    "today_net_pnl": today_net_pnl,
                    "trades_count_today": daily_stats["entries_count_today"],
                    "circuit_breaker_tripped": account.circuit_breaker_tripped,
                    "circuit_breaker_limit": MAX_DAILY_NET_LOSS,
                },
                "summary": {
                    "open_positions_count": len(open_positions),
                    "closed_trades_today": daily_stats["closed_trades_today"],
                    "winning_trades": daily_stats["winning_trades"],
                    "losing_trades": daily_stats["losing_trades"],
                    "win_rate_pct": daily_stats["win_rate_pct"],
                },
                "risk_controls": {
                    "min_buyer_strength_pct": MIN_BUYER_STRENGTH_PCT,
                    "max_seller_strength_pct": MAX_SELLER_STRENGTH_PCT,
                    "max_total_loss_per_trade": MAX_TOTAL_LOSS_PER_TRADE,
                    "max_daily_net_loss": MAX_DAILY_NET_LOSS,
                    "min_net_rr_ratio": MIN_NET_RR_RATIO,
                    "max_entries_per_day": MAX_ENTRIES_PER_DAY,
                    "max_consecutive_stop_losses": MAX_CONSECUTIVE_STOP_LOSSES,
                    "consecutive_stop_losses_today": daily_stats["consecutive_stop_losses"],
                    "sl_locked_symbols": sorted(daily_stats["sl_locked_symbols"]),
                    "cooldown_minutes": SYMBOL_COOLDOWN_MINUTES,
                    "entry_window_ist": "09:30 - 14:45 IST",
                    "square_off_ist": "15:15 IST",
                },
                "last_rejection_reasons": dict(self._last_rejection_reasons),
                "unresolved_square_off": list(self._unresolved_square_off.values()),
            }


# Singleton engine instance
intraday_engine = IntradayPaperEngine(loop_interval_seconds=3.0)

# Attach restart protection ONLY for existing OPEN positions if running outside pytest
if "PYTEST_CURRENT_TEST" not in os.environ:
    intraday_engine.recover_existing_positions()
