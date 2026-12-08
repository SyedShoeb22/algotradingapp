"""Intraday Paper Trading Module."""

from app.intraday.account import (
    calculate_intraday_costs,
    get_or_create_intraday_account,
)
from app.intraday.backtest import run_intraday_backtest
from app.intraday.eligibility import (
    evaluate_candidate_eligibility,
    get_candidate_eligibility_report,
    get_intraday_eligible_candidates,
)
from app.intraday.engine import IntradayPaperEngine, intraday_engine
from app.intraday.models import (
    IntradayAccount,
    IntradayDailyMetrics,
    IntradayEngineEvent,
    IntradayPosition,
    IntradayProcessedCandle,
    IntradayTrade,
)

__all__ = [
    "IntradayAccount",
    "IntradayPosition",
    "IntradayTrade",
    "IntradayDailyMetrics",
    "IntradayProcessedCandle",
    "IntradayEngineEvent",
    "IntradayPaperEngine",
    "intraday_engine",
    "calculate_intraday_costs",
    "get_or_create_intraday_account",
    "evaluate_candidate_eligibility",
    "get_candidate_eligibility_report",
    "get_intraday_eligible_candidates",
    "run_intraday_backtest",
]
