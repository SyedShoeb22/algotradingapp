"""Configuration constants for the isolated LIVE signal observer."""

from __future__ import annotations

import os
from datetime import time
from pathlib import Path
from zoneinfo import ZoneInfo

PROJECT_APP_DIR = Path(__file__).resolve().parents[3]
PROD_DB_PATH = Path(
    os.getenv("OBSERVER_PROD_DB_PATH", str(PROJECT_APP_DIR / "data" / "algo_trading.db"))
)
OBSERVER_DATA_DIR = Path(
    os.getenv(
        "OBSERVER_DATA_DIR",
        str(PROJECT_APP_DIR / "research_data" / "signal_observer"),
    )
)
OBSERVER_DB_PATH = Path(
    os.getenv("OBSERVER_DB_PATH", str(OBSERVER_DATA_DIR / "signal_observer.db"))
)
OBSERVER_PID_PATH = OBSERVER_DATA_DIR / "observer.pid"
OBSERVER_LOG_PATH = OBSERVER_DATA_DIR / "observer.log"
WS_LOCK_PATH = Path(
    os.getenv("ANGEL_ONE_WS_LOCK_PATH", "/home/ubuntu/.algotrading_locks/angel_one_ws.lock")
)
DYNAMIC_CANDIDATES_JSON = PROJECT_APP_DIR / "data" / "dynamic_candidates.json"

IST = ZoneInfo("Asia/Kolkata")
STRATEGY_VERSION = "B0_Phase2_Baseline_Observer_v1"

# Loop & freshness thresholds (preserve baseline intraday strategy values)
POLL_INTERVAL_SECONDS = 10.0
MAX_TICK_AGE_SECONDS = 5.0
MAX_FEED_HEARTBEAT_AGE_SECONDS = 60.0
MAX_LIVE_CANDLE_AGE_MINUTES = 10.0
MIN_CANDLES_WARMUP = 50
CANDLE_LOOKBACK_DAYS = 7
RECENT_TICK_LOOKBACK_MINUTES = 5

# Intraday session timing in Asia/Kolkata
ENTRY_WINDOW_START = time(9, 30)
ENTRY_WINDOW_CUTOFF = time(14, 45)
SESSION_END_IST = time(15, 15)
MARKET_CLOSE_IST = time(15, 30)

# Baseline strategy & cost-aware risk parameters (unchanged from production)
MIN_BUYER_STRENGTH_PCT = 80.0
MAX_SELLER_STRENGTH_PCT = 20.0
MIN_NET_RR_RATIO = 2.5
MAX_SLIPPAGE_SIGNAL_DEVIATION = 0.005
MAX_SINGLE_STOCK_ALLOCATION_PCT = 0.25
MAX_TOTAL_LOSS_PER_TRADE = 250.0
REFERENCE_NOTIONAL_CAPITAL = 100000.0
DEFAULT_SLIPPAGE_PCT = 0.0002

# Admin token env var required for authenticated observer control endpoints
OBSERVER_ADMIN_TOKEN_ENV = "SIGNAL_OBSERVER_ADMIN_TOKEN"