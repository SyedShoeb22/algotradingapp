"""Read-only market data and candidate universe provider for the LIVE signal observer.

Strict safety guarantees:
- Opens production SQLite (algo_trading.db) exclusively via URI ``?mode=ro``.
- Never writes to algo_trading.db or opens a read-write SQLAlchemy session.
- Reads the Angel One WebSocket lock file read-only without acquiring or touching it.
- Never initializes SmartConnect or opens a second WebSocket connection.
"""

from __future__ import annotations

import os
import re
import sqlite3
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

import pandas as pd

from app.core.candidates import APPROVED_CANDIDATE_UNIVERSE
from app.research.signal_observer.config import (
    CANDLE_LOOKBACK_DAYS,
    IST,
    MAX_FEED_HEARTBEAT_AGE_SECONDS,
    MAX_TICK_AGE_SECONDS,
    PROD_DB_PATH,
    RECENT_TICK_LOOKBACK_MINUTES,
    WS_LOCK_PATH,
)
from app.research.signal_observer.models import CandidateInfo, FeedHealthStatus

EXCLUDED_SERIES = {"BE", "BZ", "SM", "ST", "IT"}
INTERVAL_MINUTES = {"1min": 1, "5min": 5, "15min": 15, "1hour": 60}


@dataclass(frozen=True)
class CandleSeriesResult:
    """Completed candle frame paired with completeness/validity diagnostics."""

    df: pd.DataFrame
    has_incomplete: bool = False
    has_invalid: bool = False
    diagnostic: str | None = None


def _utc_naive(dt: datetime | None = None) -> datetime:
    ref = dt or datetime.now(timezone.utc)
    if ref.tzinfo is not None:
        return ref.astimezone(timezone.utc).replace(tzinfo=None)
    return ref


def utc_naive_to_ist_iso(dt_naive: datetime | None) -> str | None:
    """Convert a UTC-naive datetime (as stored in production DB) to IST ISO string."""
    if dt_naive is None:
        return None
    aware_utc = (
        dt_naive.replace(tzinfo=timezone.utc)
        if dt_naive.tzinfo is None
        else dt_naive.astimezone(timezone.utc)
    )
    return aware_utc.astimezone(IST).isoformat()


def _parse_db_timestamp(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return _utc_naive(value)
    text = str(value).strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text)
        return _utc_naive(dt)
    except ValueError:
        return None


def _default_pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _evaluate_candidate_record(symbol: str, info: dict[str, Any]) -> CandidateInfo:
    series = str(info.get("series", "EQ")).upper()
    approved = bool(info.get("approved", False))
    execution_enabled = bool(info.get("execution_enabled", False))
    token = str(info.get("token", ""))
    exchange = str(info.get("exchange", "NSE"))
    tick_size = float(info.get("tick_size", 0.05) or 0.05)
    name = str(info.get("name", symbol))

    if not approved:
        return CandidateInfo(symbol, name, token, exchange, series, tick_size, approved, execution_enabled, False, "Symbol not approved in candidate universe.")
    if series in EXCLUDED_SERIES or symbol.upper().endswith("-BE"):
        return CandidateInfo(symbol, name, token, exchange, series, tick_size, approved, execution_enabled, False, f"Trade-for-Trade ({series} series) delivery-only; excluded from intraday signals.")
    if series != "EQ" or not symbol.upper().endswith("-EQ"):
        return CandidateInfo(symbol, name, token, exchange, series, tick_size, approved, execution_enabled, False, f"Non-standard series \'{series}\'; only NSE cash EQ series permitted.")
    if not execution_enabled:
        return CandidateInfo(symbol, name, token, exchange, series, tick_size, approved, execution_enabled, False, "Candidate disabled in universe configuration.")

    return CandidateInfo(symbol, name, token, exchange, series, tick_size, approved, execution_enabled, True, "Eligible approved NSE cash EQ candidate.")


