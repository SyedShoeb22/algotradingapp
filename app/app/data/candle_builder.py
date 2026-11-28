"""Build completed candles from ticks belonging to the active watchlist token."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pandas as pd
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.core.config import INTERVALS
from app.core.database import SessionLocal
from app.core.events import log_event
from app.core.models import Candle, MarketTick, WatchlistSymbol

TICK_LOOKBACK = timedelta(hours=48)


def load_ticks(symbol: str, token: str, exchange: str = "NSE") -> pd.DataFrame:
    """Load ticks only for the exact active token and exchange."""
    if not token:
        return pd.DataFrame()

    cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - TICK_LOOKBACK

    with SessionLocal() as db:
        ticks = (
            db.query(MarketTick)
            .filter(
                MarketTick.symbol == symbol,
                MarketTick.token == str(token),
                MarketTick.exchange == exchange,
                MarketTick.received_at >= cutoff,
                MarketTick.ltp > 0,
            )
            .order_by(MarketTick.received_at.asc())
            .all()
        )

        if not ticks:
            return pd.DataFrame()

        return pd.DataFrame([
            {"received_at": t.received_at, "ltp": t.ltp}
            for t in ticks
        ])


def generate_candles(
    df: pd.DataFrame,
    symbol: str,
    interval: str,
    rule: str,
    source: str = "live",
) -> pd.DataFrame:
    """Build completed OHLC candles from one verified tick stream."""
    if df.empty:
        return pd.DataFrame()

    df = df.copy()
    df["received_at"] = pd.to_datetime(df["received_at"], utc=True)
    df["ltp"] = pd.to_numeric(df["ltp"], errors="coerce")
    df = df.dropna(subset=["received_at", "ltp"])
    df = df[df["ltp"] > 0]

    if df.empty:
        return pd.DataFrame()

    df = df.sort_values("received_at").set_index("received_at")
    price = df["ltp"]

    candles = price.resample(rule, label="left", closed="left").ohlc()
    candles["tick_count"] = price.resample(
        rule, label="left", closed="left"
    ).count()
    candles = candles.dropna(subset=["open"])

    current_bucket = pd.Timestamp.now(tz="UTC").floor(rule)
    candles = candles[candles.index < current_bucket]

    candles["symbol"] = symbol
    candles["interval"] = interval
    candles["source"] = source
    return candles.reset_index()


def save_candles(candles: pd.DataFrame) -> int:
    """Upsert candles, retaining provenance."""
    if candles.empty:
        return 0

    records = []
    for _, row in candles.iterrows():
        candle_time = row["received_at"].to_pydatetime().replace(tzinfo=None)
        records.append({
            "symbol": row["symbol"],
            "interval": row["interval"],
            "candle_start": candle_time,
            "open": float(row["open"]),
            "high": float(row["high"]),
            "low": float(row["low"]),
            "close": float(row["close"]),
            "tick_count": int(row["tick_count"]),
            "volume": 0,
            "source": str(row["source"]),
        })

    with SessionLocal() as db:
        statement = sqlite_insert(Candle).values(records)
        statement = statement.on_conflict_do_update(
            index_elements=["symbol", "interval", "candle_start"],
            set_={
                "open": statement.excluded.open,
                "high": statement.excluded.high,
                "low": statement.excluded.low,
                "close": statement.excluded.close,
                "tick_count": statement.excluded.tick_count,
                "volume": statement.excluded.volume,
                "source": statement.excluded.source,
            },
        )
        db.execute(statement)
        db.commit()

    return len(records)


def build_symbol_candles(
    symbol: str,
    intervals: dict[str, str] | None = None,
    token: str | None = None,
    exchange: str = "NSE",
) -> dict[str, int]:
    """Build candles from one exact watchlist token."""
    intervals = intervals or INTERVALS
    if not token:
        return {interval: 0 for interval in intervals}

    source = "simulated" if str(token).startswith("SIM-") else "live"
    df = load_ticks(symbol, str(token), exchange)
    if df.empty:
        return {interval: 0 for interval in intervals}

    result = {}
    for interval, rule in intervals.items():
        candles = generate_candles(df, symbol, interval, rule, source)
        result[interval] = save_candles(candles)
    return result


def build_all_candles(
    symbols: list[tuple[str, str, str]] | None = None,
) -> dict[str, dict[str, int]]:
    """Build candles only from each configured symbol's token."""
    if symbols is None:
        with SessionLocal() as db:
            entries = (
                db.query(WatchlistSymbol)
                .filter(WatchlistSymbol.enabled == 1)
                .all()
            )
            symbols = [
                (row.symbol, str(row.token), row.exchange)
                for row in entries
                if row.token
            ]

    summary = {}
    for symbol, token, exchange in symbols:
        try:
            summary[symbol] = build_symbol_candles(
                symbol, token=token, exchange=exchange
            )
        except Exception as error:
            summary[symbol] = {"error": str(error)}
            log_event("ERROR", "builder", f"{symbol} build failed: {error}")

    return summary


def latest_completed_candle(
    symbol: str, interval: str, source: str | None = None
) -> Candle | None:
    """Return the newest completed candle, optionally by provenance."""
    cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=30)

    with SessionLocal() as db:
        query = db.query(Candle).filter(
            Candle.symbol == symbol,
            Candle.interval == interval,
            Candle.candle_start >= cutoff,
        )
        if source:
            query = query.filter(Candle.source == source)
        return query.order_by(Candle.candle_start.desc()).first()
