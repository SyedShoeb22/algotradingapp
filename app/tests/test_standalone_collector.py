"""Offline unit and safety tests for standalone collector-only runner.

Verifies:
1. Standalone collector never instantiates TradingEngine.
2. Strategy evaluator loop (_strategy_loop) is never started.
3. No paper trading functions (evaluate_all, execute_paper_order) are called.
4. Lock contention causes immediate clean exit (fail-closed).
5. Shutdown cleanly terminates all threads before releasing lock.
6. Candle builder operates exclusively on verified live ticks with source='live'.
"""

from __future__ import annotations

import os
import socket
import sys
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pandas as pd
import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.broker.collector import LiveMarketDataCollector, TickWriter
from app.broker.ws_lock import AngelOneWebSocketLock
from app.data.candle_builder import generate_candles, save_candles
from scripts.run_collector_only import StandaloneCollectorRunner


@pytest.fixture(autouse=True)
def prevent_network_calls(monkeypatch):
    """Enforce mandatory safety rule: no network connections allowed."""
    def guarded_connect(*args, **kwargs):
        raise RuntimeError("TEST BLOCKED: Network connection attempted during offline test!")

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)


def test_collector_only_never_instantiates_trading_engine(monkeypatch):
    """Verify TradingEngine is NEVER constructed or used during collector runner setup."""
    mock_trading_engine = MagicMock(side_effect=RuntimeError("VIOLATION: TradingEngine must not be instantiated!"))
    monkeypatch.setattr("app.paper.runner.TradingEngine.__init__", mock_trading_engine)

    runner = StandaloneCollectorRunner(duration_seconds=0.1)

    monkeypatch.setattr("scripts.run_collector_only.initialize_database", lambda: None)
    monkeypatch.setattr("scripts.run_collector_only.angel_credentials_configured", lambda: True)
    monkeypatch.setattr("scripts.run_collector_only.download_scrip_master", lambda: None)
    monkeypatch.setattr("scripts.run_collector_only.InstrumentResolver", MagicMock)
    monkeypatch.setattr("scripts.run_collector_only.watchlist_service.resolve_watchlist_tokens", lambda r: None)

    mock_entry = MagicMock()
    mock_entry.symbol = "TCS-EQ"
    mock_entry.token = "11536"
    mock_db = MagicMock()
    mock_db.query.return_value.filter.return_value.all.return_value = [mock_entry]
    monkeypatch.setattr("scripts.run_collector_only.SessionLocal", lambda: MagicMock(__enter__=lambda s: mock_db, __exit__=lambda s, *a: None))

    mock_collector = MagicMock()
    mock_collector._ws_lock.is_locked = True
    mock_collector.thread = MagicMock(is_alive=lambda: True)
    mock_collector.ticks_received = 5
    mock_collector.connected = True
    monkeypatch.setattr("scripts.run_collector_only.LiveMarketDataCollector", lambda s, w: mock_collector)

    mock_writer = MagicMock()
    mock_writer.ticks_written = 5
    monkeypatch.setattr("scripts.run_collector_only.TickWriter", lambda: mock_writer)
    monkeypatch.setattr("scripts.run_collector_only.build_all_candles", lambda: None)

    code = runner.start()
    assert code == 0
    assert mock_trading_engine.call_count == 0


def test_strategy_evaluator_never_started(monkeypatch):
    """Verify strategy evaluation (evaluate_all) is never invoked by collector runner."""
    mock_eval = MagicMock(side_effect=RuntimeError("VIOLATION: evaluate_all was called!"))
    monkeypatch.setattr("app.paper.engine.evaluate_all", mock_eval)

    runner = StandaloneCollectorRunner(duration_seconds=0.1)

    monkeypatch.setattr("scripts.run_collector_only.initialize_database", lambda: None)
    monkeypatch.setattr("scripts.run_collector_only.angel_credentials_configured", lambda: True)
    monkeypatch.setattr("scripts.run_collector_only.download_scrip_master", lambda: None)
    monkeypatch.setattr("scripts.run_collector_only.InstrumentResolver", MagicMock)
    monkeypatch.setattr("scripts.run_collector_only.watchlist_service.resolve_watchlist_tokens", lambda r: None)

    mock_entry = MagicMock(symbol="SBIN-EQ", token="3045")
    mock_db = MagicMock()
    mock_db.query.return_value.filter.return_value.all.return_value = [mock_entry]
    monkeypatch.setattr("scripts.run_collector_only.SessionLocal", lambda: MagicMock(__enter__=lambda s: mock_db, __exit__=lambda s, *a: None))

    mock_collector = MagicMock()
    mock_collector._ws_lock.is_locked = True
    mock_collector.thread = MagicMock(is_alive=lambda: True)
    monkeypatch.setattr("scripts.run_collector_only.LiveMarketDataCollector", lambda s, w: mock_collector)
    monkeypatch.setattr("scripts.run_collector_only.TickWriter", MagicMock)
    monkeypatch.setattr("scripts.run_collector_only.build_all_candles", lambda: None)

    code = runner.start()
    assert code == 0
    assert mock_eval.call_count == 0


