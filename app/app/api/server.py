"""FastAPI backend for the trading dashboard.

Serves the REST API consumed by the React dashboard and (in production)
the built frontend from ``dist/``. The API is a thin read/write layer
over the same SQLite database the engine uses, plus engine control
(start/stop) and on-demand backtests.
"""

from __future__ import annotations

from datetime import datetime, timezone, timedelta
from typing import Optional

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.core import watchlist as watchlist_service
from app.core.config import (
    BASE_DIR,
    GLOBAL_MAX_OPEN_POSITIONS,
    MAX_CANDLE_AGE_MINUTES,
    WEB_BUILD_DIR,
    angel_credentials_configured,
)
from app.core.database import SessionLocal, initialize_database
from app.core.models import (
    Candle,
    MarketTick,
    PaperAccount,
    PaperPosition,
    PaperTrade,
    ProcessedCandle,
    SystemEvent,
    WatchlistSymbol,
)
from app.paper.runner import get_engine, start_engine, stop_engine
from app.strategy.backtest import run_backtest
from app.strategy.indicators import calculate_indicators, load_candles
from app.strategy.signals import generate_signals

app = FastAPI(title="NSE Paper Trading Desk", version="2.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


# ----------------------------------------------------------------------
# Schemas
# ----------------------------------------------------------------------
class WatchlistAddRequest(BaseModel):
    symbol: str = Field(..., min_length=1, max_length=50)
    exchange: str = "NSE"
    interval: str = "5min"
    initial_capital: float = 100000.0
    max_position_value: float = 20000.0
    max_position_pct: float = 0.20


class WatchlistPatchRequest(BaseModel):
    enabled: Optional[bool] = None
    initial_capital: Optional[float] = Field(None, gt=0)
    max_position_value: Optional[float] = Field(None, gt=0)
    max_position_pct: Optional[float] = Field(None, gt=0, le=1)


class EngineStartRequest(BaseModel):
    simulate: bool = False


class HistoryImportRequest(BaseModel):
    symbol: str
    days: int = Field(5, ge=1, le=100)


class PaperTradeOrderRequest(BaseModel):
    symbol: str = Field(..., min_length=1, max_length=50)
    side: str = Field(..., min_length=3, max_length=4)
    quantity: int = Field(..., gt=0)
    price: Optional[float] = Field(None, gt=0)
    enable_auto_trading: Optional[bool] = False
    initial_capital: float = Field(100000.0, gt=0)


class CandidateAddRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=100, description="NSE stock name or symbol")


# ----------------------------------------------------------------------
# Health / status / engine control
# ----------------------------------------------------------------------
@app.get("/api/health")
def health():
    return {"status": "ok", "service": "nse-paper-trading-desk"}


@app.on_event("startup")
def on_startup():
    try:
        from app.data.retention import get_retention_scheduler
        scheduler = get_retention_scheduler()
        scheduler.start()
    except Exception as exc:
        logger.error(f"Failed to start retention scheduler on startup: {exc}")


@app.on_event("shutdown")
def on_shutdown():
    try:
        from app.data.retention import get_retention_scheduler
        scheduler = get_retention_scheduler()
        scheduler.stop()
    except Exception:
        pass


def _is_runner_active() -> tuple[bool, int, list[str], int]:
    """Check if the candidate paper engine runner process is active via lock PID and fresh ticks.
    
    Returns (is_active, tick_count, fresh_symbols, uptime_seconds).
    """
    try:
        import os
        import re
        from pathlib import Path

        lock_path = Path("/home/ubuntu/.algotrading_locks/angel_one_ws.lock")
        is_active = False
        runner_pid = None
        if lock_path.exists():
            text = lock_path.read_text().strip()
            m = re.search(r"PID=(\d+)", text)
            if m:
                pid = int(m.group(1))
                try:
                    os.kill(pid, 0)
                    is_active = True
                    runner_pid = pid
                except OSError:
                    is_active = False

        fresh_symbols = []
        tick_count = 0
        uptime_seconds = 0
        if is_active:
            if runner_pid:
                try:
                    stat_file = f"/proc/{runner_pid}/stat"
                    if os.path.exists(stat_file):
                        with open(stat_file) as f:
                            fields = f.read().split()
                        start_ticks = int(fields[21])
                        ticks_per_sec = os.sysconf(os.sysconf_names['SC_CLK_TCK'])
                        with open('/proc/uptime') as f:
                            sys_uptime = float(f.read().split()[0])
                        uptime_seconds = max(0, int(sys_uptime - (start_ticks / ticks_per_sec)))
                except Exception:
                    uptime_seconds = 3600

            with SessionLocal() as db:
                tick_count = db.query(MarketTick).count()
                five_min_ago = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=5)
                recent_ticks = (
                    db.query(MarketTick.symbol)
                    .filter(MarketTick.received_at >= five_min_ago)
                    .distinct()
                    .all()
                )
                fresh_symbols = [r[0] for r in recent_ticks]
        return is_active, tick_count, fresh_symbols, uptime_seconds
    except Exception:
        return False, 0, [], 0