class MarketDataProvider(ABC):
    """Abstract interface allowing real read-only SQLite feed and clean unit-test mocks."""

    @abstractmethod
    def get_approved_universe(self) -> dict[str, CandidateInfo]:
        raise NotImplementedError

    @abstractmethod
    def get_feed_health(self, now_utc: datetime | None = None) -> FeedHealthStatus:
        raise NotImplementedError

    @abstractmethod
    def get_latest_tick(
        self, symbol: str, now_utc: datetime | None = None
    ) -> tuple[float | None, float | None, str, datetime | None, str | None]:
        """Return (ltp, age_seconds, status, tick_utc_naive, tick_ist_iso)."""
        raise NotImplementedError

    @abstractmethod
    def get_recent_tick_prices(
        self, symbol: str, lookback_minutes: int = RECENT_TICK_LOOKBACK_MINUTES, limit: int = 100, now_utc: datetime | None = None
    ) -> list[float]:
        raise NotImplementedError

    @abstractmethod
    def get_ticks_between(
        self, symbol: str, start_utc: datetime, end_utc: datetime
    ) -> list[tuple[datetime, float]]:
        raise NotImplementedError

    @abstractmethod
    def get_candle_series(
        self, symbol: str, interval: str = "5min", days: int = CANDLE_LOOKBACK_DAYS, now_utc: datetime | None = None
    ) -> CandleSeriesResult:
        raise NotImplementedError


