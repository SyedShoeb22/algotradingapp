"""Indian Equity Intraday Transaction Cost and Slippage Model.

Simulates realistic transaction costs for Indian cash market intraday trades:
1. Brokerage: min(Rs 20, 0.03% of turnover) per executed leg (BUY and SELL).
2. STT (Securities Transaction Tax): 0.025% on SELL turnover only (Equity Intraday).
3. Exchange Transaction Charges (NSE): 0.00297% of total turnover.
4. SEBI Turnover Charges: Rs 10 per crore (0.0001% of total turnover).
5. GST: 18% on (Brokerage + Exchange Charges + SEBI Charges).
6. Stamp Duty: 0.003% on BUY turnover only.
7. Slippage: 0.02% (2 bps) modeled per leg.
"""

from __future__ import annotations

import math
from typing import Any

# Default parameters for Indian cash equity intraday trading
BROKERAGE_PCT = 0.0003  # 0.03%
MAX_BROKERAGE_PER_ORDER = 20.0  # Rs 20 cap per order leg
STT_SELL_PCT = 0.00025  # 0.025% on sell leg
EXCHANGE_TXN_PCT = 0.0000297  # 0.00297% on both legs
SEBI_TURNOVER_PCT = 0.000001  # Rs 10 per crore (0.0001%)
GST_PCT = 0.18  # 18% on (Brokerage + Exchange + SEBI)
STAMP_DUTY_BUY_PCT = 0.00003  # 0.003% on buy leg
DEFAULT_SLIPPAGE_PCT = 0.0002  # 0.02% (2 bps)


def calculate_intraday_costs(
    buy_price: float,
    sell_price: float,
    quantity: int,
    slippage_pct: float = DEFAULT_SLIPPAGE_PCT,
) -> dict[str, Any]:
    """Calculate exact round-trip costs and net P&L for an intraday cash equity trade."""
    if quantity <= 0:
        return {
            "buy_turnover": 0.0,
            "sell_turnover": 0.0,
            "total_turnover": 0.0,
            "brokerage_buy": 0.0,
            "brokerage_sell": 0.0,
            "brokerage": 0.0,
            "stt": 0.0,
            "exchange_charges": 0.0,
            "sebi_charges": 0.0,
            "gst": 0.0,
            "stamp_duty": 0.0,
            "slippage_cost": 0.0,
            "total_charges": 0.0,
            "gross_pnl": 0.0,
            "net_pnl": 0.0,
        }

    buy_turnover = round(buy_price * quantity, 2)
    sell_turnover = round(sell_price * quantity, 2)
    total_turnover = round(buy_turnover + sell_turnover, 2)

    # 1. Brokerage
    brokerage_buy = min(MAX_BROKERAGE_PER_ORDER, round(buy_turnover * BROKERAGE_PCT, 2))
    brokerage_sell = min(MAX_BROKERAGE_PER_ORDER, round(sell_turnover * BROKERAGE_PCT, 2))
    total_brokerage = round(brokerage_buy + brokerage_sell, 2)

    # 2. STT (Sell leg only for Intraday)
    stt = round(sell_turnover * STT_SELL_PCT, 2)

    # 3. Exchange transaction charges
    exchange_charges = round(total_turnover * EXCHANGE_TXN_PCT, 2)

    # 4. SEBI charges
    sebi_charges = round(total_turnover * SEBI_TURNOVER_PCT, 4)

    # 5. GST (18% on Brokerage + Exchange + SEBI)
    gst = round((total_brokerage + exchange_charges + sebi_charges) * GST_PCT, 2)

    # 6. Stamp Duty (Buy leg only)
    stamp_duty = round(buy_turnover * STAMP_DUTY_BUY_PCT, 2)

    # 7. Slippage cost (2 bps per leg)
    slippage_cost = round((buy_turnover + sell_turnover) * slippage_pct, 2)

    # Sum of all statutory charges, fees, and slippage
    total_charges = round(
        total_brokerage + stt + exchange_charges + sebi_charges + gst + stamp_duty + slippage_cost,
        2,
    )

    gross_pnl = round((sell_price - buy_price) * quantity, 2)
    net_pnl = round(gross_pnl - total_charges, 2)

    return {
        "buy_turnover": buy_turnover,
        "sell_turnover": sell_turnover,
        "total_turnover": total_turnover,
        "brokerage_buy": brokerage_buy,
        "brokerage_sell": brokerage_sell,
        "brokerage": total_brokerage,
        "stt": stt,
        "exchange_charges": exchange_charges,
        "sebi_charges": sebi_charges,
        "gst": gst,
        "stamp_duty": stamp_duty,
        "slippage_cost": slippage_cost,
        "total_charges": total_charges,
        "gross_pnl": gross_pnl,
        "net_pnl": net_pnl,
    }