@app.get("/api/status")
def status():
    engine = get_engine()
    if engine is not None and engine.started_at is not None and not engine._stop.is_set():
        return engine.status()

    # Check if candidate runner is active in background process
    is_active, tick_count, fresh_symbols, uptime_sec = _is_runner_active()
    symbols_snapshot = _watchlist_snapshot()
    if is_active:
        is_fresh = bool(fresh_symbols)
        return {
            "mode": "LIVE",
            "running": True,
            "collector": {
                "type": "live",
                "connected": True,
                "status": "LIVE_CONNECTED" if is_fresh else "STALE",
                "market_session": "OPEN" if is_fresh else "CLOSED / WEEKEND",
                "symbols": fresh_symbols if is_fresh else [s["symbol"] for s in symbols_snapshot],
                "ticks_received": tick_count,
                "ticks_written": tick_count,
            },
            "uptime_seconds": uptime_sec,
            "symbols": symbols_snapshot,
        }

    return {
        "mode": "STOPPED",
        "running": False,
        "collector": {
            "type": "none",
            "connected": False,
            "status": "DISCONNECTED",
            "market_session": "OFFLINE",
            "symbols": [],
            "ticks_received": 0,
            "ticks_written": 0,
        },
        "uptime_seconds": 0,
        "symbols": symbols_snapshot,
    }


def _watchlist_snapshot():
    """Full per-symbol snapshot; safe to call whether or not the engine runs."""
    with SessionLocal() as db:
        entries = list(db.query(WatchlistSymbol).all())
        existing_symbols = {e.symbol for e in entries}

        from app.core.candidates import get_candidate_universe
        universe = get_candidate_universe()
        for sym, info in universe.items():
            if sym not in existing_symbols:
                entries.append(
                    type("CandidateEntry", (), {
                        "symbol": sym,
                        "exchange": str(info.get("exchange", "NSE")),
                        "interval": "5min",
                        "token": str(info.get("token")),
                        "token_status": "OK",
                        "enabled": bool(info.get("execution_enabled", True)),
                        "initial_capital": 100000.0,
                    })()
                )

        result = []
        for e in entries:
            last_tick = (
                db.query(MarketTick)
                .filter(MarketTick.symbol == e.symbol)
                .order_by(MarketTick.received_at.desc())
                .first()
            )
            last_candle = (
                db.query(Candle)
                .filter(
                    Candle.symbol == e.symbol,
                    Candle.interval == e.interval,
                )
                .order_by(Candle.candle_start.desc())
                .first()
            )
            account = (
                db.query(PaperAccount)
                .filter(PaperAccount.symbol == e.symbol)
                .first()
            )
            position = (
                db.query(PaperPosition)
                .filter(PaperPosition.symbol == e.symbol)
                .first()
            )
            last_proc = (
                db.query(ProcessedCandle)
                .filter(
                    ProcessedCandle.symbol == e.symbol,
                    ProcessedCandle.interval == e.interval,
                )
                .order_by(ProcessedCandle.processed_at.desc())
                .first()
            )

            age = None
            if last_candle:
                age = round(
                    (
                        datetime.now(timezone.utc).replace(tzinfo=None)
                        - last_candle.candle_start
                    ).total_seconds()
                    / 60,
                    1,
                )

            result.append(
                {
                    "symbol": e.symbol,
                    "exchange": e.exchange,
                    "interval": e.interval,
                    "token": e.token,
                    "token_status": e.token_status,
                    "enabled": bool(e.enabled),
                    "last_price": last_tick.ltp if last_tick else None,
                    "last_tick_at": str(last_tick.received_at) if last_tick else None,
                    "last_candle_start": str(last_candle.candle_start)
                    if last_candle
                    else None,
                    "last_candle_age_min": age,
                    "candle_count": last_candle.tick_count if last_candle else 0,
                    "account": {
                        "initial_capital": account.initial_capital
                        if account
                        else e.initial_capital,
                        "cash": account.cash if account else None,
                        "realized_pnl": account.realized_pnl if account else 0.0,
                    },
                    "position": (
                        {
                            "quantity": position.quantity,
                            "average_price": position.average_price,
                            "last_price": position.last_price,
                            "unrealized_pnl": position.unrealized_pnl,
                        }
                        if position and position.quantity > 0
                        else None
                    ),
                    "last_signal": last_proc.signal if last_proc else None,
                    "last_evaluation": "EVALUATED" if last_proc else None,
                    "last_evaluation_reason": None,
                }
            )
        return result


