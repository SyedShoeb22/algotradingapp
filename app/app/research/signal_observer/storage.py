"""Isolated SQLite research database for the LIVE signal observer.

Never connects to the production trading database (algo_trading.db).
Uses SQLite WAL mode, explicit transactions, and unique constraints to prevent
duplicate signal observations for the same (symbol, candle_timestamp, signal_type).
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

from app.research.signal_observer.config import IST, OBSERVER_DB_PATH
from app.research.signal_observer.models import (
    ObserverEventRecord,
    SignalEvaluationResult,
    SignalTrackingSnapshot,
)

TERMINAL_TRACKING_STATUSES = ("TARGET_HIT", "SL_HIT", "AMBIGUOUS", "SESSION_ENDED")


def now_ist_iso() -> str:
    """Return current Asia/Kolkata timestamp in ISO-8601 format."""
    return datetime.now(IST).isoformat()


class ObserverStorage:
    """Transactional storage manager for signal_observer.db."""

    def __init__(self, db_path: Path | str = OBSERVER_DB_PATH):
        self.db_path = Path(db_path)

    def _connect(self, read_only: bool = False) -> sqlite3.Connection:
        if read_only:
            conn = sqlite3.connect(
                f"file:{self.db_path}?mode=ro",
                uri=True,
                timeout=5.0,
                isolation_level=None,
            )
            conn.row_factory = sqlite3.Row
            return conn

        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect(read_only=False)
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def initialize(self) -> None:
        """Create research tables and indexes idempotently (never drops/deletes data)."""
        with self._transaction() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS signal_observations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    observation_timestamp_ist TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    signal_type TEXT NOT NULL,
                    reference_price REAL,
                    proposed_entry REAL,
                    proposed_stop_loss REAL,
                    proposed_target REAL,
                    ema20 REAL,
                    ema50 REAL,
                    rsi14 REAL,
                    macd REAL,
                    vwap REAL,
                    volume REAL,
                    buying_pressure_proxy REAL,
                    selling_pressure_proxy REAL,
                    estimated_net_rr REAL,
                    market_data_age_seconds REAL,
                    candle_timestamp TEXT NOT NULL,
                    accepted INTEGER NOT NULL,
                    rejection_reason TEXT,
                    strategy_version TEXT NOT NULL,
                    proposed_quantity INTEGER NOT NULL DEFAULT 0
                );

                CREATE UNIQUE INDEX IF NOT EXISTS uq_signal_obs_sym_candle_type
                    ON signal_observations (symbol, candle_timestamp, signal_type);
                CREATE INDEX IF NOT EXISTS idx_signal_obs_ts
                    ON signal_observations (observation_timestamp_ist);
                CREATE INDEX IF NOT EXISTS idx_signal_obs_sym_ts
                    ON signal_observations (symbol, observation_timestamp_ist);
                CREATE INDEX IF NOT EXISTS idx_signal_obs_accepted
                    ON signal_observations (accepted);

                CREATE TABLE IF NOT EXISTS signal_tracking (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    signal_id INTEGER NOT NULL REFERENCES signal_observations(id),
                    tracking_timestamp_ist TEXT NOT NULL,
                    ltp REAL NOT NULL,
                    favorable_excursion REAL NOT NULL,
                    adverse_excursion REAL NOT NULL,
                    target_touched INTEGER NOT NULL,
                    stop_loss_touched INTEGER NOT NULL,
                    time_elapsed_minutes REAL NOT NULL,
                    tracking_status TEXT NOT NULL,
                    hypothetical_net_pnl REAL,
                    estimated_charges REAL
                );

                CREATE INDEX IF NOT EXISTS idx_signal_track_sig_ts
                    ON signal_tracking (signal_id, tracking_timestamp_ist);
                CREATE INDEX IF NOT EXISTS idx_signal_track_status
                    ON signal_tracking (tracking_status);

                CREATE TABLE IF NOT EXISTS observer_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp_ist TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    symbol TEXT,
                    message TEXT NOT NULL,
                    severity TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_obs_events_ts
                    ON observer_events (timestamp_ist);
                CREATE INDEX IF NOT EXISTS idx_obs_events_sev
                    ON observer_events (severity);

                CREATE TABLE IF NOT EXISTS observer_state (
                    key TEXT PRIMARY KEY,
                    value TEXT
                );
                """
            )

    def record_observation(self, obs: SignalEvaluationResult) -> tuple[int | None, bool]:
        """Insert a signal observation idempotently.

        Returns (signal_id, inserted_new). Duplicates for the same
        (symbol, candle_timestamp, signal_type) return (existing_id, False).
        """
        with self._transaction() as conn:
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO signal_observations (
                    observation_timestamp_ist, symbol, signal_type,
                    reference_price, proposed_entry, proposed_stop_loss, proposed_target,
                    ema20, ema50, rsi14, macd, vwap, volume,
                    buying_pressure_proxy, selling_pressure_proxy, estimated_net_rr,
                    market_data_age_seconds, candle_timestamp,
                    accepted, rejection_reason, strategy_version, proposed_quantity
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    obs.observation_timestamp_ist,
                    obs.symbol,
                    obs.signal_type,
                    obs.reference_price,
                    obs.proposed_entry,
                    obs.proposed_stop_loss,
                    obs.proposed_target,
                    obs.ema20,
                    obs.ema50,
                    obs.rsi14,
                    obs.macd,
                    obs.vwap,
                    obs.volume,
                    obs.buying_pressure_proxy,
                    obs.selling_pressure_proxy,
                    obs.estimated_net_rr,
                    obs.market_data_age_seconds,
                    obs.candle_timestamp,
                    1 if obs.accepted else 0,
                    obs.rejection_reason,
                    obs.strategy_version,
                    int(obs.proposed_quantity or 0),
                ),
            )
            if cur.rowcount > 0:
                return int(cur.lastrowid), True

            existing = conn.execute(
                """
                SELECT id FROM signal_observations
                WHERE symbol = ? AND candle_timestamp = ? AND signal_type = ?
                """,
                (obs.symbol, obs.candle_timestamp, obs.signal_type),
            ).fetchone()
            return (int(existing["id"]) if existing else None), False

    def record_tracking(self, snap: SignalTrackingSnapshot) -> int:
        """Append a forward tracking snapshot row inside a transaction."""
        with self._transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO signal_tracking (
                    signal_id, tracking_timestamp_ist, ltp,
                    favorable_excursion, adverse_excursion,
                    target_touched, stop_loss_touched,
                    time_elapsed_minutes, tracking_status,
                    hypothetical_net_pnl, estimated_charges
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    snap.signal_id,
                    snap.tracking_timestamp_ist,
                    snap.ltp,
                    snap.favorable_excursion,
                    snap.adverse_excursion,
                    1 if snap.target_touched else 0,
                    1 if snap.stop_loss_touched else 0,
                    snap.time_elapsed_minutes,
                    snap.tracking_status,
                    snap.hypothetical_net_pnl,
                    snap.estimated_charges,
                ),
            )
            return int(cur.lastrowid)

    def log_event(
        self,
        event_type: str,
        message: str,
        severity: str = "INFO",
        symbol: str | None = None,
        timestamp_ist: str | None = None,
    ) -> int:
        """Persist an observer diagnostic event in signal_observer.db."""
        rec = ObserverEventRecord(
            timestamp_ist=timestamp_ist or now_ist_iso(),
            event_type=event_type,
            symbol=symbol,
            message=message,
            severity=severity,
        )
        with self._transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO observer_events (timestamp_ist, event_type, symbol, message, severity)
                VALUES (?, ?, ?, ?, ?)
                """,
                (rec.timestamp_ist, rec.event_type, rec.symbol, rec.message, rec.severity),
            )
            return int(cur.lastrowid)

    def set_state(self, updates: dict[str, Any]) -> None:
        """Upsert observer runtime metadata keys in observer_state."""
        with self._transaction() as conn:
            for k, v in updates.items():
                conn.execute(
                    """
                    INSERT INTO observer_state (key, value) VALUES (?, ?)
                    ON CONFLICT(key) DO UPDATE SET value = excluded.value
                    """,
                    (str(k), None if v is None else str(v)),
                )

    def get_state(self) -> dict[str, str | None]:
        """Read observer_state dictionary (read-only if file exists)."""
        if not self.db_path.exists():
            return {}
        conn = self._connect(read_only=True)
        try:
            rows = conn.execute("SELECT key, value FROM observer_state").fetchall()
            return {str(r["key"]): r["value"] for r in rows}
        finally:
            conn.close()

    def get_active_signals_for_tracking(self) -> list[dict[str, Any]]:
        """Return accepted signals that do not yet have a terminal tracking outcome."""
        if not self.db_path.exists():
            return []
        conn = self._connect(read_only=True)
        try:
            rows = conn.execute(
                """
                SELECT
                    s.*,
                    t.tracking_timestamp_ist AS latest_tracking_timestamp_ist,
                    t.ltp AS latest_ltp,
                    t.favorable_excursion AS latest_mfe,
                    t.adverse_excursion AS latest_mae,
                    t.target_touched AS latest_target_touched,
                    t.stop_loss_touched AS latest_sl_touched,
                    t.tracking_status AS latest_tracking_status
                FROM signal_observations s
                LEFT JOIN signal_tracking t ON t.id = (
                    SELECT t2.id FROM signal_tracking t2
                    WHERE t2.signal_id = s.id
                    ORDER BY t2.id DESC LIMIT 1
                )
                WHERE s.accepted = 1
                  AND (t.tracking_status IS NULL OR t.tracking_status NOT IN ('TARGET_HIT', 'SL_HIT', 'AMBIGUOUS', 'SESSION_ENDED'))
                ORDER BY s.id ASC
                """
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def query_signals(
        self,
        date_ist: str | None = None,
        symbol: str | None = None,
        accepted: bool | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        """Return signal observations joined with their latest forward tracking snapshot."""
        if not self.db_path.exists():
            return []
        clauses = []
        params: list[Any] = []
        if date_ist:
            clauses.append("s.observation_timestamp_ist LIKE ?")
            params.append(f"{date_ist}%")
        if symbol:
            clauses.append("s.symbol = ?")
            params.append(symbol.upper())
        if accepted is not None:
            clauses.append("s.accepted = ?")
            params.append(1 if accepted else 0)

        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        sql = f"""
            SELECT
                s.*,
                t.tracking_timestamp_ist AS latest_tracking_timestamp_ist,
                t.ltp AS latest_tracked_ltp,
                t.favorable_excursion AS mfe,
                t.adverse_excursion AS mae,
                t.target_touched AS target_touched,
                t.stop_loss_touched AS stop_loss_touched,
                t.time_elapsed_minutes AS time_elapsed_minutes,
                t.tracking_status AS tracking_status,
                t.hypothetical_net_pnl AS hypothetical_net_pnl,
                t.estimated_charges AS estimated_charges
            FROM signal_observations s
            LEFT JOIN signal_tracking t ON t.id = (
                SELECT t2.id FROM signal_tracking t2
                WHERE t2.signal_id = s.id
                ORDER BY t2.id DESC LIMIT 1
            )
            {where}
            ORDER BY s.id DESC
            LIMIT ?
        """
        params.append(max(1, min(int(limit), 1000)))
        conn = self._connect(read_only=True)
        try:
            rows = conn.execute(sql, params).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def query_events(self, limit: int = 100) -> list[dict[str, Any]]:
        """Return recent observer_events from signal_observer.db."""
        if not self.db_path.exists():
            return []
        conn = self._connect(read_only=True)
        try:
            rows = conn.execute(
                "SELECT * FROM observer_events ORDER BY id DESC LIMIT ?",
                (max(1, min(int(limit), 500)),),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def compute_metrics(self, date_ist: str | None = None) -> dict[str, Any]:
        """Compute summary metrics and rejection breakdown from research database."""
        target_date = date_ist or datetime.now(IST).strftime("%Y-%m-%d")
        empty = {
            "date_ist": target_date,
            "signals_detected_today": 0,
            "accepted_signals_today": 0,
            "rejected_signals_today": 0,
            "accepted_signals_total": 0,
            "active_signal_tracking": 0,
            "resolved_outcomes_total": 0,
            "target_hit_count": 0,
            "sl_hit_count": 0,
            "ambiguous_count": 0,
            "session_ended_count": 0,
            "target_hit_pct": 0.0,
            "sl_hit_pct": 0.0,
            "avg_mfe": 0.0,
            "avg_mae": 0.0,
            "net_hypothetical_pnl": 0.0,
            "estimated_total_charges": 0.0,
            "rejection_reasons": [],
        }
        if not self.db_path.exists():
            return empty

        conn = self._connect(read_only=True)
        try:
            day_rows = conn.execute(
                """
                SELECT accepted, rejection_reason
                FROM signal_observations
                WHERE observation_timestamp_ist LIKE ?
                """,
                (f"{target_date}%",),
            ).fetchall()

            signals_today = len(day_rows)
            accepted_today = sum(1 for r in day_rows if r["accepted"] == 1)
            rejected_today = signals_today - accepted_today

            reason_counts: dict[str, int] = {}
            for r in day_rows:
                if r["accepted"] == 0 and r["rejection_reason"]:
                    for part in str(r["rejection_reason"]).split("; "):
                        key = part.strip()
                        if key:
                            reason_counts[key] = reason_counts.get(key, 0) + 1

            rejection_reasons = [
                {"reason": k, "count": v}
                for k, v in sorted(reason_counts.items(), key=lambda item: (-item[1], item[0]))
            ][:20]

            track_rows = conn.execute(
                """
                SELECT
                    s.id AS signal_id,
                    t.tracking_status,
                    t.favorable_excursion,
                    t.adverse_excursion,
                    t.hypothetical_net_pnl,
                    t.estimated_charges
                FROM signal_observations s
                LEFT JOIN signal_tracking t ON t.id = (
                    SELECT t2.id FROM signal_tracking t2
                    WHERE t2.signal_id = s.id
                    ORDER BY t2.id DESC LIMIT 1
                )
                WHERE s.accepted = 1
                """
            ).fetchall()

            accepted_total = len(track_rows)
            active_count = 0
            target_hit = 0
            sl_hit = 0
            ambiguous = 0
            session_ended = 0
            mfes: list[float] = []
            maes: list[float] = []
            net_pnl_total = 0.0
            charges_total = 0.0

            for tr in track_rows:
                status = tr["tracking_status"] or "ACTIVE"
                if status == "ACTIVE":
                    active_count += 1
                elif status == "TARGET_HIT":
                    target_hit += 1
                elif status == "SL_HIT":
                    sl_hit += 1
                elif status == "AMBIGUOUS":
                    ambiguous += 1
                elif status == "SESSION_ENDED":
                    session_ended += 1

                if tr["favorable_excursion"] is not None:
                    mfes.append(float(tr["favorable_excursion"]))
                if tr["adverse_excursion"] is not None:
                    maes.append(float(tr["adverse_excursion"]))
                if tr["hypothetical_net_pnl"] is not None:
                    net_pnl_total += float(tr["hypothetical_net_pnl"])
                if tr["estimated_charges"] is not None:
                    charges_total += float(tr["estimated_charges"])

            resolved = target_hit + sl_hit + ambiguous + session_ended
            target_pct = round((target_hit / resolved) * 100.0, 2) if resolved > 0 else 0.0
            sl_pct = round((sl_hit / resolved) * 100.0, 2) if resolved > 0 else 0.0

            return {
                "date_ist": target_date,
                "signals_detected_today": signals_today,
                "accepted_signals_today": accepted_today,
                "rejected_signals_today": rejected_today,
                "accepted_signals_total": accepted_total,
                "active_signal_tracking": active_count,
                "resolved_outcomes_total": resolved,
                "target_hit_count": target_hit,
                "sl_hit_count": sl_hit,
                "ambiguous_count": ambiguous,
                "session_ended_count": session_ended,
                "target_hit_pct": target_pct,
                "sl_hit_pct": sl_pct,
                "avg_mfe": round(sum(mfes) / len(mfes), 4) if mfes else 0.0,
                "avg_mae": round(sum(maes) / len(maes), 4) if maes else 0.0,
                "net_hypothetical_pnl": round(net_pnl_total, 2),
                "estimated_total_charges": round(charges_total, 2),
                "rejection_reasons": rejection_reasons,
            }
        finally:
            conn.close()