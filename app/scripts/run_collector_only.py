"""Standalone collector-only runner.

Collects genuine live market data from Angel One WebSocket and builds 5-minute
candles. Completely isolated from the trading engine:
* TradingEngine is NEVER instantiated.
* _strategy_loop is NEVER spawned.
* evaluate_all() is NEVER called.
* Zero paper or live orders can be executed.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import signal
import sys
import threading
import time
from datetime import datetime, timezone

# Ensure project root is on sys.path when executed directly
_project_root = str(Path(__file__).resolve().parent.parent)
if _project_root not in sys.path:
    sys.path.insert(0, _project_root)

from app.broker.collector import LiveMarketDataCollector, TickWriter
from app.broker.instruments import InstrumentResolver, download_scrip_master
from app.core import watchlist as watchlist_service
from app.core.config import (
    BUILDER_LOOP_SECONDS,
    angel_credentials_configured,
)
from app.core.database import SessionLocal, initialize_database
from app.core.events import log_event
from app.core.models import Candle, MarketTick, WatchlistSymbol
from app.data.candle_builder import build_all_candles


class StandaloneCollectorRunner:
    """Manages the standalone lifecycle of LiveMarketDataCollector + candle builder."""

    def __init__(
        self,
        duration_seconds: float | None = None,
        use_candidates: bool = False,
    ):
        self.duration_seconds = duration_seconds
        self.use_candidates = use_candidates
        self.stop_event = threading.Event()
        self.tick_writer: TickWriter | None = None
        self.collector: LiveMarketDataCollector | None = None
        self._builder_thread: threading.Thread | None = None
        self.started_at: float | None = None
        self.exit_code = 0

    def start(self) -> int:
        """Start collector and candle builder. Blocks until stopped or duration expires."""
        initialize_database()

        if not angel_credentials_configured():
            log_event(
                "CRITICAL", "collector-runner",
                "Angel One credentials missing or incomplete in .env. Aborting."
            )
            print("[ERROR] Angel One credentials missing in .env.")
            return 1

        if self.use_candidates:
            print("[INIT] Loading approved CANDIDATE universe (isolated from DB watchlist)...")
            from app.core.candidates import get_candidate_tokens
            symbol_map = get_candidate_tokens()
            print(f"[INIT] Candidate universe loaded with {len(symbol_map)} symbols: {list(symbol_map.keys())}")
        else:
            print("[INIT] Resolving watchlist instrument tokens...")
            try:
                download_scrip_master()
                resolver = InstrumentResolver()
                watchlist_service.resolve_watchlist_tokens(resolver)
            except Exception as error:
                log_event("WARN", "collector-runner", f"Token resolution warning: {error}")
                print(f"[WARN] Token resolution warning: {error}")

            with SessionLocal() as db:
                entries = (
                    db.query(WatchlistSymbol)
                    .filter(
                        WatchlistSymbol.enabled == 1,
                        WatchlistSymbol.token.isnot(None),
                    )
                    .all()
                )
                # Only track valid numeric broker tokens (filter out SIM-* tokens)
                symbol_map = {
                    e.symbol: str(e.token)
                    for e in entries
                    if e.token and not str(e.token).startswith("SIM-")
                }

        if not symbol_map:
            log_event(
                "CRITICAL", "collector-runner",
                "No valid broker tokens found in watchlist. Aborting."
            )
            print("[ERROR] No valid broker tokens in watchlist. Run instruments resolution first.")
            return 1

        if not self.use_candidates:
            print(f"[INIT] Watchlist configured with {len(symbol_map)} symbols: {list(symbol_map.keys())}")

        self.tick_writer = TickWriter()
        self.tick_writer.start()

        self.collector = LiveMarketDataCollector(symbol_map, self.tick_writer)
        print("[INIT] Acquiring shared WebSocket lock and starting collector...")
        self.collector.start()

        # Give the collector a moment to acquire the lock and initiate connection
        time.sleep(1.0)
        if not self.collector._ws_lock.is_locked:
            print("[ABORT] Could not acquire shared WebSocket lock (another collector active). Halting.")
            self.stop()
            return 75

        self.started_at = time.time()
        log_event("INFO", "collector-runner", "Standalone live collector started (NO TRADING ENGINE)")

        # Start isolated candle builder loop
        self._builder_thread = threading.Thread(
            target=self._builder_loop, name="standalone-candle-builder", daemon=True
        )
        self._builder_thread.start()

        mode_label = "CANDIDATE UNIVERSE (12 STOCKS)" if self.use_candidates else "WATCHLIST"
        print("=" * 65)
        print(f"STANDALONE COLLECTOR RUNNING (LIVE DATA ONLY - NO TRADING)")
        print(f"Target Feed: {mode_label}")
        print(f"Subscribed: {', '.join(symbol_map.keys())}")
        print("Real order execution: DISABLED | Paper trading: DISABLED")
        print("Press Ctrl+C to stop cleanly.")
        print("=" * 65)

        return self._monitor_loop()

    def _builder_loop(self):
        candidate_symbols = None
        if self.use_candidates:
            from app.core.candidates import APPROVED_CANDIDATE_UNIVERSE
            candidate_symbols = [
                (sym, str(info["token"]), str(info["exchange"]))
                for sym, info in APPROVED_CANDIDATE_UNIVERSE.items()
            ]

        while not self.stop_event.is_set():
            try:
                build_all_candles(symbols=candidate_symbols)
            except Exception as error:
                log_event("ERROR", "builder", f"Build cycle error: {error}")
            self.stop_event.wait(BUILDER_LOOP_SECONDS)

    def _monitor_loop(self) -> int:
        """Monitor feed health and log periodic status."""
        last_log = time.monotonic()
        while not self.stop_event.is_set():
            if self.duration_seconds and (time.time() - self.started_at) >= self.duration_seconds:
                print(f"\n[INFO] Target duration of {self.duration_seconds}s reached. Initiating shutdown...")
                break

            # Watchdog check: if collector thread dies, fail closed
            if self.collector and self.collector.thread and not self.collector.thread.is_alive():
                log_event("CRITICAL", "collector-runner", "Collector thread stopped unexpectedly.")
                print("\n[CRITICAL] Collector thread terminated. Shutting down.")
                self.exit_code = 1
                break

            if time.monotonic() - last_log >= 10.0:
                last_log = time.monotonic()
                elapsed = round(time.time() - self.started_at, 1)
                ticks_rec = self.collector.ticks_received if self.collector else 0
                ticks_wri = self.tick_writer.ticks_written if self.tick_writer else 0
                conn = self.collector.connected if self.collector else False
                print(
                    f"[{time.strftime('%H:%M:%S')}] Elapsed: {elapsed}s | "
                    f"Connected: {conn} | Ticks Recv: {ticks_rec} | Ticks Saved: {ticks_wri}"
                )

            self.stop_event.wait(1.0)

        self.stop()
        return self.exit_code

    def stop(self):
        """Clean shutdown of all threads and release of shared lock."""
        if self.stop_event.is_set():
            return
        print("\n[SHUTDOWN] Stopping standalone collector runner...")
        self.stop_event.set()

        if self.collector:
            try:
                self.collector.stop()
            except Exception as error:
                print(f"[WARN] Collector stop error: {error}")

        if self._builder_thread and self._builder_thread.is_alive():
            self._builder_thread.join(timeout=10)

        log_event("INFO", "collector-runner", "Standalone collector runner stopped cleanly.")
        print("[SHUTDOWN] Stopped. Shared lock released.")


def run_collector(
    duration: float | None = None,
    use_candidates: bool = False,
) -> int:
    runner = StandaloneCollectorRunner(
        duration_seconds=duration,
        use_candidates=use_candidates,
    )

    def _signal_handler(signum, frame):
        print(f"\n[SIGNAL] Received signal {signum}. Triggering clean stop...")
        runner.stop_event.set()

    signal.signal(signal.SIGINT, _signal_handler)
    signal.signal(signal.SIGTERM, _signal_handler)

    return runner.start()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Run standalone market data collector and candle builder (NO TRADING)"
    )
    parser.add_argument(
        "--duration", "-d", type=float, default=None,
        help="Run duration in seconds before automatic clean shutdown"
    )
    parser.add_argument(
        "--candidates", action="store_true", default=False,
        help="Collect live market data for the 12 approved candidate stocks (isolated from DB watchlist)"
    )
    args = parser.parse_args()
    sys.exit(run_collector(duration=args.duration, use_candidates=args.candidates))