@app.post("/api/engine/start")
def engine_start(payload: EngineStartRequest):
    engine = get_engine()
    if engine is not None:
        return {"status": "already_running", "mode": engine.mode}
    try:
        engine = start_engine(simulate=payload.simulate)
        return {"status": "started", "mode": engine.mode}
    except Exception as error:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=str(error)) from error


@app.post("/api/engine/stop")
def engine_stop():
    engine = get_engine()
    if engine is None:
        return {"status": "already_stopped"}
    stop_engine()
    return {"status": "stopped"}


# ----------------------------------------------------------------------
# Watchlist
# ----------------------------------------------------------------------
@app.get("/api/watchlist")
def watchlist():
    return {"symbols": _watchlist_snapshot()}


@app.post("/api/watchlist")
def watchlist_add(payload: WatchlistAddRequest):
    resolver = None
    try:
        from app.broker.instruments import InstrumentResolver

        resolver = InstrumentResolver()
    except Exception:  # noqa: BLE001 - master file missing is fine
        resolver = None

    try:
        entry = watchlist_service.add_symbol(
            symbol=payload.symbol,
            interval=payload.interval,
            exchange=payload.exchange,
            initial_capital=payload.initial_capital,
            max_position_value=payload.max_position_value,
            max_position_pct=payload.max_position_pct,
            resolver=resolver,
        )
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error

    return {
        "symbol": entry.symbol,
        "token": entry.token,
        "token_status": entry.token_status,
    }


@app.patch("/api/watchlist/{symbol}")
def watchlist_patch(symbol: str, payload: WatchlistPatchRequest):
    with SessionLocal() as db:
        entry = (
            db.query(WatchlistSymbol)
            .filter(WatchlistSymbol.symbol == symbol.upper())
            .first()
        )
        if not entry:
            raise HTTPException(status_code=404, detail="Symbol not found")

        if payload.enabled is not None:
            entry.enabled = 1 if payload.enabled else 0
        if payload.initial_capital is not None:
            entry.initial_capital = payload.initial_capital
            account = (
                db.query(PaperAccount)
                .filter(PaperAccount.symbol == entry.symbol)
                .first()
            )
            if account:
                account.initial_capital = payload.initial_capital
                account.cash = payload.initial_capital
                account.realized_pnl = 0.0
        if payload.max_position_value is not None:
            entry.max_position_value = payload.max_position_value
        if payload.max_position_pct is not None:
            entry.max_position_pct = payload.max_position_pct

        db.commit()

    return {"status": "updated", "symbol": symbol.upper()}


@app.delete("/api/watchlist/{symbol}")
def watchlist_delete(symbol: str):
    if not watchlist_service.remove_symbol(symbol):
        raise HTTPException(status_code=404, detail="Symbol not found")
    return {"status": "removed", "symbol": symbol.upper()}


@app.post("/api/watchlist/resolve")
def watchlist_resolve():
    try:
        from app.broker.instruments import InstrumentResolver

        resolver = InstrumentResolver()
    except Exception as error:  # noqa: BLE001
        raise HTTPException(
            status_code=400,
            detail=f"Scrip master unavailable: {error}. "
            "Run: python3 -m app.main instruments",
        ) from error

    results = watchlist_service.resolve_watchlist_tokens(
        resolver, only_unresolved=False
    )
    return {"resolved": results}


