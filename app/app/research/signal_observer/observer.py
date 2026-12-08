"""Standalone, isolated LIVE signal observer loop and CLI entry point.

Safety guarantees:
- Never activates or interacts with IntradayPaperEngine.
- Never opens a WebSocket or touches angel_one_ws.lock.
- Never writes to algo_trading.db or invokes broker order methods.
- Remains disabled unless explicitly started by an authorized operator.
"""

from __future__ import annotations

import argparse
import os
import signal
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.research.signal_observer.config import (
    IST,
    OBSERVER_PID_PATH,
    POLL_INTERVAL_SECONDS,
)
from app.research.signal_observer.market_data import (
    MarketDataProvider,
    ReadOnlySqliteFeedProvider,
)
from app.research.signal_observer.models import SignalEvaluationResult
from app.research.signal_observer.signal_evaluator import evaluate_symbol_signal
from app.research.signal_observer.storage import ObserverStorage, now_ist_iso
from app.research.signal_observer.tracking import ForwardSignalTracker


class SignalObserver:
    """Orchestrates read-only signal observation and forward price tracking."""

    def __init__(
        self,
        provider: MarketDataProvider | None = None,
        storage: ObserverStorage | None = None,
        pid_path: Path | str = OBSERVER_PID_PATH,
    ):
        self.provider = provider or ReadOnlySqliteFeedProvider()
        self.storage = storage or ObserverStorage()
        self.pid_path = Path(pid_path)
        self.tracker = ForwardSignalTracker(self.storage)
        self._stop_event = threading.Event()
        self._initialized = False

    def initialize(self) -> None:
        self.storage.initialize()
        recovered = self.tracker.recover_from_storage()
        if recovered > 0:
            self.storage.log_event(
                "OBSERVER_RECOVERY",
                f"Recovered {recovered} active signal(s) for forward tracking.",
                severity="INFO",
            )
        self._initialized = True

    def evaluate_symbol(
        self,
        symbol: str,
        now_utc: datetime | None = None,
    ) -> SignalEvaluationResult:
        """Evaluate a specific symbol (approved or unapproved) and record cleanly."""
        if not self._initialized:
            self.initialize()
        ref_utc = now_utc or datetime.now(timezone.utc).replace(tzinfo=None)
        universe = self.provider.get_approved_universe()
        feed_health = self.provider.get_feed_health(now_utc=ref_utc)
        candidate = universe.get(symbol)
        result = evaluate_symbol_signal(symbol, candidate, feed_health, self.provider, now_utc=ref_utc)
        sig_id, inserted = self.storage.record_observation(result)
        if inserted and sig_id is not None and result.accepted:
            self.tracker.register_signal(
                sig_id,
                {
                    "symbol": result.symbol,
                    "observation_timestamp_ist": result.observation_timestamp_ist,
                    "proposed_entry": result.proposed_entry,
                    "proposed_stop_loss": result.proposed_stop_loss,
                    "proposed_target": result.proposed_target,
                    "proposed_quantity": result.proposed_quantity,
                },
            )
            self.storage.log_event(
                "SIGNAL_ACCEPTED",
                f"Accepted BUY observation #{sig_id} for {result.symbol} @ Rs {result.proposed_entry:.2f} (SL={result.proposed_stop_loss:.2f}, Target={result.proposed_target:.2f}).",
                severity="INFO",
                symbol=result.symbol,
                timestamp_ist=result.observation_timestamp_ist,
            )
        return result

    def run_once(self, now_utc: datetime | None = None) -> dict[str, Any]:
        """Run one isolated read-only observation + forward tracking cycle."""
        ref_utc = now_utc or datetime.now(timezone.utc).replace(tzinfo=None)
        if ref_utc.tzinfo is not None:
            ref_utc = ref_utc.astimezone(timezone.utc).replace(tzinfo=None)

        try:
            if not self._initialized:
                self.initialize()

            universe = self.provider.get_approved_universe()
            monitored = {sym: info for sym, info in universe.items() if info.eligible}
            feed_health = self.provider.get_feed_health(now_utc=ref_utc)

            new_accepted = 0
            new_rejected = 0
            duplicates = 0

            for sym, candidate in monitored.items():
                res = evaluate_symbol_signal(sym, candidate, feed_health, self.provider, now_utc=ref_utc)
                sig_id, inserted = self.storage.record_observation(res)
                if not inserted:
                    duplicates += 1
                    continue
                if res.accepted and sig_id is not None:
                    new_accepted += 1
                    self.tracker.register_signal(
                        sig_id,
                        {
                            "symbol": res.symbol,
                            "observation_timestamp_ist": res.observation_timestamp_ist,
                            "proposed_entry": res.proposed_entry,
                            "proposed_stop_loss": res.proposed_stop_loss,
                            "proposed_target": res.proposed_target,
                            "proposed_quantity": res.proposed_quantity,
                        },
                    )
                    self.storage.log_event(
                        "SIGNAL_ACCEPTED",
                        f"Accepted BUY observation #{sig_id} for {res.symbol} @ Rs {res.proposed_entry:.2f} (SL={res.proposed_stop_loss:.2f}, Target={res.proposed_target:.2f}).",
                        severity="INFO",
                        symbol=res.symbol,
                        timestamp_ist=res.observation_timestamp_ist,
                    )
                else:
                    new_rejected += 1

            tracking_updates = self.tracker.update_all(self.provider, feed_health, now_utc=ref_utc)

            poll_ist = ref_utc.replace(tzinfo=timezone.utc).astimezone(IST).isoformat()
            self.storage.set_state(
                {
                    "last_heartbeat_ist": poll_ist,
                    "last_poll_ist": poll_ist,
                    "feed_connected": "1" if feed_health.feed_connected else "0",
                    "feed_reason": feed_health.reason,
                    "approved_symbols_monitored": str(len(monitored)),
                    "last_error": "",
                }
            )
            return {
                "timestamp_ist": poll_ist,
                "feed_connected": feed_health.feed_connected,
                "monitored_symbols": len(monitored),
                "new_accepted": new_accepted,
                "new_rejected": new_rejected,
                "duplicates_skipped": duplicates,
                "tracking_updates": len(tracking_updates),
            }
        except Exception as exc:
            try:
                self.storage.log_event("OBSERVER_ERROR", f"Observer cycle isolated error: {exc}", severity="ERROR")
                self.storage.set_state({"last_error": str(exc), "last_heartbeat_ist": now_ist_iso()})
            except Exception:
                pass
            return {
                "timestamp_ist": now_ist_iso(),
                "error": str(exc),
                "new_accepted": 0,
                "new_rejected": 0,
                "tracking_updates": 0,
            }

    def request_stop(self) -> None:
        self._stop_event.set()

    def _write_pid_file(self) -> None:
        self.pid_path.parent.mkdir(parents=True, exist_ok=True)
        self.pid_path.write_text(f"{os.getpid()}\n", encoding="utf-8")

    def _remove_pid_file(self) -> None:
        try:
            if self.pid_path.exists() and self.pid_path.read_text(encoding="utf-8").strip() == str(os.getpid()):
                self.pid_path.unlink()
        except Exception:
            pass

    def run_forever(self, poll_seconds: float = POLL_INTERVAL_SECONDS) -> None:
        self.initialize()
        self._write_pid_file()
        self.storage.set_state({"status": "RUNNING", "pid": str(os.getpid()), "started_at_ist": now_ist_iso()})
        self.storage.log_event("OBSERVER_STARTED", f"Isolated LIVE signal observer started (PID={os.getpid()}).")
        try:
            while not self._stop_event.is_set():
                self.run_once()
                self._stop_event.wait(timeout=poll_seconds)
        finally:
            self.storage.set_state({"status": "STOPPED", "pid": "", "stopped_at_ist": now_ist_iso()})
            self.storage.log_event("OBSERVER_STOPPED", f"Isolated LIVE signal observer stopped cleanly (PID={os.getpid()}).")
            self._remove_pid_file()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Isolated read-only LIVE signal observer (research only).")
    parser.add_argument("--once", action="store_true", help="Run one observation cycle and exit.")
    parser.add_argument("--poll-seconds", type=float, default=POLL_INTERVAL_SECONDS)
    args = parser.parse_args(argv)

    obs = SignalObserver()

    def _handle_sig(_signum, _frame):
        obs.request_stop()

    signal.signal(signal.SIGINT, _handle_sig)
    signal.signal(signal.SIGTERM, _handle_sig)

    if args.once:
        res = obs.run_once()
        print(res)
        return 0

    obs.run_forever(poll_seconds=args.poll_seconds)
    return 0


if __name__ == "__main__":
    sys.exit(main())
