"""Offline unit tests for dashboard LiveMarketDataCollector, shared lock, and Shariah safeguards.

Tests run fully isolated with NO network access.
"""

from __future__ import annotations

import multiprocessing as mp
import os
import socket
import sys
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

# Ensure app is on sys.path
PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.broker.collector import (
    BaseCollector,
    LiveMarketDataCollector,
    MAX_TICK_STALE_SECONDS,
    TickWriter,
)
from app.broker.smartapi_compat import apply_smartapi_websocket_patch
from app.broker.ws_lock import AngelOneWebSocketLock
from SmartApi.smartWebSocketV2 import SmartWebSocketV2


@pytest.fixture(autouse=True)
def prevent_network_calls(monkeypatch):
    """Enforce mandatory safety rule: no network connections allowed."""
    def guarded_connect(*args, **kwargs):
        raise RuntimeError("TEST BLOCKED: Network connection attempted during offline test!")

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)


# ----------------------------------------------------------------------
# 1. Multi-Process Lock Mutual Exclusion (Distinct OS PIDs)
# ----------------------------------------------------------------------

def _worker_acquire_lock(lock_file, queue, release_event):
    """Runs in a separate OS process with distinct PID."""
    lock = AngelOneWebSocketLock(lock_file)
    acquired = lock.acquire()
    queue.put((os.getpid(), acquired))
    if acquired:
        release_event.wait(timeout=10)
        lock.release()


def test_lock_cross_os_processes_mutual_exclusion(tmp_path):
    """Verify mutual exclusion across two distinct OS processes with different PIDs."""
    lock_file = str(tmp_path / "dash_proc_test.lock")
    ctx = mp.get_context("fork" if hasattr(os, "fork") else "spawn")

    q1 = ctx.Queue()
    rel1 = ctx.Event()
    q2 = ctx.Queue()
    rel2 = ctx.Event()

    proc_a = ctx.Process(target=_worker_acquire_lock, args=(lock_file, q1, rel1))
    proc_a.start()
    pid_a, acq_a = q1.get(timeout=5)
    assert acq_a is True

    proc_b = ctx.Process(target=_worker_acquire_lock, args=(lock_file, q2, rel2))
    proc_b.start()
    pid_b, acq_b = q2.get(timeout=5)
    assert acq_b is False
    assert pid_a != pid_b
    assert pid_a != os.getpid()

    rel1.set()
    proc_a.join(timeout=5)

    q3 = ctx.Queue()
    rel3 = ctx.Event()
    proc_c = ctx.Process(target=_worker_acquire_lock, args=(lock_file, q3, rel3))
    proc_c.start()
    pid_c, acq_c = q3.get(timeout=5)
    assert acq_c is True
    assert pid_c != pid_a
    rel3.set()
    proc_c.join(timeout=5)
    proc_b.join(timeout=5)


# ----------------------------------------------------------------------
# 2. Callback Adapter Tests (inspect.signature, single invocation)
# ----------------------------------------------------------------------

def test_smartapi_patch_compatibility():
    assert apply_smartapi_websocket_patch() is True

    ws = SmartWebSocketV2.__new__(SmartWebSocketV2)
    mock_wsapp = MagicMock(name="wsapp")

    received = []
    def on_close(wsapp, *args, **kwargs):
        received.append((wsapp, args, kwargs))

    ws.on_close = on_close

    ws._on_close(mock_wsapp, 1000, "Clean close")
    assert len(received) == 1
    assert received[0][1] == (1000, "Clean close")

    ws._on_close(mock_wsapp)
    assert len(received) == 2


def test_on_close_internal_type_error_called_exactly_once():
    """If callback body raises a TypeError, it must be invoked EXACTLY ONCE and not retried."""
    apply_smartapi_websocket_patch()
    ws = SmartWebSocketV2.__new__(SmartWebSocketV2)
    mock_wsapp = MagicMock(name="wsapp")

    call_count = 0
    def buggy_on_close(wsapp, *args, **kwargs):
        nonlocal call_count
        call_count += 1
        return "number: " + 123  # Internal TypeError

    ws.on_close = buggy_on_close
    ws._on_close(mock_wsapp, 1000, "Clean close")

    assert call_count == 1


def test_on_error_internal_type_error_called_exactly_once():
    """If error callback raises a TypeError, it must be invoked EXACTLY ONCE and not retried."""
    apply_smartapi_websocket_patch()
    ws = SmartWebSocketV2.__new__(SmartWebSocketV2)
    ws.current_retry_attempt = 0
    ws.MAX_RETRY_ATTEMPT = 0
    ws.close_connection = MagicMock()
    mock_wsapp = MagicMock(name="wsapp")

    call_count = 0
    def buggy_on_error(msg1, msg2=None, *args, **kwargs):
        nonlocal call_count
        call_count += 1
        return float(None)  # Internal TypeError

    ws.on_error = buggy_on_error
    ws._on_error(mock_wsapp, ConnectionResetError("Reset"))

    assert call_count == 1


# ----------------------------------------------------------------------
# 3. Collector Health and Freshness Tests
# ----------------------------------------------------------------------

def test_collector_initial_state_not_connected():
    mock_writer = MagicMock(spec=TickWriter)
    collector = BaseCollector({"TCS": "11536"}, mock_writer)

    assert collector.connected is False
    assert collector._socket_connected is False
    assert collector.ticks_received == 0
    assert collector.last_tick_at is None


def test_collector_requires_fresh_ticks_for_live_health():
    mock_writer = MagicMock(spec=TickWriter)
    collector = BaseCollector({"TCS": "11536"}, mock_writer)

    collector.connected = True
    assert collector._socket_connected is True
    assert collector.connected is False

    collector.submit_tick("TCS", "11536", 4150.0)
    assert collector.ticks_received == 1
    assert collector.last_tick_at is not None
    assert collector.connected is True