# ----------------------------------------------------------------------
# Dynamic Candidate Universe Endpoints
# ----------------------------------------------------------------------
@app.get("/api/candidates")
def list_candidates():
    """Return complete status of all candidates in the candidate universe (base 12 + dynamic).

    Delivers all 10 required fields:
    1. Stock (name & symbol)
    2. LIVE subscription (Connected/Disconnected)
    3. LTP (live price)
    4. Last tick (timestamp)
    5. Candle status (start, age, tick count, source)
    6. Strategy signal (BUY/SELL/HOLD)
    7. Paper eligibility (Enabled/Disabled)
    8. Paper position (Open/No position)
    9. Paper P&L (Gross before costs)
    10. Last evaluation (timestamp)
    """
    from app.core.candidates import get_candidate_universe
    universe = get_candidate_universe()
    is_runner_active, _, _, _ = _is_runner_active()

    with SessionLocal() as db:
        now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
        three_min_ago = now_utc - timedelta(minutes=3)

        candidates_list = []
        total_realized = 0.0
        total_unrealized = 0.0

        for symbol, info in universe.items():
            name = info.get("name", symbol.split("-")[0])
            token = str(info.get("token", ""))
            exchange = info.get("exchange", "NSE")
            series = info.get("series", "EQ")
            execution_enabled = bool(info.get("execution_enabled", True))

            # 1 & 2. Latest tick & connection status
            last_tick = (
                db.query(MarketTick)
                .filter(MarketTick.symbol == symbol)
                .order_by(MarketTick.received_at.desc())
                .first()
            )

            is_connected = False
            last_tick_at = None
            ltp = None
            if last_tick:
                last_tick_at = last_tick.received_at
                ltp = last_tick.ltp
                if last_tick.received_at >= three_min_ago:
                    is_connected = True

            # Distinguish LIVE_CONNECTED vs STALE vs DISCONNECTED
            if is_runner_active:
                if is_connected:
                    feed_status = "LIVE_CONNECTED"
                elif last_tick is not None:
                    feed_status = "STALE"
                else:
                    feed_status = "DISCONNECTED"
            else:
                feed_status = "DISCONNECTED"

            # 3. Latest candle status
            last_candle = (
                db.query(Candle)
                .filter(Candle.symbol == symbol, Candle.interval == "5min")
                .order_by(Candle.candle_start.desc())
                .first()
            )

            candle_age_min = None
            if last_candle:
                candle_age_min = round(
                    (now_utc - last_candle.candle_start).total_seconds() / 60, 1
                )

            # 4. Strategy signal & evaluation
            last_proc = (
                db.query(ProcessedCandle)
                .filter(
                    ProcessedCandle.symbol == symbol,
                    ProcessedCandle.interval == "5min",
                )
                .order_by(ProcessedCandle.processed_at.desc())
                .first()
            )

            # 5. Account and paper position
            account = db.query(PaperAccount).filter(PaperAccount.symbol == symbol).first()
            position = db.query(PaperPosition).filter(PaperPosition.symbol == symbol).first()

            cash = account.cash if account else 100000.0
            initial_cap = account.initial_capital if account else 100000.0
            realized_pnl = round(float(account.realized_pnl), 2) if account else 0.0
            unrealized_pnl = (
                round(float(position.unrealized_pnl), 2)
                if (position and position.quantity > 0)
                else 0.0
            )
            gross_pnl = round(realized_pnl + unrealized_pnl, 2)

            total_realized += realized_pnl
            total_unrealized += unrealized_pnl

            pos_info = None
            if position and position.quantity > 0:
                pos_info = {
                    "quantity": position.quantity,
                    "average_price": position.average_price,
                    "last_price": position.last_price or ltp,
                    "unrealized_pnl": unrealized_pnl,
                }

            candidates_list.append(
                {
                    "symbol": symbol,
                    "name": name,
                    "token": token,
                    "exchange": exchange,
                    "series": series,
                    "live_subscription": feed_status,
                    "ltp": ltp,
                    "last_tick_at": str(last_tick_at) if last_tick_at else None,
                    "candle_status": {
                        "start": str(last_candle.candle_start) if last_candle else None,
                        "age_minutes": candle_age_min,
                        "tick_count": last_candle.tick_count if last_candle else 0,
                        "source": last_candle.source if last_candle else None,
                    },
                    "strategy_signal": last_proc.signal if last_proc else "HOLD",
                    "paper_eligibility": "Enabled" if execution_enabled else "Disabled",
                    "paper_position": pos_info,
                    "has_position": bool(pos_info),
                    "paper_pnl": {
                        "realized": realized_pnl,
                        "unrealized": unrealized_pnl,
                        "gross_total": gross_pnl,
                        "label": "Gross Paper P&L before costs",
                    },
                    "last_evaluation": {
                        "status": "EVALUATED" if last_proc else "READY",
                        "timestamp": str(last_proc.processed_at) if last_proc else None,
                    },
                }
            )

    return {
        "status": "ok",
        "total_candidates": len(candidates_list),
        "total_realized_pnl": round(total_realized, 2),
        "total_unrealized_pnl": round(total_unrealized, 2),
        "total_gross_pnl": round(total_realized + total_unrealized, 2),
        "candidates": candidates_list,
    }


@app.post("/api/candidates/add")
def candidate_add(payload: CandidateAddRequest):
    """Add a new stock to the candidate universe for genuine LIVE data and paper trading."""
    try:
        from app.core.candidates import add_stock_candidate

        candidate = add_stock_candidate(payload.query)
        return {
            "status": "ok",
            "message": (
                f"Successfully added {candidate['symbol']} (token {candidate['token']}) "
                "with genuine LIVE subscription and PAPER trading enabled."
            ),
            "candidate": candidate,
        }
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except Exception as error:  # noqa: BLE001
        raise HTTPException(
            status_code=500,
            detail=f"Failed to add candidate stock: {error}",
        ) from error