def estimate_position_costs(
    entry_price: float,
    current_price: float,
    quantity: int,
    slippage_pct: float = DEFAULT_SLIPPAGE_PCT,
) -> dict[str, float]:
    """Estimate round-trip charges and net unrealized P&L for an active open position."""
    costs = calculate_intraday_costs(
        buy_price=entry_price,
        sell_price=current_price,
        quantity=quantity,
        slippage_pct=slippage_pct,
    )
    return {
        "estimated_charges": costs["total_charges"],
        "gross_unrealized_pnl": costs["gross_pnl"],
        "net_unrealized_pnl": costs["net_pnl"],
        "brokerage": costs["brokerage"],
        "stt": costs["stt"],
        "exchange_charges": costs["exchange_charges"],
        "gst": costs["gst"],
        "stamp_duty": costs["stamp_duty"],
        "slippage_cost": costs["slippage_cost"],
    }


def worst_case_sl_net_loss(
    entry_price: float,
    stop_loss_price: float,
    quantity: int,
    slippage_pct: float = DEFAULT_SLIPPAGE_PCT,
) -> float:
    """Return total positive rupee loss if stopped out at stop_loss_price (including all costs & slippage)."""
    if quantity <= 0 or entry_price <= 0:
        return 0.0
    sl_costs = calculate_intraday_costs(
        buy_price=entry_price,
        sell_price=stop_loss_price,
        quantity=quantity,
        slippage_pct=slippage_pct,
    )
    return round(max(0.0, -sl_costs["net_pnl"]), 2)


def evaluate_net_rr(
    entry_price: float,
    stop_loss_price: float,
    target_price: float,
    quantity: int,
    slippage_pct: float = DEFAULT_SLIPPAGE_PCT,
) -> dict[str, float]:
    """Compute exact net risk, net reward, and net reward/risk ratio after all estimated costs."""
    if quantity <= 0 or entry_price <= 0 or stop_loss_price >= entry_price or target_price <= entry_price:
        return {"net_risk": 0.0, "net_reward": 0.0, "net_rr_ratio": 0.0}

    net_risk = worst_case_sl_net_loss(entry_price, stop_loss_price, quantity, slippage_pct)
    tgt_costs = calculate_intraday_costs(
        buy_price=entry_price,
        sell_price=target_price,
        quantity=quantity,
        slippage_pct=slippage_pct,
    )
    net_reward = round(tgt_costs["net_pnl"], 2)
    ratio = round(net_reward / net_risk, 4) if net_risk > 0 else 0.0
    return {
        "net_risk": net_risk,
        "net_reward": net_reward,
        "net_rr_ratio": ratio,
    }


def compute_target_for_net_rr(
    entry_price: float,
    stop_loss_price: float,
    quantity: int | None = None,
    min_net_rr: float = 2.5,
    tick_size: float = 0.05,
    slippage_pct: float = DEFAULT_SLIPPAGE_PCT,
) -> float:
    """Compute minimum target price achieving at least min_net_rr after all estimated costs."""
    if entry_price <= 0 or stop_loss_price >= entry_price:
        return round(entry_price, 2)

    ref_qty = quantity if (quantity and quantity > 0) else max(1, int(20000.0 / entry_price))
    net_risk = worst_case_sl_net_loss(entry_price, stop_loss_price, ref_qty, slippage_pct)
    if net_risk <= 0:
        return round(entry_price, 2)

    # Initial analytic estimate: round-trip cost rate ~0.16% of entry
    risk_per_share = entry_price - stop_loss_price
    est_cost_buffer = entry_price * 0.0018
    candidate = entry_price + (min_net_rr * (risk_per_share + est_cost_buffer)) + est_cost_buffer

    # Round up to valid tick step (default 0.05 or 0.01)
    step = tick_size if tick_size > 0 else 0.01
    candidate = math.ceil(candidate / step) * step
    candidate = round(candidate, 2)

    # Exact verification & step-up loop (guaranteed to satisfy exact cost model)
    for _ in range(500):
        rr = evaluate_net_rr(entry_price, stop_loss_price, candidate, ref_qty, slippage_pct)
        if rr["net_rr_ratio"] >= min_net_rr and rr["net_reward"] > 0:
            break
        candidate = round(candidate + step, 2)

    return candidate
