"""Database storage retention and monitoring for LIVE market ticks.

Key Safeguards:
- Automatically deletes ONLY raw market_ticks older than retention cutoff (7 days).
- NEVER deletes paper trades, positions, accounts, candidates, or candles (live/historical).
- Executes in batches (default 5,000 rows) with pauses between batches to yield locks.
- Never blocks the LIVE WebSocket collector or paper trading engine.
- Safely checkpoints SQLite WAL if present.
- Records monitoring stats (sizes, tick counts, timestamps, cleanup history).
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from app.core.config import DATA_DIR

logger = logging.getLogger("retention")

DB_PATH = DATA_DIR / "algo_trading.db"
WAL_PATH = DATA_DIR / "algo_trading.db-wal"
SHM_PATH = DATA_DIR / "algo_trading.db-shm"
STATUS_FILE = DATA_DIR / "retention_status.json"

_cleanup_lock = threading.Lock()


def get_database_stats() -> dict[str, Any]:
    """Return database file sizes, tick counts, candle counts and retention metadata."""
    stats: dict[str, Any] = {
        "db_size_bytes": 0,
        "db_size_mb": 0.0,
        "wal_size_bytes": 0,
        "wal_size_mb": 0.0,
        "shm_size_bytes": 0,
        "raw_market_tick_count": 0,
        "oldest_tick_timestamp": None,
        "newest_tick_timestamp": None,
        "candle_count": 0,
        "live_candle_count": 0,
        "historical_candle_count": 0,
        "paper_trade_count": 0,
        "open_position_count": 0,
        "last_cleanup": None,
        "retention_policy_days": 7,
        "error": None,
    }

    try:
        if DB_PATH.exists():
            size = DB_PATH.stat().st_size
            stats["db_size_bytes"] = size
            stats["db_size_mb"] = round(size / (1024 * 1024), 2)

        if WAL_PATH.exists():
            wal_size = WAL_PATH.stat().st_size
            stats["wal_size_bytes"] = wal_size
            stats["wal_size_mb"] = round(wal_size / (1024 * 1024), 2)

        if SHM_PATH.exists():
            stats["shm_size_bytes"] = SHM_PATH.stat().st_size

        if STATUS_FILE.exists():
            try:
                stats["last_cleanup"] = json.loads(STATUS_FILE.read_text(encoding="utf-8"))
            except Exception as e:
                logger.warning(f"Failed to read retention status file: {e}")

        if DB_PATH.exists():
            # Use read-only URI connection with short timeout to avoid locking
            conn = sqlite3.connect(f"file:{DB_PATH.as_posix()}?mode=ro", uri=True, timeout=10.0)
            try:
                cur = conn.cursor()
                # Ticks
                cur.execute("SELECT count(*), min(received_at), max(received_at) FROM market_ticks")
                t_row = cur.fetchone()
                if t_row:
                    stats["raw_market_tick_count"] = t_row[0] or 0
                    stats["oldest_tick_timestamp"] = str(t_row[1]) if t_row[1] else None
                    stats["newest_tick_timestamp"] = str(t_row[2]) if t_row[2] else None

                # Candles
                cur.execute("SELECT count(*) FROM candles")
                stats["candle_count"] = cur.fetchone()[0] or 0

                cur.execute("SELECT count(*) FROM candles WHERE source = 'live'")
                stats["live_candle_count"] = cur.fetchone()[0] or 0

                cur.execute("SELECT count(*) FROM candles WHERE source = 'historical'")
                stats["historical_candle_count"] = cur.fetchone()[0] or 0

                # Paper trades & open positions
                cur.execute("SELECT count(*) FROM paper_trades")
                stats["paper_trade_count"] = cur.fetchone()[0] or 0

                cur.execute("SELECT count(*) FROM paper_positions WHERE quantity > 0")
                stats["open_position_count"] = cur.fetchone()[0] or 0
            finally:
                conn.close()

    except Exception as exc:
        logger.error(f"Error gathering database stats: {exc}")
        stats["error"] = str(exc)

    return stats


def cleanup_market_ticks(
    retention_days: int = 7,
    batch_size: int = 5000,
    sleep_between_batches: float = 0.05,
) -> dict[str, Any]:
    """Safely delete raw market ticks older than retention_days using batched deletion.
    
    Guarantees:
    - Never deletes paper trades, accounts, positions, candidates or candles.
    - Yields database lock between batches so LIVE collector ticks can proceed without blocking.
    - Checkpoints WAL if present.
    - Logs results and updates retention_status.json.
    """
    if not _cleanup_lock.acquire(blocking=False):
        return {
            "status": "BUSY",
            "message": "A retention cleanup job is already currently running.",
            "deleted_rows": 0,
        }

    t0 = time.time()
    cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=retention_days)
    cutoff_str = cutoff.strftime("%Y-%m-%d %H:%M:%S")

    result: dict[str, Any] = {
        "status": "PENDING",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "retention_days": retention_days,
        "cutoff_utc": cutoff_str,
        "deleted_rows": 0,
        "initial_ticks": 0,
        "remaining_ticks": 0,
        "duration_seconds": 0.0,
        "db_size_before_mb": 0.0,
        "db_size_after_mb": 0.0,
        "wal_checkpoint": False,
        "error": None,
    }

    try:
        if not DB_PATH.exists():
            result["status"] = "SKIPPED"
            result["message"] = "Database file does not exist."
            return result

        result["db_size_before_mb"] = round(DB_PATH.stat().st_size / (1024 * 1024), 2)

        # Connect with 30s timeout
        conn = sqlite3.connect(DB_PATH.as_posix(), timeout=30.0)
        conn.isolation_level = None  # Autocommit control
        cur = conn.cursor()

        try:
            # Check initial tick count
            cur.execute("SELECT count(*) FROM market_ticks")
            result["initial_ticks"] = cur.fetchone()[0] or 0

            # Count rows eligible for deletion
            cur.execute("SELECT count(*) FROM market_ticks WHERE received_at < ?", (cutoff_str,))
            eligible_count = cur.fetchone()[0] or 0

            logger.info(
                f"[Retention] Found {eligible_count:,} market ticks older than {cutoff_str} "
                f"(retention={retention_days} days). Starting batched deletion..."
            )

            deleted_total = 0
            if eligible_count > 0:
                while True:
                    # Fetch batch of primary keys to delete
                    cur.execute(
                        "SELECT id FROM market_ticks WHERE received_at < ? ORDER BY id ASC LIMIT ?",
                        (cutoff_str, batch_size),
                    )
                    rows = cur.fetchall()
                    if not rows:
                        break

                    ids = [r[0] for r in rows]
                    min_id, max_id = ids[0], ids[-1]

                    # Execute delete transaction for this batch
                    cur.execute("BEGIN IMMEDIATE")
                    cur.execute(
                        "DELETE FROM market_ticks WHERE id >= ? AND id <= ? AND received_at < ?",
                        (min_id, max_id, cutoff_str),
                    )
                    cur.execute("COMMIT")

                    batch_deleted = len(ids)
                    deleted_total += batch_deleted

                    # Short pause between batches to allow any waiting LIVE tick collector thread to insert
                    if sleep_between_batches > 0:
                        time.sleep(sleep_between_batches)

            result["deleted_rows"] = deleted_total

            # Safe WAL checkpoint if applicable
            try:
                cur.execute("PRAGMA journal_mode")
                mode = (cur.fetchone()[0] or "").lower()
                if mode == "wal":
                    cur.execute("PRAGMA wal_checkpoint(PASSIVE)")
                    result["wal_checkpoint"] = True
            except Exception as wal_err:
                logger.warning(f"[Retention] WAL checkpoint passive warning: {wal_err}")

            # Check remaining tick count
            cur.execute("SELECT count(*) FROM market_ticks")
            result["remaining_ticks"] = cur.fetchone()[0] or 0

        finally:
            conn.close()

        result["duration_seconds"] = round(time.time() - t0, 2)
        if DB_PATH.exists():
            result["db_size_after_mb"] = round(DB_PATH.stat().st_size / (1024 * 1024), 2)

        result["status"] = "SUCCESS"
        logger.info(
            f"[Retention] Successfully cleaned up {deleted_total:,} old market ticks in "
            f"{result['duration_seconds']}s. Remaining ticks: {result['remaining_ticks']:,}."
        )

        # Persist status to file
        try:
            STATUS_FILE.write_text(json.dumps(result, indent=2), encoding="utf-8")
        except Exception as file_err:
            logger.warning(f"[Retention] Failed to write status file: {file_err}")

        # Record system event
        try:
            from app.core.models import SystemEvent
            from app.core.database import SessionLocal
            with SessionLocal() as db:
                event = SystemEvent(
                    level="INFO",
                    source="retention",
                    message=(
                        f"Deleted {deleted_total:,} market ticks older than {retention_days}d "
                        f"in {result['duration_seconds']}s. Remaining ticks: {result['remaining_ticks']:,}."
                    ),
                    created_at=datetime.now(timezone.utc).replace(tzinfo=None),
                )
                db.add(event)
                db.commit()
        except Exception:
            pass

    except Exception as exc:
        result["status"] = "ERROR"
        result["error"] = str(exc)
        result["duration_seconds"] = round(time.time() - t0, 2)
        logger.error(f"[Retention] Cleanup failed: {exc}", exc_info=True)
        try:
            STATUS_FILE.write_text(json.dumps(result, indent=2), encoding="utf-8")
        except Exception:
            pass
    finally:
        _cleanup_lock.release()

    return result


class DailyRetentionScheduler:
    """Daemon thread that executes automatic retention cleanup once daily."""

    def __init__(self, interval_hours: float = 24.0, retention_days: int = 7):
        self.interval_seconds = interval_hours * 3600
        self.retention_days = retention_days
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_loop, name="retention-scheduler", daemon=True)
        self._thread.start()
        logger.info("[Retention] Daily retention scheduler started (interval=24h, retention=7d).")

    def stop(self):
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=5.0)
            self._thread = None
        logger.info("[Retention] Daily retention scheduler stopped.")

    def _should_run_now(self) -> bool:
        if not STATUS_FILE.exists():
            return True
        try:
            data = json.loads(STATUS_FILE.read_text(encoding="utf-8"))
            ts_str = data.get("timestamp")
            if not ts_str:
                return True
            last_run = datetime.fromisoformat(ts_str)
            now = datetime.now(timezone.utc)
            # If last run was more than 23 hours ago, run
            return (now - last_run).total_seconds() >= (self.interval_seconds - 3600)
        except Exception:
            return True

    def _run_loop(self):
        # Wait 60 seconds after startup before checking
        if self._stop_event.wait(60):
            return

        while not self._stop_event.is_set():
            try:
                if self._should_run_now():
                    logger.info("[Retention] Running scheduled daily tick cleanup...")
                    cleanup_market_ticks(retention_days=self.retention_days)
            except Exception as exc:
                logger.error(f"[Retention] Scheduler exception: {exc}")

            # Check every 30 minutes
            if self._stop_event.wait(1800):
                break


_scheduler_instance: DailyRetentionScheduler | None = None


def get_retention_scheduler() -> DailyRetentionScheduler:
    global _scheduler_instance
    if _scheduler_instance is None:
        _scheduler_instance = DailyRetentionScheduler(interval_hours=24.0, retention_days=7)
    return _scheduler_instance