# ----------------------------------------------------------------------
# Paper trading data
# ----------------------------------------------------------------------
@app.get("/api/accounts")
def accounts():
    with SessionLocal() as db:
        account_rows = {a.symbol: a for a in db.query(PaperAccount).all()}
        position_rows = {
            p.symbol: p for p in db.query(PaperPosition).all()
        }

        # Include all candidate universe stocks
        from app.core.candidates import get_candidate_universe
        candidates = get_candidate_universe()

        all_symbols = list(account_rows.keys())
        for sym in candidates.keys():
            if sym not in account_rows:
                all_symbols.append(sym)

        result = []
        for symbol in all_symbols:
            account = account_rows.get(symbol)
            position = position_rows.get(symbol)
            initial_cap = account.initial_capital if account else 100000.0
            cash = account.cash if account else 100000.0
            realized = account.realized_pnl if account else 0.0

            result.append(
                {
                    "symbol": symbol,
                    "initial_capital": initial_cap,
                    "cash": cash,
                    "realized_pnl": realized,
                    "position_value": round(
                        position.quantity * (position.last_price or 0), 2
                    )
                    if position and position.quantity > 0
                    else 0.0,
                    "position": {
                        "quantity": position.quantity,
                        "average_price": position.average_price,
                        "last_price": position.last_price,
                        "unrealized_pnl": position.unrealized_pnl,
                    }
                    if position and position.quantity > 0
                    else None,
                }
            )
    return {"accounts": result}


@app.get("/api/trades")
def trades(
    symbol: Optional[str] = None,
    limit: int = Query(100, ge=1, le=500),
):
    with SessionLocal() as db:
        query = db.query(PaperTrade).order_by(
            PaperTrade.executed_at.desc()
        )
        if symbol:
            query = query.filter(PaperTrade.symbol == symbol.upper())
        rows = query.limit(limit).all()

        return {
            "trades": [
                {
                    "id": t.id,
                    "symbol": t.symbol,
                    "side": t.side,
                    "quantity": t.quantity,
                    "price": t.price,
                    "trade_value": t.trade_value,
                    "pnl": t.pnl,
                    "strategy": t.strategy,
                    "executed_at": str(t.executed_at),
                }
                for t in rows
            ]
        }


@app.post("/api/paper/trade")
def paper_trade(payload: PaperTradeOrderRequest):
    """Execute a manual paper trade for a stock (e.g. TCS)."""
    try:
        from app.paper.engine import execute_paper_order
        result = execute_paper_order(
            symbol=payload.symbol,
            side=payload.side,
            quantity=payload.quantity,
            price=payload.price,
            strategy="MANUAL",
            enable_auto_trading=payload.enable_auto_trading,
            initial_capital=payload.initial_capital,
        )
        return result
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except Exception as error:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=str(error)) from error


@app.get("/api/paper/quote/{symbol}")
def paper_quote(symbol: str):
    """Get current price, paper account cash and position for a stock."""
    try:
        from app.paper.engine import get_stock_quote
        return get_stock_quote(symbol)
    except Exception as error:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=str(error)) from error


@app.get("/api/symbols/popular")
def popular_symbols():
    """Return common NSE stocks for quick selection in the UI."""
    return {
        "symbols": [
            {"symbol": "TCS", "full_symbol": "TCS-EQ", "name": "Tata Consultancy Services", "sector": "IT", "anchor": 4150.0},
            {"symbol": "RELIANCE", "full_symbol": "RELIANCE-EQ", "name": "Reliance Industries", "sector": "Conglomerate", "anchor": 2980.0},
            {"symbol": "INFY", "full_symbol": "INFY-EQ", "name": "Infosys", "sector": "IT", "anchor": 1890.0},
            {"symbol": "SBIN", "full_symbol": "SBIN-EQ", "name": "State Bank of India", "sector": "Banking", "anchor": 820.0},
            {"symbol": "HDFCBANK", "full_symbol": "HDFCBANK-EQ", "name": "HDFC Bank", "sector": "Banking", "anchor": 1680.0},
            {"symbol": "TATAMOTORS", "full_symbol": "TATAMOTORS-EQ", "name": "Tata Motors", "sector": "Auto", "anchor": 980.0},
            {"symbol": "ICICIBANK", "full_symbol": "ICICIBANK-EQ", "name": "ICICI Bank", "sector": "Banking", "anchor": 1250.0},
            {"symbol": "WIPRO", "full_symbol": "WIPRO-EQ", "name": "Wipro", "sector": "IT", "anchor": 560.0},
            {"symbol": "KROSS", "full_symbol": "KROSS-EQ", "name": "Kross", "sector": "Auto Ancillary", "anchor": 252.0},
            {"symbol": "LT", "full_symbol": "LT-EQ", "name": "Larsen & Toubro", "sector": "Infrastructure", "anchor": 3620.0},
            {"symbol": "ITC", "full_symbol": "ITC-EQ", "name": "ITC", "sector": "FMCG", "anchor": 475.0},
            {"symbol": "BHARTIARTL", "full_symbol": "BHARTIARTL-EQ", "name": "Bharti Airtel", "sector": "Telecom", "anchor": 1580.0},
        ]
    }


