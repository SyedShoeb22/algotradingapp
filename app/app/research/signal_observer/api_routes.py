"""FastAPI router for the isolated LIVE signal observer (research-only).

Safety guarantees:
- Read-only GET endpoints query signal_observer.db (?mode=ro) and algo_trading.db (?mode=ro).
- Never imports, queries, starts, or stops IntradayPaperEngine.
- Control routes (start/stop) require fail-closed Bearer token authentication
  (SIGNAL_OBSERVER_ADMIN_TOKEN) and control only the standalone observer PID.
"""

from __future__ import annotations

import hmac
import os
import signal
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query

from app.research.signal_observer.config import (
    IST,
    OBSERVER_ADMIN_TOKEN_ENV,
    OBSERVER_DB_PATH,
    OBSERVER_LOG_PATH,
    OBSERVER_PID_PATH,
    PROD_DB_PATH,
    PROJECT_APP_DIR,
    STRATEGY_VERSION,
)
from app.research.signal_observer.market_data import ReadOnlySqliteFeedProvider
from app.research.signal_observer.storage import ObserverStorage

router = APIRouter(prefix="/api/research/observer", tags=["research-observer"])


def _read_observer_pid(pid_path: Path = OBSERVER_PID_PATH) -> tuple[bool, int | None]:
    if not pid_path.exists():
        return False, None
    try:
        pid = int(pid_path.read_text(encoding="utf-8").strip())
        os.kill(pid, 0)
        return True, pid
    except Exception:
        return False, None


def _require_observer_admin_auth(authorization: Optional[str] = Header(default=None)) -> None:
    """Fail-closed Bearer token authentication for observer control routes."""
    expected = os.getenv(OBSERVER_ADMIN_TOKEN_ENV, "").strip()
    if not expected:
        raise HTTPException(
            status_code=503,
            detail="Observer control endpoints are disabled (admin token not configured).",
        )
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(
            status_code=401,
            detail="Missing or invalid Authorization Bearer token.",
        )
    provided = authorization.split(" ", 1)[1].strip()
    if not provided or not hmac.compare_digest(provided, expected):
        raise HTTPException(
            status_code=403,
            detail="Forbidden: invalid observer control token.",
        )


def build_observer_status(
    storage: ObserverStorage | None = None,
    provider: ReadOnlySqliteFeedProvider | None = None,
    pid_path: Path = OBSERVER_PID_PATH,
) -> dict[str, Any]:
    """Assemble current observer, feed freshness, and safety status read-only."""
    store = storage or ObserverStorage(OBSERVER_DB_PATH)
    feed_provider = provider or ReadOnlySqliteFeedProvider(prod_db_path=PROD_DB_PATH)

    running, pid = _read_observer_pid(pid_path)
    state = store.get_state()
    feed_health = feed_provider.get_feed_health()
    universe = feed_provider.get_approved_universe()
    eligible_symbols = sorted([sym for sym, info in universe.items() if info.eligible])

    now_ist = datetime.now(timezone.utc).astimezone(IST).isoformat()
    observer_state = "RUNNING" if running else "STOPPED (DISABLED)"

    return {
        "research_only": True,
        "banner": "RESEARCH ONLY \u2014 NO TRADES ARE EXECUTED",
        "observer_status": observer_state,
        "running": running,
        "pid": pid if running else None,
        "auto_start": False,
        "strategy_version": STRATEGY_VERSION,
        "current_time_ist": now_ist,
        "started_at_ist": state.get("started_at_ist"),
        "last_heartbeat_ist": state.get("last_heartbeat_ist"),
        "last_poll_ist": state.get("last_poll_ist"),
        "last_error": state.get("last_error") or None,
        "feed": {
            "connected": feed_health.feed_connected,
            "status": "LIVE_CONNECTED" if feed_health.feed_connected else "DISCONNECTED_OR_STALE",
            "ws_lock_pid": feed_health.ws_lock_pid,
            "ws_lock_alive": feed_health.ws_lock_alive,
            "last_tick_timestamp_ist": feed_health.last_tick_ist,
            "tick_age_seconds": feed_health.tick_age_seconds,
            "reason": feed_health.reason,
        },
        "approved_symbols_count": len(eligible_symbols),
        "approved_symbols": eligible_symbols,
        "safety_guarantees": {
            "intraday_engine_coupled": False,
            "paper_positions_created": False,
            "broker_orders_disabled": True,
            "production_db_read_only": True,
            "observer_db_path": str(store.db_path),
        },
    }


@router.get("/status")
def get_observer_status():
    """Return observer runtime state, LIVE feed freshness, and isolation guarantees."""
    return build_observer_status()


@router.get("/signals")
def get_observer_signals(
    date_ist: Optional[str] = Query(default=None, description="IST date prefix YYYY-MM-DD"),
    symbol: Optional[str] = Query(default=None),
    accepted: Optional[bool] = Query(default=None),
    limit: int = Query(default=200, ge=1, le=1000),
):
    """Return recorded research signal observations and latest forward tracking state."""
    store = ObserverStorage(OBSERVER_DB_PATH)
    rows = store.query_signals(date_ist=date_ist, symbol=symbol, accepted=accepted, limit=limit)
    return {
        "research_only": True,
        "count": len(rows),
        "signals": rows,
    }


@router.get("/metrics")
def get_observer_metrics(
    date_ist: Optional[str] = Query(default=None, description="IST date YYYY-MM-DD"),
):
    """Return forward-validation metrics (counts, hit rates, MFE/MAE, hypothetical net result)."""
    store = ObserverStorage(OBSERVER_DB_PATH)
    metrics = store.compute_metrics(date_ist=date_ist)
    metrics["research_only"] = True
    return metrics


@router.get("/events")
def get_observer_events(limit: int = Query(default=100, ge=1, le=500)):
    """Return observer diagnostic events from signal_observer.db."""
    store = ObserverStorage(OBSERVER_DB_PATH)
    events = store.query_events(limit=limit)
    return {
        "research_only": True,
        "count": len(events),
        "events": events,
    }


@router.post("/start", dependencies=[Depends(_require_observer_admin_auth)])
def start_observer_process():
    """Authenticated control endpoint to launch the isolated signal observer process."""
    running, pid = _read_observer_pid()
    if running:
        return {"status": "already_running", "pid": pid, "intraday_engine_untouched": True}

    OBSERVER_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    log_file = open(OBSERVER_LOG_PATH, "a", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "-m", "app.research.signal_observer.observer"],
        cwd=str(PROJECT_APP_DIR),
        stdout=log_file,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    return {
        "status": "started",
        "pid": proc.pid,
        "research_only": True,
        "intraday_engine_untouched": True,
    }


@router.post("/stop", dependencies=[Depends(_require_observer_admin_auth)])
def stop_observer_process():
    """Authenticated control endpoint to stop the isolated signal observer process."""
    running, pid = _read_observer_pid()
    if not running or pid is None:
        return {"status": "already_stopped", "intraday_engine_untouched": True}

    try:
        cmdline_path = Path(f"/proc/{pid}/cmdline")
        if cmdline_path.exists():
            cmd = cmdline_path.read_bytes().decode("utf-8", errors="ignore")
            if "signal_observer" not in cmd:
                raise HTTPException(
                    status_code=409,
                    detail=f"Refusing to signal PID {pid}: not a signal_observer process.",
                )
        os.kill(pid, signal.SIGTERM)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to stop observer PID {pid}: {exc}") from exc

    return {
        "status": "stopping",
        "pid": pid,
        "intraday_engine_untouched": True,
    }
