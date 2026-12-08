"""Intraday Risk Management and Cost-Aware Position Sizing.

Enforces FINAL approved risk controls:
1. Maximum total estimated loss per trade (including charges & slippage): Rs 250.
2. Minimum net risk/reward after all estimated costs: 1:2.5.
3. Maximum daily net loss limit (Circuit Breaker): Rs 1,000.
4. Maximum 3 simultaneous open positions.
5. Maximum 3 accepted entries per day.
6. Stop new entries after 2 consecutive stop-losses.
7. Block the same symbol for the rest of the trading day after STOP_LOSS.
8. Minimum 30-minute cooldown after any exit.
9. Maximum 1 position per symbol (no averaging down).
10. Maximum 50% aggregate exposure across open positions.
11. Time Window Enforcement (Asia/Kolkata):
    - No entries before 09:30 IST.
    - Entry Cutoff: 14:45 IST (strictly NO new entries).
    - Mandatory Square-Off: 15:15 IST.
"""

from __future__ import annotations

from datetime import datetime, time
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.intraday.account import (
    INITIAL_INTRADAY_CAPITAL,
    MAX_AGGREGATE_EXPOSURE_PCT,
    MAX_CONSECUTIVE_STOP_LOSSES,
    MAX_DAILY_NET_LOSS,
    MAX_ENTRIES_PER_DAY,
    MAX_SIMULTANEOUS_POSITIONS,
    SYMBOL_COOLDOWN_MINUTES,
    can_enter_intraday_trade,
    get_or_create_intraday_account,
)
from app.intraday.costs import evaluate_net_rr, worst_case_sl_net_loss

IST = ZoneInfo("Asia/Kolkata")

# Time boundaries in IST
TRADING_ENTRY_START = time(9, 30)  # 09:30 IST (no entries before 09:30)
TRADING_ENTRY_CUTOFF = time(14, 45)  # 14:45 IST
MANDATORY_SQUARE_OFF = time(15, 15)  # 15:15 IST
MARKET_CLOSE = time(15, 30)  # 15:30 IST

MAX_TOTAL_LOSS_PER_TRADE = 250.0  # Rs 250 incl. all charges and slippage
MIN_NET_RR_RATIO = 2.5  # 1:2.5 minimum net reward-to-risk ratio
MAX_SINGLE_STOCK_ALLOCATION_PCT = 0.25  # 25% max allocation per stock (Rs 25,000)


def get_current_ist_time() -> datetime:
    """Return current localized datetime in Asia/Kolkata."""
    return datetime.now(IST)


def is_entry_window_active(now_ist: datetime | None = None) -> tuple[bool, str]:
    """Check whether current time is within the allowed intraday entry window (09:30 - 14:45 IST)."""
    if now_ist is None:
        now_ist = get_current_ist_time()

    current_t = now_ist.time()

    # Weekend check
    if now_ist.weekday() >= 5:  # Saturday=5, Sunday=6
        return False, "Market is closed on weekends."

    if current_t < TRADING_ENTRY_START:
        return False, f"Before intraday entry window (opens at 09:30 IST, current: {current_t.strftime('%H:%M:%S')} IST)."

    if current_t >= TRADING_ENTRY_CUTOFF:
        return False, f"After intraday entry cutoff (14:45 IST, current: {current_t.strftime('%H:%M:%S')} IST). New entries disabled."

    return True, "Within active intraday entry window (09:30 - 14:45 IST)."


def is_square_off_due(now_ist: datetime | None = None) -> bool:
    """Check if current time has reached or passed 15:15 IST square-off time."""
    if now_ist is None:
        now_ist = get_current_ist_time()

    if now_ist.weekday() >= 5:
        return False

    current_t = now_ist.time()
    return current_t >= MANDATORY_SQUARE_OFF


def calculate_position_size(
    entry_price: float,
    stop_loss_price: float,
    capital: float,
    available_cash: float,
    max_total_loss: float = MAX_TOTAL_LOSS_PER_TRADE,
) -> int:
    """Calculate share quantity such that worst-case SL loss + charges + slippage <= max_total_loss."""
    if entry_price <= 0 or stop_loss_price >= entry_price or capital <= 0 or available_cash <= 0:
        return 0

    risk_per_share = entry_price - stop_loss_price
    if risk_per_share <= 0:
        return 0

    # Upper bound assuming zero costs, then refine using exact round-trip cost model
    shares_by_risk = int(max_total_loss / risk_per_share)
    max_stock_value = capital * MAX_SINGLE_STOCK_ALLOCATION_PCT
    shares_by_allocation = int(max_stock_value / entry_price)
    shares_by_cash = int(available_cash / entry_price)

    quantity = max(0, min(shares_by_risk, shares_by_allocation, shares_by_cash))

    while quantity > 0:
        total_sl_loss = worst_case_sl_net_loss(entry_price, stop_loss_price, quantity)
        if total_sl_loss <= max_total_loss:
            break
        quantity -= 1

    return max(0, quantity)


def validate_trade_risk(
    db: Session,
    symbol: str,
    entry_price: float,
    stop_loss_price: float,
    target_price: float | None = None,
    now_ist: datetime | None = None,
    now_utc: datetime | None = None,
) -> tuple[bool, int, str]:
    """Validate all time, cost-aware sizing, net R:R, and portfolio risk constraints."""
    # 1. Time window validation
    in_window, time_msg = is_entry_window_active(now_ist=now_ist)
    if not in_window:
        return False, 0, time_msg

    # 2. Account state and circuit breaker check
    account = get_or_create_intraday_account(db)
    if account.circuit_breaker_tripped:
        return False, 0, f"Daily circuit breaker is tripped (Rs {MAX_DAILY_NET_LOSS:,.0f} daily net loss limit reached)."

    # 3. Cost-aware position size (worst-case SL loss + charges + slippage <= Rs 250)
    total_capital = account.initial_capital + account.net_realized_pnl
    quantity = calculate_position_size(
        entry_price=entry_price,
        stop_loss_price=stop_loss_price,
        capital=total_capital,
        available_cash=account.current_cash,
        max_total_loss=MAX_TOTAL_LOSS_PER_TRADE,
    )

    if quantity < 1:
        one_share_loss = worst_case_sl_net_loss(entry_price, stop_loss_price, 1)
        return (
            False,
            0,
            f"Position size 0 shares (1-share SL loss Rs {one_share_loss:.2f} exceeds Rs {MAX_TOTAL_LOSS_PER_TRADE:.0f} cap or insufficient cash Rs {account.current_cash:.2f}).",
        )

    # 4. Minimum 1:2.5 net reward/risk validation after all estimated costs
    if target_price is not None:
        rr = evaluate_net_rr(entry_price, stop_loss_price, target_price, quantity)
        if rr["net_rr_ratio"] < MIN_NET_RR_RATIO or rr["net_reward"] <= 0:
            return (
                False,
                0,
                f"Net R:R {rr['net_rr_ratio']:.2f} (net reward Rs {rr['net_reward']:.2f} vs risk Rs {rr['net_risk']:.2f}) below required 1:{MIN_NET_RR_RATIO}.",
            )

    required_margin = round(entry_price * quantity, 2)

    # 5. Account-level limits (daily cap 3, 2 consecutive SLs, SL lockout, 30m cooldown, max 3 pos, 50% exposure)
    can_enter, reject_reason = can_enter_intraday_trade(
        db=db,
        symbol=symbol,
        required_margin=required_margin,
        now_utc=now_utc,
    )

    if not can_enter:
        return False, 0, reject_reason or "Risk limit breach."

    return True, quantity, "Risk validation passed."