@app.get("/api/candles/{symbol}")
def candles(
    symbol: str,
    interval: str = "5min",
    limit: int = Query(300, ge=1, le=1000),
):
    with SessionLocal() as db:
        rows = (
            db.query(Candle)
            .filter(
                Candle.symbol == symbol.upper(),
                Candle.interval == interval,
            )
            .order_by(Candle.candle_start.desc())
            .limit(limit)
            .all()
        )

        return {
            "symbol": symbol.upper(),
            "interval": interval,
            "candles": [
                {
                    "time": str(c.candle_start),
                    "open": c.open,
                    "high": c.high,
                    "low": c.low,
                    "close": c.close,
                    "volume": c.volume,
                }
                for c in reversed(rows)
            ],
        }


@app.get("/api/signals/{symbol}")
def signals(symbol: str, interval: str = "5min", limit: int = 100):
    with SessionLocal() as db:
        rows = (
            db.query(ProcessedCandle)
            .filter(
                ProcessedCandle.symbol == symbol.upper(),
                ProcessedCandle.interval == interval,
            )
            .order_by(ProcessedCandle.candle_start.desc())
            .limit(limit)
            .all()
        )
        return {
            "symbol": symbol.upper(),
            "signals": [
                {
                    "candle_start": str(r.candle_start),
                    "signal": r.signal,
                    "processed_at": str(r.processed_at),
                }
                for r in reversed(rows)
            ],
        }


@app.get("/api/events")
def events(limit: int = Query(100, ge=1, le=500)):
    with SessionLocal() as db:
        rows = (
            db.query(SystemEvent)
            .order_by(SystemEvent.created_at.desc())
            .limit(limit)
            .all()
        )
        return {
            "events": [
                {
                    "id": e.id,
                    "level": e.level,
                    "source": e.source,
                    "message": e.message,
                    "created_at": str(e.created_at),
                }
                for e in rows
            ]
        }


# ----------------------------------------------------------------------
# History import / backtest / config
# ----------------------------------------------------------------------
@app.post("/api/history/import")
def history_import(payload: HistoryImportRequest):
    if not angel_credentials_configured():
        raise HTTPException(
            status_code=400,
            detail="Angel One credentials missing. Fill in .env first.",
        )

    with SessionLocal() as db:
        entry = (
            db.query(WatchlistSymbol)
            .filter(WatchlistSymbol.symbol == payload.symbol.upper())
            .first()
        )
    if not entry or not entry.token:
        raise HTTPException(
            status_code=404,
            detail=f"{payload.symbol} not in watchlist or token unresolved",
        )

    try:
        from app.broker.angel_one import connect_angel_one
        from app.broker.historical import import_historical_candles

        session = connect_angel_one()
        count = import_historical_candles(
            session["smart_api"],
            entry.symbol,
            entry.token,
            interval=entry.interval,
            days=payload.days,
            exchange=entry.exchange,
        )
        return {"status": "ok", "candles": count}
    except Exception as error:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=str(error)) from error


@app.get("/api/backtest/{symbol}")
def backtest(
    symbol: str,
    interval: str = "5min",
    days: int = Query(30, ge=1, le=180),
    capital: float = Query(100000.0, gt=0),
    max_position_value: float = Query(20000.0, gt=0),
    max_position_pct: float = Query(0.20, gt=0, le=1),
):
    try:
        result = run_backtest(
            symbol.upper(),
            interval=interval,
            days=days,
            initial_capital=capital,
            max_position_value=max_position_value,
            max_position_pct=max_position_pct,
        )
    except ValueError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error

    return {
        "symbol": result.symbol,
        "interval": result.interval,
        "initial_capital": result.initial_capital,
        "final_equity": result.final_equity,
        "total_return_pct": result.total_return_pct,
        "buy_signals": result.buy_signals,
        "sell_signals": result.sell_signals,
        "trades": result.trades[-100:],
        "equity_curve": result.equity_curve,
    }


