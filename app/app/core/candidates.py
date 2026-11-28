"""Approved candidate universe configuration.

Maintains the 12 user-approved candidate stocks for isolated live-data collection
and paper-trading execution.

CRITICAL SAFETY RULES:
- All 12 stocks are pre-approved by user decision.
- Execution is strictly VIRTUAL PAPER TRADING ONLY.
- Real broker order execution remains completely disabled.
- Only these 12 candidate stocks have execution_enabled = True.
- This module is decoupled from the active database watchlist (WatchlistSymbol).
- Does NOT touch or overwrite WatchlistSymbol records in the database.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

DYNAMIC_CANDIDATES_JSON = Path("data/dynamic_candidates.json")

# 12 user-approved candidate stocks resolved against Angel One OpenAPI Scrip Master (NSE cash segment)
APPROVED_CANDIDATE_UNIVERSE: dict[str, dict[str, Any]] = {
    "ETERNAL-EQ": {
        "symbol": "ETERNAL-EQ",
        "name": "ETERNAL",
        "token": "5097",
        "exchange": "NSE",
        "series": "EQ",
        "lot_size": 1,
        "tick_size": 0.05,
        "approved": True,
        "execution_enabled": True,
        "collection_enabled": True,
    },
    "KWIL-EQ": {
        "symbol": "KWIL-EQ",
        "name": "KWIL",
        "token": "760946",
        "exchange": "NSE",
        "series": "EQ",
        "lot_size": 1,
        "tick_size": 0.01,
        "approved": True,
        "execution_enabled": True,
        "collection_enabled": True,
    },
    "LLOYDSENGG-EQ": {
        "symbol": "LLOYDSENGG-EQ",
        "name": "LLOYDSENGG",
        "token": "17801",
        "exchange": "NSE",
        "series": "EQ",
        "lot_size": 1,
        "tick_size": 0.01,
        "approved": True,
        "execution_enabled": True,
        "collection_enabled": True,
    },
    "ARVEE-BE": {
        "symbol": "ARVEE-BE",
        "name": "ARVEE",
        "token": "2820",
        "exchange": "NSE",
        "series": "BE",
        "lot_size": 1,
        "tick_size": 0.01,
        "approved": True,
        "execution_enabled": True,
        "collection_enabled": True,
    },
    "ASTRAL-EQ": {
        "symbol": "ASTRAL-EQ",
        "name": "ASTRAL",
        "token": "14418",
        "exchange": "NSE",
        "series": "EQ",
        "lot_size": 1,
        "tick_size": 0.10,
        "approved": True,
        "execution_enabled": True,
        "collection_enabled": True,
    },
    "KRBL-EQ": {
        "symbol": "KRBL-EQ",
        "name": "KRBL",
        "token": "10577",
        "exchange": "NSE",
        "series": "EQ",
        "lot_size": 1,
        "tick_size": 0.05,
        "approved": True,
        "execution_enabled": True,
        "collection_enabled": True,
    },
    "TEGA-EQ": {
        "symbol": "TEGA-EQ",
        "name": "TEGA",
        "token": "7105",
        "exchange": "NSE",
        "series": "EQ",
        "lot_size": 1,
        "tick_size": 0.10,
        "approved": True,
        "execution_enabled": True,
        "collection_enabled": True,
    },
    "WAAREEINDO-EQ": {
        "symbol": "WAAREEINDO-EQ",
        "name": "WAAREEINDO",
        "token": "19955",
        "exchange": "NSE",
        "series": "EQ",
        "lot_size": 1,
        "tick_size": 0.01,
        "approved": True,
        "execution_enabled": True,
        "collection_enabled": True,
    },
    "KSOLVES-EQ": {
        "symbol": "KSOLVES-EQ",
        "name": "KSOLVES",
        "token": "11060",
        "exchange": "NSE",
        "series": "EQ",
        "lot_size": 1,
        "tick_size": 0.01,
        "approved": True,
        "execution_enabled": True,
        "collection_enabled": True,
    },
    "ARIS-EQ": {
        "symbol": "ARIS-EQ",
        "name": "ARIS",
        "token": "757614",
        "exchange": "NSE",
        "series": "EQ",
        "lot_size": 1,
        "tick_size": 0.01,
        "approved": True,
        "execution_enabled": True,
        "collection_enabled": True,
    },
    "ALEMBICLTD-EQ": {
        "symbol": "ALEMBICLTD-EQ",
        "name": "ALEMBICLTD",
        "token": "79",
        "exchange": "NSE",
        "series": "EQ",
        "lot_size": 1,
        "tick_size": 0.01,
        "approved": True,
        "execution_enabled": True,
        "collection_enabled": True,
    },
    "PARKHOSPS-EQ": {
        "symbol": "PARKHOSPS-EQ",
        "name": "PARKHOSPS",
        "token": "760351",
        "exchange": "NSE",
        "series": "EQ",
        "lot_size": 1,
        "tick_size": 0.01,
        "approved": True,
        "execution_enabled": True,
        "collection_enabled": True,
    },
}

def get_dynamic_candidates() -> dict[str, dict[str, Any]]:
    """Fetch dynamically added candidates from SQLite database, with JSON fallback."""
    candidates = {}
    try:
        from app.core.database import SessionLocal
        from app.core.models import DynamicCandidate

        with SessionLocal() as db:
            rows = db.query(DynamicCandidate).all()
            for row in rows:
                candidates[row.symbol] = {
                    "symbol": row.symbol,
                    "name": row.name,
                    "token": str(row.token),
                    "exchange": row.exchange,
                    "series": row.series,
                    "lot_size": row.lot_size,
                    "tick_size": row.tick_size,
                    "approved": bool(row.approved),
                    "execution_enabled": bool(row.execution_enabled),
                    "collection_enabled": bool(row.collection_enabled),
                    "status": row.status,
                    "created_at": str(row.created_at) if row.created_at else None,
                }
    except Exception:
        pass

    # Merge or fallback to JSON file if available
    if DYNAMIC_CANDIDATES_JSON.exists():
        try:
            with open(DYNAMIC_CANDIDATES_JSON, "r", encoding="utf-8") as f:
                data = json.load(f)
                for sym, info in data.items():
                    if sym not in candidates:
                        candidates[sym] = info
        except Exception:
            pass

    return candidates


def get_candidate_universe() -> dict[str, dict[str, Any]]:
    """Return combined dictionary of base 12 approved candidates and dynamic candidates.

    Base 12 candidates are immutable and never overwritten.
    """
    universe = {k: dict(v) for k, v in APPROVED_CANDIDATE_UNIVERSE.items()}
    dynamic = get_dynamic_candidates()
    for k, v in dynamic.items():
        if k not in universe:
            universe[k] = dict(v)
    return universe


def get_candidate_symbols() -> list[str]:
    """Return all candidate trading symbols (base 12 + dynamic candidates)."""
    return list(get_candidate_universe().keys())


def get_candidate_tokens() -> dict[str, str]:
    """Return mapping of trading symbol to broker token for all candidate stocks."""
    return {sym: str(info["token"]) for sym, info in get_candidate_universe().items()}


def get_candidate_by_symbol(symbol: str) -> dict[str, Any] | None:
    """Find candidate metadata by trading symbol, bare name, or NSE: prefixed symbol."""
    s = symbol.strip().upper()
    universe = get_candidate_universe()

    # 1. Exact match in universe
    if s in universe:
        return dict(universe[s])

    # 2. Check bare names and prefixed aliases
    for sym, info in universe.items():
        name = info.get("name", "").upper()
        aliases = {
            sym.upper(),
            name,
            f"NSE:{sym.upper()}",
            f"NSE:{name}",
        }
        for suffix in ("-EQ", "-BE"):
            if sym.endswith(suffix):
                bare = sym[:-len(suffix)].upper()
                aliases.add(bare)
                aliases.add(f"NSE:{bare}")
        if s in aliases:
            return dict(info)

    return None


def is_candidate_approved(symbol: str) -> bool:
    """Check whether a symbol is part of the approved candidate universe (base or dynamic)."""
    info = get_candidate_by_symbol(symbol)
    return bool(info and info.get("approved") is True)


def is_execution_enabled(symbol: str) -> bool:
    """Check whether paper execution is enabled for candidate symbol.

    Returns True for all approved candidate stocks (base 12 + dynamic candidates).
    Returns False for non-candidate or unapproved symbols.
    """
    info = get_candidate_by_symbol(symbol)
    return bool(info and info.get("execution_enabled") is True)


def add_stock_candidate(query: str) -> dict[str, Any]:
    """Resolve an NSE stock name or symbol and add it as an approved candidate.

    Workflow:
    1. Resolve instrument via Angel One OpenAPI Scrip Master and official NSE equities list.
    2. Check for duplicate against existing candidate universe (by symbol and name).
    3. Persist to SQLite table 'dynamic_candidates' and JSON backup.
    4. Automatically enable approved=True, execution_enabled=True, collection_enabled=True.
    5. Ensure paper trading account is initialized with default capital.
    6. Dynamically subscribe live collector if engine is running.
    7. Return resolved candidate metadata.
    """
    from app.broker.instruments import InstrumentResolver
    resolver = InstrumentResolver()

    resolved = resolver.resolve_candidate(query)
    symbol = resolved["symbol"]
    name = resolved["name"].upper()

    universe = get_candidate_universe()

    # Duplicate check: symbol or bare name already in candidate universe
    if symbol in universe:
        raise ValueError(f"Stock '{symbol}' is already in the candidate universe.")

    for existing_sym, existing_info in universe.items():
        if existing_sym.upper() == symbol or existing_info.get("name", "").upper() == name:
            raise ValueError(
                f"Stock '{resolved['name']}' ({symbol}) is already in the candidate universe as '{existing_sym}'."
            )

    # Persist candidate to SQLite
    from app.core.database import SessionLocal, initialize_database
    from app.core.models import DynamicCandidate, PaperAccount
    from app.core.events import log_event

    initialize_database()

    with SessionLocal() as db:
        existing = db.query(DynamicCandidate).filter(DynamicCandidate.symbol == symbol).first()
        if not existing:
            dyn = DynamicCandidate(
                symbol=symbol,
                name=resolved["name"],
                token=resolved["token"],
                exchange=resolved["exchange"],
                series=resolved["series"],
                lot_size=resolved["lot_size"],
                tick_size=resolved["tick_size"],
                approved=True,
                execution_enabled=True,
                collection_enabled=True,
                status="ACTIVE",
            )
            db.add(dyn)

        # Ensure PaperAccount exists for this candidate
        account = db.query(PaperAccount).filter(PaperAccount.symbol == symbol).first()
        if not account:
            account = PaperAccount(
                symbol=symbol,
                initial_capital=100000.0,
                cash=100000.0,
                realized_pnl=0.0,
            )
            db.add(account)

        db.commit()

    # Persist to JSON file backup for cross-restart resilience
    try:
        DYNAMIC_CANDIDATES_JSON.parent.mkdir(parents=True, exist_ok=True)
        data = {}
        if DYNAMIC_CANDIDATES_JSON.exists():
            try:
                with open(DYNAMIC_CANDIDATES_JSON, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except Exception:
                data = {}
        data[symbol] = resolved
        with open(DYNAMIC_CANDIDATES_JSON, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
    except Exception as e:
        log_event("WARN", "candidates", f"Failed to update dynamic candidate JSON file: {e}")

    log_event(
        "INFO", "candidates",
        f"Added candidate stock {symbol} (token {resolved['token']}) with PAPER TRADING ELIGIBILITY ENABLED"
    )

    # If an engine is active in memory, register symbol and subscribe dynamically
    try:
        from app.paper.runner import get_engine
        engine = get_engine()
        if engine and engine.collector:
            if hasattr(engine.collector, "subscribe_symbol"):
                engine.collector.subscribe_symbol(symbol, resolved["token"])
    except Exception as e:
        log_event("WARN", "candidates", f"Engine live collector notification: {e}")

    return resolved