class ReadOnlySqliteFeedProvider(MarketDataProvider):
    """Consumes ticks and completed candles from production algo_trading.db read-only."""

    def __init__(
        self,
        prod_db_path: Path | str = PROD_DB_PATH,
        ws_lock_path: Path | str = WS_LOCK_PATH,
        dynamic_candidates_json: Path | str | None = None,
        pid_alive_fn: Callable[[int], bool] = _default_pid_alive,
    ):
        self.prod_db_path = Path(prod_db_path)
        self.ws_lock_path = Path(ws_lock_path)
        self._unused_dynamic_candidates_json = dynamic_candidates_json
        self._pid_alive_fn = pid_alive_fn

    def _connect_ro(self) -> sqlite3.Connection:
        if not self.prod_db_path.exists():
            raise FileNotFoundError(f"Production database not found: {self.prod_db_path}")
        conn = sqlite3.connect(
            f"file:{self.prod_db_path}?mode=ro",
            uri=True,
            timeout=5.0,
            isolation_level=None,
        )
        conn.row_factory = sqlite3.Row
        return conn

    def get_approved_universe(self) -> dict[str, CandidateInfo]:
        """Return strictly the 12-symbol user-approved base universe (no dynamic additions)."""
        return {
            sym: _evaluate_candidate_record(sym, dict(info))
            for sym, info in APPROVED_CANDIDATE_UNIVERSE.items()
        }

    def get_feed_health(self, now_utc: datetime | None = None) -> FeedHealthStatus:
        ref_utc = _utc_naive(now_utc)
        ws_pid: int | None = None
        ws_alive = False

        if not self.ws_lock_path.exists():
            return FeedHealthStatus(False, None, False, None, None, None, f"WebSocket lock file missing: {self.ws_lock_path}")

        try:
            lock_txt = self.ws_lock_path.read_text(encoding="utf-8", errors="ignore").strip()
            match = re.search(r"PID=(\d+)", lock_txt)
            if match:
                ws_pid = int(match.group(1))
                ws_alive = self._pid_alive_fn(ws_pid)
        except Exception as exc:
            return FeedHealthStatus(False, None, False, None, None, None, f"Unable to inspect WS lock read-only: {exc}")

        if not ws_alive:
            return FeedHealthStatus(False, ws_pid, False, None, None, None, f"WebSocket owner PID {ws_pid} is not alive.")

        try:
            conn = self._connect_ro()
            try:
                row = conn.execute(
                    "SELECT MAX(received_at) AS max_ts FROM market_ticks WHERE ltp > 0"
                ).fetchone()
            finally:
                conn.close()
        except Exception as exc:
            return FeedHealthStatus(False, ws_pid, True, None, None, None, f"Production DB read error: {exc}")

        last_tick_utc = _parse_db_timestamp(row["max_ts"] if row else None)
        if last_tick_utc is None:
            return FeedHealthStatus(False, ws_pid, True, None, None, None, "No ticks recorded in market_ticks.")

        age = round((ref_utc - last_tick_utc).total_seconds(), 3)
        last_tick_ist = utc_naive_to_ist_iso(last_tick_utc)
        if age > MAX_FEED_HEARTBEAT_AGE_SECONDS or age < -10.0:
            return FeedHealthStatus(
                False,
                ws_pid,
                True,
                last_tick_utc,
                last_tick_ist,
                age,
                f"Collector tick heartbeat stale (age={age:.1f}s > {MAX_FEED_HEARTBEAT_AGE_SECONDS:.0f}s).",
            )

        return FeedHealthStatus(
            True,
            ws_pid,
            True,
            last_tick_utc,
            last_tick_ist,
            age,
            f"LIVE collector PID {ws_pid} healthy (latest tick age={age:.1f}s).",
        )

    def get_latest_tick(
        self, symbol: str, now_utc: datetime | None = None
    ) -> tuple[float | None, float | None, str, datetime | None, str | None]:
        ref_utc = _utc_naive(now_utc)
        try:
            conn = self._connect_ro()
            try:
                row = conn.execute(
                    """
                    SELECT ltp, received_at
                    FROM market_ticks
                    WHERE symbol = ? AND ltp > 0
                    ORDER BY received_at DESC, id DESC
                    LIMIT 1
                    """,
                    (symbol,),
                ).fetchone()
            finally:
                conn.close()
        except Exception:
            return None, None, "NO_TICKS", None, None

        if not row or row["ltp"] is None or float(row["ltp"]) <= 0:
            return None, None, "NO_TICKS", None, None

        tick_utc = _parse_db_timestamp(row["received_at"])
        if tick_utc is None:
            return float(row["ltp"]), None, "STALE", None, None

        age = round((ref_utc - tick_utc).total_seconds(), 3)
        status = "LIVE_CONNECTED" if (-5.0 <= age <= MAX_TICK_AGE_SECONDS) else "STALE"
        return float(row["ltp"]), age, status, tick_utc, utc_naive_to_ist_iso(tick_utc)

    def get_recent_tick_prices(
        self, symbol: str, lookback_minutes: int = RECENT_TICK_LOOKBACK_MINUTES, limit: int = 100, now_utc: datetime | None = None
    ) -> list[float]:
        ref_utc = _utc_naive(now_utc)
        since_str = (ref_utc - timedelta(minutes=lookback_minutes)).strftime("%Y-%m-%d %H:%M:%S.%f")
        try:
            conn = self._connect_ro()
            try:
                rows = conn.execute(
                    """
                    SELECT ltp
                    FROM market_ticks
                    WHERE symbol = ? AND received_at >= ? AND ltp > 0
                    ORDER BY received_at ASC, id ASC
                    LIMIT ?
                    """,
                    (symbol, since_str, int(limit)),
                ).fetchall()
                return [float(r["ltp"]) for r in rows if r["ltp"] and float(r["ltp"]) > 0]
            finally:
                conn.close()
        except Exception:
            return []

    def get_ticks_between(
        self, symbol: str, start_utc: datetime, end_utc: datetime
    ) -> list[tuple[datetime, float]]:
        s_str = _utc_naive(start_utc).strftime("%Y-%m-%d %H:%M:%S.%f")
        e_str = _utc_naive(end_utc).strftime("%Y-%m-%d %H:%M:%S.%f")
        try:
            conn = self._connect_ro()
            try:
                rows = conn.execute(
                    """
                    SELECT received_at, ltp
                    FROM market_ticks
                    WHERE symbol = ? AND received_at >= ? AND received_at <= ? AND ltp > 0
                    ORDER BY received_at ASC, id ASC
                    """,
                    (symbol, s_str, e_str),
                ).fetchall()
                out: list[tuple[datetime, float]] = []
                for r in rows:
                    ts = _parse_db_timestamp(r["received_at"])
                    if ts is not None and r["ltp"] is not None:
                        out.append((ts, float(r["ltp"])))
                return out
            finally:
                conn.close()
        except Exception:
            return []

    def get_candle_series(
        self, symbol: str, interval: str = "5min", days: int = CANDLE_LOOKBACK_DAYS, now_utc: datetime | None = None
    ) -> CandleSeriesResult:
        ref_utc = _utc_naive(now_utc)
        since_str = (ref_utc - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
        bar_mins = INTERVAL_MINUTES.get(interval, 5)
        bar_delta = timedelta(minutes=bar_mins)

        try:
            conn = self._connect_ro()
            try:
                rows = conn.execute(
                    """
                    SELECT candle_start, open, high, low, close, tick_count, volume, source
                    FROM candles
                    WHERE symbol = ? AND interval = ? AND candle_start >= ?
                    ORDER BY candle_start ASC
                    """,
                    (symbol, interval, since_str),
                ).fetchall()
            finally:
                conn.close()
        except Exception as exc:
            return CandleSeriesResult(pd.DataFrame(), False, True, f"Candle read error: {exc}")

        if not rows:
            return CandleSeriesResult(pd.DataFrame(), False, False, f"No {interval} candles available.")

        records = [dict(r) for r in rows]
        df = pd.DataFrame(records)
        df["candle_start"] = pd.to_datetime(df["candle_start"], errors="coerce")
        for col in ("open", "high", "low", "close", "tick_count", "volume"):
            df[col] = pd.to_numeric(df[col], errors="coerce")

        has_incomplete = False
        has_invalid = False
        diag: str | None = None

        latest = df.iloc[-1]
        latest_start = latest["candle_start"].to_pydatetime() if pd.notna(latest["candle_start"]) else None
        if latest_start is None:
            return CandleSeriesResult(pd.DataFrame(), False, True, "Invalid candle timestamp.")
        if latest_start.tzinfo is not None:
            latest_start = latest_start.astimezone(timezone.utc).replace(tzinfo=None)

        if latest_start + bar_delta > ref_utc:
            has_incomplete = True
            diag = f"Latest {interval} candle starting {latest_start} is incomplete (closes at {latest_start + bar_delta})."

        ohlc_bad = (
            df[["open", "high", "low", "close"]].iloc[-1].isna().any()
            or float(latest["open"]) <= 0
            or float(latest["close"]) <= 0
            or float(latest["high"]) < float(latest["low"])
            or float(latest["high"]) < max(float(latest["open"]), float(latest["close"]))
            or float(latest["low"]) > min(float(latest["open"]), float(latest["close"]))
        )
        live_zero_ticks = str(latest.get("source", "")) == "live" and (
            pd.isna(latest["tick_count"]) or float(latest["tick_count"]) <= 0
        )
        if ohlc_bad or live_zero_ticks:
            has_invalid = True
            diag = f"Latest {interval} candle has invalid OHLC or zero live activity."

        df["tick_count"] = df["tick_count"].fillna(0)
        df["volume"] = df["volume"].fillna(0)
        df["source"] = df["source"].fillna("live").astype(str)
        df = df.dropna(subset=["candle_start", "open", "high", "low", "close"]).copy()

        completed_mask = (df["candle_start"].dt.tz_localize(None) + bar_delta) <= pd.Timestamp(ref_utc)
        valid_ohlc_mask = (
            (df["open"] > 0)
            & (df["close"] > 0)
            & (df["high"] >= df["low"])
            & (df["high"] >= df[["open", "close"]].max(axis=1))
            & (df["low"] <= df[["open", "close"]].min(axis=1))
        )
        df = df[completed_mask & valid_ohlc_mask].reset_index(drop=True)
        if not df.empty:
            df["activity_raw"] = df["volume"].where(df["volume"] > 0, df["tick_count"]).astype(float)
            df["effective_volume"] = df["activity_raw"]

        return CandleSeriesResult(df=df, has_incomplete=has_incomplete, has_invalid=has_invalid, diagnostic=diag)