@app.get("/api/indicators/{symbol}")
def indicators(symbol: str, interval: str = "5min", limit: int = 120):
    df = load_candles(symbol.upper(), interval, days=10)
    if df.empty:
        raise HTTPException(
            status_code=404,
            detail=f"No candles stored for {symbol.upper()} ({interval})",
        )
    df = calculate_indicators(df)
    df = generate_signals(df)
    tail = df.tail(limit)

    return {
        "symbol": symbol.upper(),
        "rows": [
            {
                "time": str(r.candle_start),
                "close": round(float(r.close), 2),
                "ema_20": None if r.ema_20 != r.ema_20 else round(float(r.ema_20), 3),
                "ema_50": None if r.ema_50 != r.ema_50 else round(float(r.ema_50), 3),
                "rsi_14": None if r.rsi_14 != r.rsi_14 else round(float(r.rsi_14), 2),
                "macd": None if r.macd != r.macd else round(float(r.macd), 4),
                "macd_signal": None if r.macd_signal != r.macd_signal else round(float(r.macd_signal), 4),
                "signal": r.signal,
                "reason": r.reason,
            }
            for r in tail.itertuples()
        ],
    }


@app.get("/api/config")
def config_info():
    engine = get_engine()
    return {
        "mode": engine.mode if engine else "STOPPED",
        "running": engine is not None,
        "simulate": bool(engine and engine.simulate),
        "angel_credentials_configured": angel_credentials_configured(),
        "cost_model": {
            "pnl_basis": "gross_before_costs",
            "fees_deducted": False,
            "description": "Gross paper P&L before costs (brokerage, STT, exchange charges, GST, stamp duty, and slippage are not deducted)",
        },
        "risk": {
            "max_candle_age_minutes": MAX_CANDLE_AGE_MINUTES,
            "global_max_open_positions": GLOBAL_MAX_OPEN_POSITIONS,
        },
        "project_root": str(BASE_DIR),
    }


# ----------------------------------------------------------------------
# Database storage monitoring & retention
# ----------------------------------------------------------------------
@app.get("/api/database/monitoring")
def database_monitoring():
    """Return database file size, WAL file size, tick counts, timestamps, and cleanup status."""
    from app.data.retention import get_database_stats
    return get_database_stats()


class CleanupRequest(BaseModel):
    retention_days: int = Field(7, ge=1, le=365)


@app.post("/api/database/cleanup")
def database_cleanup(payload: Optional[CleanupRequest] = None):
    """Trigger batched retention cleanup for raw market ticks older than retention_days."""
    from app.data.retention import cleanup_market_ticks
    days = payload.retention_days if payload else 7
    result = cleanup_market_ticks(retention_days=days)
    return result


# ----------------------------------------------------------------------
# Intraday Paper Trading Endpoints
# ----------------------------------------------------------------------
from app.intraday.costs import calculate_intraday_costs, estimate_position_costs
from app.intraday.eligibility import get_candidate_eligibility_report
from app.intraday.engine import intraday_engine
from app.intraday.models import (
    IntradayEngineEvent,
    IntradayPosition,
    IntradayTrade,
)
from app.intraday.strategy import (
    evaluate_intraday_signal,
    get_latest_live_tick,
    load_intraday_candles,
)


@app.get("/api/intraday/status")
def intraday_status():
    """Return intraday engine running state, virtual capital, risk counters, and summary."""
    return intraday_engine.get_status()


@app.get("/api/intraday/scanner")
def intraday_scanner():
    """Return candidate eligibility status, indicators (EMA, VWAP, RSI, Volume), and signal."""
    report = get_candidate_eligibility_report()
    results = []
    with SessionLocal() as db:
        for item in report:
            sym = item["symbol"]
            eval_res = intraday_engine._latest_evaluations.get(sym)
            if not eval_res:
                df = load_intraday_candles(sym, interval="5min", days=5)
                eval_res = evaluate_intraday_signal(db, sym, df)
                intraday_engine._latest_evaluations[sym] = eval_res

            merged = dict(item)
            merged.update({
                "ltp": eval_res.get("ltp"),
                "tick_age": eval_res.get("tick_age"),
                "tick_status": eval_res.get("tick_status"),
                "ema_20": eval_res.get("ema_20"),
                "ema_50": eval_res.get("ema_50"),
                "vwap": eval_res.get("vwap"),
                "rsi": eval_res.get("rsi"),
                "signal": eval_res.get("signal") if item["eligible"] else "EXCLUDED",
                "signal_reason": eval_res.get("reason") if item["eligible"] else item["reason"],
                "stop_loss": eval_res.get("stop_loss"),
                "target": eval_res.get("target"),
            })
            results.append(merged)
    return results