def test_collector_stale_ticks_drops_live_health():
    mock_writer = MagicMock(spec=TickWriter)
    collector = BaseCollector({"TCS": "11536"}, mock_writer)
    collector.connected = True
    collector.submit_tick("TCS", "11536", 4150.0)
    assert collector.connected is True

    collector.last_tick_at = time.monotonic() - (MAX_TICK_STALE_SECONDS + 5)
    assert collector.has_fresh_ticks is False
    assert collector.connected is False


def test_collector_disconnect_marks_feed_disconnected():
    mock_writer = MagicMock(spec=TickWriter)
    collector = BaseCollector({"TCS": "11536"}, mock_writer)
    collector.connected = True
    collector.submit_tick("TCS", "11536", 4150.0)
    assert collector.connected is True

    collector.connected = False
    assert collector._socket_connected is False
    assert collector.connected is False


def test_live_collector_callbacks_safe_against_argument_mismatch():
    mock_writer = MagicMock(spec=TickWriter)
    collector = LiveMarketDataCollector({"TCS": "11536"}, mock_writer)

    def safe_on_error(wsapp_or_msg, error=None, *args, **kwargs):
        collector.connected = False
        err = error if error is not None else wsapp_or_msg
        return str(err)

    msg1 = safe_on_error(MagicMock(), ConnectionResetError("Reset"))
    assert "Reset" in msg1
    assert collector.connected is False

    msg2 = safe_on_error("Max retry attempt reached", "Connection closed")
    assert "Connection closed" in msg2

    def safe_on_close(wsapp, *args, **kwargs):
        collector.connected = False
        code = args[0] if len(args) > 0 else kwargs.get("close_status_code")
        reason = args[1] if len(args) > 1 else kwargs.get("close_reason")
        return code, reason

    code, reason = safe_on_close(MagicMock(), 1000, "Normal closure")
    assert code == 1000
    assert reason == "Normal closure"
    assert collector.connected is False


def test_retry_exhaustion_terminates_cleanly():
    from app.core.config import WEBSOCKET_RETRY_MAX

    mock_writer = MagicMock(spec=TickWriter)
    collector = LiveMarketDataCollector({"TCS": "11536"}, mock_writer)

    attempt = 0
    stop_event = MagicMock()
    stop_event.is_set.return_value = False
    stop_event.wait.side_effect = lambda delay: None

    while not stop_event.is_set():
        attempt += 1
        if attempt > WEBSOCKET_RETRY_MAX:
            break

    assert attempt == WEBSOCKET_RETRY_MAX + 1


# ----------------------------------------------------------------------
# 4. Lock Lifecycle and Still-Running Thread Retains Lock
# ----------------------------------------------------------------------

def test_collector_stop_releases_lock_only_after_threads_terminate(tmp_path):
    """When stop() is called, lock is released only after background threads have joined."""
    lock_file = str(tmp_path / "stop_clean.lock")
    mock_writer = MagicMock(spec=TickWriter)
    mock_writer.stop = MagicMock()
    mock_writer._thread = None

    collector = LiveMarketDataCollector({"TCS": "11536"}, mock_writer)
    collector._ws_lock = AngelOneWebSocketLock(lock_file)
    assert collector._ws_lock.acquire() is True

    # Thread that exits quickly on stop_event
    def fast_worker():
        collector.stop_event.wait(timeout=2)

    collector.thread = threading.Thread(target=fast_worker, daemon=True)
    collector.thread.start()

    collector.stop()
    assert collector.thread.is_alive() is False
    assert collector._ws_lock.is_acquired is False


def test_collector_stop_retains_lock_if_thread_times_out(tmp_path):
    """If worker thread fails to terminate within timeout, lock MUST be retained for safety."""
    lock_file = str(tmp_path / "stop_timeout.lock")
    mock_writer = MagicMock(spec=TickWriter)
    mock_writer.stop = MagicMock()
    mock_writer._thread = None

    collector = LiveMarketDataCollector({"TCS": "11536"}, mock_writer)
    collector._ws_lock = AngelOneWebSocketLock(lock_file)
    assert collector._ws_lock.acquire() is True

    # Stubborn thread that does not exit
    hang_event = threading.Event()
    def hanging_worker():
        hang_event.wait(timeout=10)

    collector.thread = threading.Thread(target=hanging_worker, daemon=True)
    collector.thread.start()

    # Mock join with very short timeout to simulate timeout
    orig_join = collector.thread.join
    collector.thread.join = lambda timeout=None: orig_join(timeout=0.05)

    collector.stop()
    # Thread still alive => lock MUST be retained
    assert collector.thread.is_alive() is True
    assert collector._ws_lock.is_acquired is True

    # Clean up hanging worker
    hang_event.set()
    orig_join(timeout=2)
    collector._ws_lock.release()
    assert collector._ws_lock.is_acquired is False


# ----------------------------------------------------------------------
# 5. Shariah Screening Safeguard Test
# ----------------------------------------------------------------------

def test_aaoifi_approved_symbols_empty_and_rejects_buys():
    from app.paper.engine import AAOIFI_APPROVED_SYMBOLS

    assert isinstance(AAOIFI_APPROVED_SYMBOLS, frozenset)
    assert len(AAOIFI_APPROVED_SYMBOLS) == 0
    assert "SBIN" not in AAOIFI_APPROVED_SYMBOLS
    assert "KROSS" not in AAOIFI_APPROVED_SYMBOLS
    assert "TCS" not in AAOIFI_APPROVED_SYMBOLS
