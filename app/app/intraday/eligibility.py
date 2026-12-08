"""Candidate Instrument Eligibility for Intraday Paper Trading.

Strict NSE cash equity rules:
- Only standard equity series ('EQ') are eligible.
- Trade-for-Trade / Delivery-only series ('BE', 'BZ', 'SM', 'ST') are strictly EXCLUDED
  (e.g., ARVEE-BE), because intraday squaring-off is not permitted on T2T segments.
- Only candidates with execution_enabled=True and approved=True are eligible.
- Reports clear status and justification for every candidate stock.
"""

from __future__ import annotations

from typing import Any
from app.core.candidates import get_candidate_universe

EXCLUDED_SERIES = {"BE", "BZ", "SM", "ST", "IT"}


def evaluate_candidate_eligibility(symbol: str, info: dict[str, Any]) -> dict[str, Any]:
    """Evaluate whether a candidate stock is eligible for intraday paper trading."""
    series = str(info.get("series", "EQ")).upper()
    execution_enabled = bool(info.get("execution_enabled", False))
    approved = bool(info.get("approved", True))

    # 1. Check Trade-for-Trade series (e.g. ARVEE-BE)
    if series in EXCLUDED_SERIES or symbol.upper().endswith("-BE"):
        return {
            "symbol": symbol,
            "name": info.get("name", symbol),
            "series": series,
            "token": str(info.get("token", "")),
            "tick_size": float(info.get("tick_size", 0.05)),
            "eligible": False,
            "reason": f"Trade-for-Trade ({series} series) delivery-only; intraday trading not permitted by NSE rules.",
        }

    # 2. Check execution enablement
    if not execution_enabled:
        return {
            "symbol": symbol,
            "name": info.get("name", symbol),
            "series": series,
            "token": str(info.get("token", "")),
            "tick_size": float(info.get("tick_size", 0.05)),
            "eligible": False,
            "reason": "Paper execution disabled in candidate configuration.",
        }

    # 3. Check approval
    if not approved:
        return {
            "symbol": symbol,
            "name": info.get("name", symbol),
            "series": series,
            "token": str(info.get("token", "")),
            "tick_size": float(info.get("tick_size", 0.05)),
            "eligible": False,
            "reason": "Candidate not approved for execution.",
        }

    # 4. Must be standard NSE cash EQ series
    if series != "EQ" or not symbol.upper().endswith("-EQ"):
        return {
            "symbol": symbol,
            "name": info.get("name", symbol),
            "series": series,
            "token": str(info.get("token", "")),
            "tick_size": float(info.get("tick_size", 0.05)),
            "eligible": False,
            "reason": f"Non-standard series '{series}'; only NSE cash EQ series permitted.",
        }

    return {
        "symbol": symbol,
        "name": info.get("name", symbol),
        "series": series,
        "token": str(info.get("token", "")),
        "tick_size": float(info.get("tick_size", 0.05)),
        "eligible": True,
        "reason": "Eligible for Intraday Paper Trading (NSE Cash EQ).",
    }


def get_candidate_eligibility_report() -> list[dict[str, Any]]:
    """Return eligibility analysis for all candidates in the candidate universe."""
    universe = get_candidate_universe()
    report = []
    for symbol, info in universe.items():
        report.append(evaluate_candidate_eligibility(symbol, info))
    return report


def get_intraday_eligible_candidates() -> dict[str, dict[str, Any]]:
    """Return dictionary of candidates that passed all intraday eligibility filters."""
    universe = get_candidate_universe()
    eligible = {}
    for symbol, info in universe.items():
        eval_result = evaluate_candidate_eligibility(symbol, info)
        if eval_result["eligible"]:
            merged = dict(info)
            merged.update(eval_result)
            eligible[symbol] = merged
    return eligible