@app.get("/api/intraday/positions")
def intraday_positions():
    """Return active open intraday positions with mark-to-market prices and cost estimates."""
    with SessionLocal() as db:
        positions = (
            db.query(IntradayPosition)
            .filter(IntradayPosition.status == "OPEN", IntradayPosition.quantity > 0)
            .order_by(IntradayPosition.entry_time.desc())
            .all()
        )
        data = []
        for p in positions:
            ltp, _, _ = get_latest_live_tick(db, p.symbol)
            cur_price = ltp if (ltp and ltp > 0) else p.current_price
            cost_est = estimate_position_costs(p.entry_price, cur_price, p.quantity)
            data.append({
                "id": p.id,
                "symbol": p.symbol,
                "side": p.side,
                "quantity": p.quantity,
                "entry_price": p.entry_price,
                "current_price": cur_price,
                "stop_loss": p.stop_loss,
                "target": p.target,
                "allocated_margin": p.allocated_margin,
                "unrealized_pnl": cost_est["gross_unrealized_pnl"],
                "estimated_charges": cost_est["estimated_charges"],
                "net_unrealized_pnl": cost_est["net_unrealized_pnl"],
                "status": p.status,
                "entry_time": p.entry_time.isoformat() if p.entry_time else None,
                "updated_at": p.updated_at.isoformat() if p.updated_at else None,
            })
        return data


@app.get("/api/intraday/trades")
def intraday_trades(limit: int = 50):
    """Return executed intraday paper trades with full Indian cost breakdown."""
    with SessionLocal() as db:
        trades = (
            db.query(IntradayTrade)
            .order_by(IntradayTrade.executed_at.desc())
            .limit(limit)
            .all()
        )
        return [
            {
                "id": t.id,
                "symbol": t.symbol,
                "side": t.side,
                "quantity": t.quantity,
                "entry_price": t.entry_price,
                "exit_price": t.exit_price,
                "price": t.price,
                "trade_value": t.trade_value,
                "gross_pnl": t.gross_pnl,
                "brokerage": t.brokerage,
                "stt": t.stt,
                "exchange_charges": t.exchange_charges,
                "gst": t.gst,
                "sebi_charges": t.sebi_charges,
                "stamp_duty": t.stamp_duty,
                "slippage_cost": t.slippage_cost,
                "total_charges": t.total_charges,
                "net_pnl": t.net_pnl,
                "exit_reason": t.exit_reason,
                "strategy": t.strategy,
                "status": t.status,
                "executed_at": t.executed_at.isoformat() if t.executed_at else None,
            }
            for t in trades
        ]


@app.get("/api/intraday/events")
def intraday_events(limit: int = 50):
    """Return recent events from intraday_engine_events."""
    with SessionLocal() as db:
        events = (
            db.query(IntradayEngineEvent)
            .order_by(IntradayEngineEvent.created_at.desc())
            .limit(limit)
            .all()
        )
        return [
            {
                "id": e.id,
                "level": e.level,
                "source": e.source,
                "message": e.message,
                "created_at": e.created_at.isoformat() if e.created_at else None,
            }
            for e in events
        ]


@app.post("/api/intraday/start")
def intraday_start():
    """Start the intraday paper trading evaluation loop."""
    return intraday_engine.start()


@app.post("/api/intraday/stop")
def intraday_stop():
    """Stop the intraday paper trading evaluation loop."""
    return intraday_engine.stop()


class SquareOffRequest(BaseModel):
    symbol: Optional[str] = None


@app.post("/api/intraday/squareoff")
def intraday_square_off(payload: Optional[SquareOffRequest] = None):
    """Manually square off one or all open intraday positions."""
    sym = payload.symbol if payload else None
    return intraday_engine.manual_square_off(symbol=sym)


@app.get("/api/intraday/costs/calculator")
def intraday_costs_calculator(
    buy_price: float = Query(..., gt=0),
    sell_price: float = Query(..., gt=0),
    quantity: int = Query(..., gt=0),
    slippage_pct: float = Query(0.0002, ge=0),
):
    """Calculate exact Indian cash equity intraday charges for arbitrary trade parameters."""
    return calculate_intraday_costs(
        buy_price=buy_price,
        sell_price=sell_price,
        quantity=quantity,
        slippage_pct=slippage_pct,
    )


from app.research.signal_observer.api_routes import router as signal_observer_router

app.include_router(signal_observer_router)


# ----------------------------------------------------------------------
# Static frontend (production build) - mounted last
# ----------------------------------------------------------------------
if WEB_BUILD_DIR.exists():
    app.mount(
        "/",
        StaticFiles(directory=str(WEB_BUILD_DIR), html=True),
        name="web",
    )
else:
    @app.get("/")
    def index():
        return JSONResponse(
            {
                "message": "Dashboard build not found. "
                "Run: npm install && npm run build, then restart."
            }
        )