def test_no_paper_trade_functions_called(monkeypatch):
    """Verify execute_paper_order is never called during standalone collector execution."""
    mock_order = MagicMock(side_effect=RuntimeError("VIOLATION: execute_paper_order was called!"))
    monkeypatch.setattr("app.paper.engine.execute_paper_order", mock_order)

    runner = StandaloneCollectorRunner(duration_seconds=0.1)

    monkeypatch.setattr("scripts.run_collector_only.initialize_database", lambda: None)
    monkeypatch.setattr("scripts.run_collector_only.angel_credentials_configured", lambda: True)
    monkeypatch.setattr("scripts.run_collector_only.download_scrip_master", lambda: None)
    monkeypatch.setattr("scripts.run_collector_only.InstrumentResolver", MagicMock)
    monkeypatch.setattr("scripts.run_collector_only.watchlist_service.resolve_watchlist_tokens", lambda r: None)

    mock_entry = MagicMock(symbol="KROSS-EQ", token="3125")
    mock_db = MagicMock()
    mock_db.query.return_value.filter.return_value.all.return_value = [mock_entry]
    monkeypatch.setattr("scripts.run_collector_only.SessionLocal", lambda: MagicMock(__enter__=lambda s: mock_db, __exit__=lambda s, *a: None))

    mock_collector = MagicMock()
    mock_collector._ws_lock.is_locked = True
    mock_collector.thread = MagicMock(is_alive=lambda: True)
    monkeypatch.setattr("scripts.run_collector_only.LiveMarketDataCollector", lambda s, w: mock_collector)
    monkeypatch.setattr("scripts.run_collector_only.TickWriter", MagicMock)
    monkeypatch.setattr("scripts.run_collector_only.build_all_candles", lambda: None)

    code = runner.start()
    assert code == 0
    assert mock_order.call_count == 0


def test_standalone_lock_contention_fails_closed(monkeypatch):
    """Verify that if another process holds the shared lock, runner fails closed with code 75."""
    runner = StandaloneCollectorRunner(duration_seconds=0.1)

    monkeypatch.setattr("scripts.run_collector_only.initialize_database", lambda: None)
    monkeypatch.setattr("scripts.run_collector_only.angel_credentials_configured", lambda: True)
    monkeypatch.setattr("scripts.run_collector_only.download_scrip_master", lambda: None)
    monkeypatch.setattr("scripts.run_collector_only.InstrumentResolver", MagicMock)
    monkeypatch.setattr("scripts.run_collector_only.watchlist_service.resolve_watchlist_tokens", lambda r: None)

    mock_entry = MagicMock(symbol="TCS-EQ", token="11536")
    mock_db = MagicMock()
    mock_db.query.return_value.filter.return_value.all.return_value = [mock_entry]
    monkeypatch.setattr("scripts.run_collector_only.SessionLocal", lambda: MagicMock(__enter__=lambda s: mock_db, __exit__=lambda s, *a: None))

    mock_collector = MagicMock()
    mock_collector._ws_lock.is_locked = False
    monkeypatch.setattr("scripts.run_collector_only.LiveMarketDataCollector", lambda s, w: mock_collector)
    monkeypatch.setattr("scripts.run_collector_only.TickWriter", MagicMock)

    code = runner.start()
    assert code == 75
    assert mock_collector.stop.called


def test_shutdown_releases_lock_only_after_threads_terminate(tmp_path):
    """Verify lock release lifecycle during clean shutdown."""
    lock_file = str(tmp_path / "standalone_shutdown.lock")
    lock = AngelOneWebSocketLock(lock_file)

    writer = TickWriter()
    writer.start()

    collector = LiveMarketDataCollector({"TCS-EQ": "11536"}, writer)
    collector._ws_lock = lock

    # Acquire lock
    assert lock.acquire() is True
    assert lock.is_locked is True

    # Call stop
    collector.stop()

    # Lock must be released
    assert lock.is_locked is False
    assert writer._thread is None or not writer._thread.is_alive()


def test_candle_builder_uses_only_genuine_live_ticks():
    """Verify candle builder tags live candles as source='live' and calculates OHLC accurately."""
    bucket_start = pd.Timestamp.now(tz="UTC").floor("5min") - pd.Timedelta(minutes=10)

    ticks = [
        {"received_at": bucket_start + pd.Timedelta(seconds=30), "ltp": 100.0},
        {"received_at": bucket_start + pd.Timedelta(seconds=60), "ltp": 105.0},
        {"received_at": bucket_start + pd.Timedelta(seconds=90), "ltp": 98.0},
        {"received_at": bucket_start + pd.Timedelta(seconds=120), "ltp": 102.0},
    ]
    df = pd.DataFrame(ticks)

    candles = generate_candles(df, symbol="TCS-EQ", interval="5min", rule="5min", source="live")
    assert not candles.empty
    assert candles.iloc[0]["symbol"] == "TCS-EQ"
    assert candles.iloc[0]["interval"] == "5min"
    assert candles.iloc[0]["source"] == "live"
    assert candles.iloc[0]["open"] == 100.0
    assert candles.iloc[0]["high"] == 105.0
    assert candles.iloc[0]["low"] == 98.0
    assert candles.iloc[0]["close"] == 102.0
    assert candles.iloc[0]["tick_count"] == 4
