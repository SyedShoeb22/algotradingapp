"""Isolated unit & integration tests for the read-only LIVE signal observer."""

from __future__ import annotations

import ast
import hashlib
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.core.candidates import APPROVED_CANDIDATE_UNIVERSE
from app.research.signal_observer import api_routes
from app.research.signal_observer.market_data import ReadOnlySqliteFeedProvider
from app.research.signal_observer.observer import SignalObserver
from app.research.signal_observer.storage import ObserverStorage

APPROVED_ELIGIBLE_EQ_SYMBOLS = [
    sym for sym, info in APPROVED_CANDIDATE_UNIVERSE.items()
    if info.get("series") == "EQ" and info.get("approved") is True and info.get("execution_enabled") is True
]


def _create_isolated_prod_db(db_path: Path) -> None:
    """Create an isolated mock of algo_trading.db tables (never touches real prod DB)."""
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE market_ticks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            symbol TEXT NOT NULL,
            token TEXT NOT NULL,
            exchange TEXT NOT NULL,
            ltp REAL NOT NULL,
            exchange_timestamp TEXT,
            received_at TEXT NOT NULL
        );
        CREATE TABLE candles (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            symbol TEXT NOT NULL,
            interval TEXT NOT NULL,
            candle_start TEXT NOT NULL,
            open REAL NOT NULL,
            high REAL NOT NULL,
            low REAL NOT NULL,
            close REAL NOT NULL,
            tick_count INTEGER NOT NULL DEFAULT 0,
            volume INTEGER NOT NULL DEFAULT 0,
            source TEXT NOT NULL DEFAULT 'live'
        );
        CREATE TABLE dynamic_candidates (
            symbol TEXT PRIMARY KEY,
            name TEXT,
            token TEXT,
            exchange TEXT,
            series TEXT,
            lot_size INTEGER,
            tick_size REAL,
            approved INTEGER,
            execution_enabled INTEGER,
            collection_enabled INTEGER,
            status TEXT,
            created_at TEXT
        );
        CREATE TABLE paper_positions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            symbol TEXT,
            quantity INTEGER
        );
        CREATE TABLE intraday_positions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            symbol TEXT,
            quantity INTEGER,
            status TEXT
        );
        """
    )
    conn.commit()
    conn.close()


def _seed_bullish_bars_and_ticks(
    prod_db: Path,
    symbol: str = "ETERNAL-EQ",
    token: str = "5097",
    now_utc: datetime | None = None,
    tick_age_seconds: float = 1.0,
    include_incomplete_5m: bool = False,
    zero_latest_activity: bool = False,
) -> tuple[datetime, float]:
    """Seed 65 completed 5m live bars ending cleanly in an intraday window (~11:00 IST)."""
    ref_utc = now_utc or datetime(2026, 12, 7, 5, 30, 15)
    last_5m_start = datetime(2026, 12, 7, 5, 25, 0)

    conn = sqlite3.connect(str(prod_db))
    base_price = 1000.0

    closes: list[float] = []
    px = base_price
    for i in range(65):
        bar_start = last_5m_start - timedelta(minutes=5 * (64 - i))
        if i < 40:
            step = -0.35 if i % 2 == 0 else 0.25
            px = round(px + step, 2)
            o = round(px - step * 0.6, 2)
            c = px
            h, l = max(o, c) + 0.1, min(o, c) - 0.1
            ticks_n = 20
        elif i < 61:
            step = 0.55 if i % 2 == 0 else -0.35
            px = round(px + step, 2)
            o = round(px - (0.35 if step > 0 else -0.25), 2)
            c = px
            h, l = max(o, c) + 0.1, min(o, c) - 0.1
            ticks_n = 25
        elif i == 61:
            px = round(px - 0.45, 2)
            o, c = round(px + 0.35, 2), px
            h, l = o + 0.1, c - 0.1
            ticks_n = 25
        elif i == 62:
            px = round(px + 0.40, 2)
            o, c = round(px - 0.30, 2), px
            h, l = c + 0.1, o - 0.1
            ticks_n = 28
        elif i == 63:
            px = round(px + 0.45, 2)
            o, c = round(px - 0.35, 2), px
            h, l = c + 0.1, o - 0.1
            ticks_n = 30
        else:
            px = round(px + 0.85, 2)
            o = round(px - 0.80, 2)
            c = px
            h = round(c + 0.05, 2)
            l = round(o - 0.05, 2)
            ticks_n = 60

        if zero_latest_activity and i == 64:
            ticks_n = 0

        closes.append(c)
        conn.execute(
            """
            INSERT INTO candles (symbol, interval, candle_start, open, high, low, close, tick_count, volume, source)
            VALUES (?, '5min', ?, ?, ?, ?, ?, ?, 0, 'live')
            """,
            (symbol, bar_start.strftime("%Y-%m-%d %H:%M:%S.%f"), round(o, 2), round(h, 2), round(l, 2), round(c, 2), ticks_n),
        )

    if include_incomplete_5m:
        forming_start = datetime(2026, 12, 7, 5, 30, 0)
        conn.execute(
            """
            INSERT INTO candles (symbol, interval, candle_start, open, high, low, close, tick_count, volume, source)
            VALUES (?, '5min', ?, ?, ?, ?, ?, 10, 0, 'live')
            """,
            (symbol, forming_start.strftime("%Y-%m-%d %H:%M:%S.%f"), closes[-1], closes[-1] + 0.2, closes[-1] - 0.1, closes[-1] + 0.1),
        )

    last_1m_start = datetime(2026, 12, 7, 5, 29, 0)
    for j in range(10):
        b1_start = last_1m_start - timedelta(minutes=(9 - j))
        c1 = closes[-1] - 0.9 + (0.1 * j)
        o1 = c1 - 0.15
        conn.execute(
            """
            INSERT INTO candles (symbol, interval, candle_start, open, high, low, close, tick_count, volume, source)
            VALUES (?, '1min', ?, ?, ?, ?, ?, 10, 0, 'live')
            """,
            (symbol, b1_start.strftime("%Y-%m-%d %H:%M:%S.%f"), round(o1, 2), round(c1 + 0.05, 2), round(o1 - 0.05, 2), round(c1, 2)),
        )

    tick_ts = ref_utc - timedelta(seconds=tick_age_seconds)
    live_ltp = round(closes[-1] + 0.15, 2)
    for k in range(8):
        t_k = tick_ts - timedelta(seconds=(7 - k))
        px_k = round(live_ltp - 0.35 + (0.05 * k), 2)
        conn.execute(
            """
            INSERT INTO market_ticks (symbol, token, exchange, ltp, exchange_timestamp, received_at)
            VALUES (?, ?, 'NSE', ?, ?, ?)
            """,
            (symbol, token, px_k, t_k.isoformat() + "+00:00", t_k.strftime("%Y-%m-%d %H:%M:%S.%f")),
        )

    conn.commit()
    conn.close()
    return ref_utc, live_ltp


def _make_provider_and_storage(
    tmp_path: Path,
    lock_alive: bool = True,
    lock_present: bool = True,
) -> tuple[Path, Path, Path, ReadOnlySqliteFeedProvider, ObserverStorage]:
    prod_db = tmp_path / "prod_algo_trading.db"
    obs_db = tmp_path / "signal_observer.db"
    lock_file = tmp_path / "ws.lock"
    dyn_json = tmp_path / "dynamic_candidates.json"
    dyn_json.write_text(
        '{"TCS-EQ":{"symbol":"TCS-EQ","name":"TCS","token":"11536","exchange":"NSE","series":"EQ","lot_size":1,"tick_size":0.1,"approved":true,"execution_enabled":true,"collection_enabled":true}}',
        encoding="utf-8",
    )
    _create_isolated_prod_db(prod_db)
    # Seed TCS-EQ in dynamic_candidates DB table too, proving observer strictly ignores it
    conn = sqlite3.connect(str(prod_db))
    conn.execute(
        """
        INSERT INTO dynamic_candidates (symbol, name, token, exchange, series, lot_size, tick_size, approved, execution_enabled, collection_enabled, status, created_at)
        VALUES ('TCS-EQ', 'TCS', '11536', 'NSE', 'EQ', 1, 0.1, 1, 1, 1, 'ACTIVE', '2026-11-26 08:23:27')
        """
    )
    conn.commit()
    conn.close()

    if lock_present:
        lock_file.write_text("PID=999999\n", encoding="utf-8")

    provider = ReadOnlySqliteFeedProvider(
        prod_db_path=prod_db,
        ws_lock_path=lock_file,
        dynamic_candidates_json=dyn_json,
        pid_alive_fn=lambda _pid: lock_alive,
    )
    storage = ObserverStorage(db_path=obs_db)
    return prod_db, obs_db, lock_file, provider, storage


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_01_fresh_live_tick_accepted(tmp_path: Path):
    prod_db, obs_db, _, provider, storage = _make_provider_and_storage(tmp_path)
    now_utc, live_ltp = _seed_bullish_bars_and_ticks(prod_db, "ETERNAL-EQ", tick_age_seconds=1.0)
    obs = SignalObserver(provider=provider, storage=storage, pid_path=tmp_path / "obs.pid")
    res = obs.evaluate_symbol("ETERNAL-EQ", now_utc=now_utc)
    assert res.accepted is True, f"Expected accepted BUY, got rejection: {res.rejection_reason}"
    assert res.signal_type == "BUY"
    assert res.proposed_entry == live_ltp
    assert res.proposed_stop_loss < live_ltp < res.proposed_target
    assert res.estimated_net_rr >= 2.5
    assert obs_db.exists()


def test_02_stale_tick_rejected(tmp_path: Path):
    prod_db, _, _, provider, storage = _make_provider_and_storage(tmp_path)
    now_utc, _ = _seed_bullish_bars_and_ticks(prod_db, "ETERNAL-EQ", tick_age_seconds=12.0)
    obs = SignalObserver(provider=provider, storage=storage, pid_path=tmp_path / "obs.pid")
    res = obs.evaluate_symbol("ETERNAL-EQ", now_utc=now_utc)
    assert res.accepted is False
    assert res.signal_type == "REJECTED"
    assert "STALE" in (res.rejection_reason or "")


def test_03_disconnected_feed_rejected(tmp_path: Path):
    prod_db, _, _, provider, storage = _make_provider_and_storage(tmp_path, lock_alive=False)
    now_utc, _ = _seed_bullish_bars_and_ticks(prod_db, "ETERNAL-EQ", tick_age_seconds=1.0)
    obs = SignalObserver(provider=provider, storage=storage, pid_path=tmp_path / "obs.pid")
    res = obs.evaluate_symbol("ETERNAL-EQ", now_utc=now_utc)
    assert res.accepted is False
    assert "disconnected" in (res.rejection_reason or "").lower()


def test_04_missing_candle_rejected(tmp_path: Path):
    prod_db, _, _, provider, storage = _make_provider_and_storage(tmp_path)
    now_utc = datetime(2026, 12, 7, 5, 30, 15)
    conn = sqlite3.connect(str(prod_db))
    conn.execute(
        "INSERT INTO market_ticks (symbol, token, exchange, ltp, received_at) VALUES ('ETERNAL-EQ', '5097', 'NSE', 370.0, ?)",
        ((now_utc - timedelta(seconds=1)).strftime("%Y-%m-%d %H:%M:%S.%f"),),
    )
    conn.commit()
    conn.close()
    obs = SignalObserver(provider=provider, storage=storage, pid_path=tmp_path / "obs.pid")
    res = obs.evaluate_symbol("ETERNAL-EQ", now_utc=now_utc)
    assert res.accepted is False
    assert "Missing 5m" in (res.rejection_reason or "")


def test_05_incomplete_candle_and_missing_volume_rejected(tmp_path: Path):
    prod_db, _, _, provider, storage = _make_provider_and_storage(tmp_path)
    now_utc, _ = _seed_bullish_bars_and_ticks(prod_db, "ETERNAL-EQ", include_incomplete_5m=True, zero_latest_activity=True)
    obs = SignalObserver(provider=provider, storage=storage, pid_path=tmp_path / "obs.pid")
    res = obs.evaluate_symbol("ETERNAL-EQ", now_utc=now_utc)
    assert res.accepted is False
    assert "incomplete" in (res.rejection_reason or "").lower()

    prod_db2 = tmp_path / "prod2.db"
    _create_isolated_prod_db(prod_db2)
    now_utc2, _ = _seed_bullish_bars_and_ticks(prod_db2, "ETERNAL-EQ", include_incomplete_5m=False, zero_latest_activity=True)
    provider2 = ReadOnlySqliteFeedProvider(
        prod_db_path=prod_db2,
        ws_lock_path=tmp_path / "ws.lock",
        pid_alive_fn=lambda _pid: True,
    )
    storage2 = ObserverStorage(db_path=tmp_path / "obs2.db")
    res2 = SignalObserver(provider=provider2, storage=storage2).evaluate_symbol("ETERNAL-EQ", now_utc=now_utc2)
    assert res2.accepted is False
    assert "volume" in (res2.rejection_reason or "").lower()


def test_06_unapproved_and_dynamic_symbols_rejected(tmp_path: Path):
    prod_db, _, _, provider, storage = _make_provider_and_storage(tmp_path)
    # Seed qualifying bars & ticks for TCS-EQ (dynamic_candidates), INFY-EQ (dynamic), RELIANCE-EQ (Nifty 50), ARVEE-BE (T2T)
    now_utc, _ = _seed_bullish_bars_and_ticks(prod_db, "TCS-EQ", token="11536")
    _seed_bullish_bars_and_ticks(prod_db, "INFY-EQ", token="1594", now_utc=now_utc)
    _seed_bullish_bars_and_ticks(prod_db, "RELIANCE-EQ", token="2885", now_utc=now_utc)
    _seed_bullish_bars_and_ticks(prod_db, "ARVEE-BE", token="2820", now_utc=now_utc)

    # Also add INFY-EQ to dynamic_candidates table to prove no dynamic candidate can enter
    conn = sqlite3.connect(str(prod_db))
    conn.execute(
        """
        INSERT INTO dynamic_candidates (symbol, name, token, exchange, series, lot_size, tick_size, approved, execution_enabled, collection_enabled, status, created_at)
        VALUES ('INFY-EQ', 'INFY', '1594', 'NSE', 'EQ', 1, 0.05, 1, 1, 1, 'ACTIVE', '2026-12-07 09:00:00')
        """
    )
    conn.commit()
    conn.close()

    universe = provider.get_approved_universe()
    assert set(universe.keys()) == set(APPROVED_CANDIDATE_UNIVERSE.keys())
    assert len(universe) == 12
    assert "TCS-EQ" not in universe
    assert "INFY-EQ" not in universe
    assert universe["ARVEE-BE"].eligible is False

    obs = SignalObserver(provider=provider, storage=storage, pid_path=tmp_path / "obs.pid")
    res_tcs = obs.evaluate_symbol("TCS-EQ", now_utc=now_utc)
    assert res_tcs.accepted is False
    assert "not in the approved candidate universe" in (res_tcs.rejection_reason or "")

    res_infy = obs.evaluate_symbol("INFY-EQ", now_utc=now_utc)
    assert res_infy.accepted is False
    assert "not in the approved candidate universe" in (res_infy.rejection_reason or "")

    res_nifty = obs.evaluate_symbol("RELIANCE-EQ", now_utc=now_utc)
    assert res_nifty.accepted is False
    assert "not in the approved candidate universe" in (res_nifty.rejection_reason or "")

    res_be = obs.evaluate_symbol("ARVEE-BE", now_utc=now_utc)
    assert res_be.accepted is False
    assert "Trade-for-Trade" in (res_be.rejection_reason or "")


def test_06b_all_approved_eligible_base_symbols_accepted(tmp_path: Path):
    prod_db, _, _, provider, storage = _make_provider_and_storage(tmp_path)
    assert len(APPROVED_ELIGIBLE_EQ_SYMBOLS) == 11
    now_utc = datetime(2026, 12, 7, 5, 30, 15)
    for sym in APPROVED_ELIGIBLE_EQ_SYMBOLS:
        tok = str(APPROVED_CANDIDATE_UNIVERSE[sym]["token"])
        _seed_bullish_bars_and_ticks(prod_db, sym, token=tok, now_utc=now_utc)

    obs = SignalObserver(provider=provider, storage=storage, pid_path=tmp_path / "obs.pid")
    summary = obs.run_once(now_utc=now_utc)
    assert summary["monitored_symbols"] == 11
    assert summary["new_accepted"] == 11
    assert summary["new_rejected"] == 0
    accepted_syms = {row["symbol"] for row in storage.query_signals(accepted=True)}
    assert accepted_syms == set(APPROVED_ELIGIBLE_EQ_SYMBOLS)


def test_07_duplicate_signal_prevented(tmp_path: Path):
    prod_db, _, _, provider, storage = _make_provider_and_storage(tmp_path)
    now_utc, _ = _seed_bullish_bars_and_ticks(prod_db, "ETERNAL-EQ")
    obs = SignalObserver(provider=provider, storage=storage, pid_path=tmp_path / "obs.pid")
    summary1 = obs.run_once(now_utc=now_utc)
    summary2 = obs.run_once(now_utc=now_utc + timedelta(seconds=2))
    assert summary1["monitored_symbols"] == 11
    assert summary1["new_accepted"] == 1
    assert summary2["new_accepted"] == 0
    assert summary2["duplicates_skipped"] == 11
    sigs = storage.query_signals(symbol="ETERNAL-EQ")
    assert len(sigs) == 1


def test_08_09_10_11_isolation_prod_db_unchanged_no_positions_no_broker_calls(tmp_path: Path):
    prod_db, obs_db, lock_file, provider, storage = _make_provider_and_storage(tmp_path)
    now_utc, _ = _seed_bullish_bars_and_ticks(prod_db, "ETERNAL-EQ")
    before_hash = _file_sha256(prod_db)
    lock_before = lock_file.read_text()

    obs = SignalObserver(provider=provider, storage=storage, pid_path=tmp_path / "obs.pid")
    obs.run_once(now_utc=now_utc)

    assert _file_sha256(prod_db) == before_hash
    assert lock_file.read_text() == lock_before
    conn = sqlite3.connect(f"file:{prod_db}?mode=ro", uri=True)
    assert conn.execute("SELECT COUNT(*) FROM paper_positions").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM intraday_positions").fetchone()[0] == 0
    conn.close()

    obs_dir = Path("app/research/signal_observer")
    for py_file in obs_dir.glob("*.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert "SmartApi" not in alias.name
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                assert "SmartApi" not in mod
                assert mod != "app.intraday.engine"
            elif isinstance(node, ast.Attribute):
                assert node.attr not in ("placeOrder", "modifyOrder", "cancelOrder")

    assert len(storage.query_signals()) >= 1
    assert obs_db.exists()


def test_12_13_mfe_mae_and_target_first_outcome(tmp_path: Path):
    prod_db, _, _, provider, storage = _make_provider_and_storage(tmp_path)
    t0, entry = _seed_bullish_bars_and_ticks(prod_db, "ETERNAL-EQ")
    obs = SignalObserver(provider=provider, storage=storage, pid_path=tmp_path / "obs.pid")
    sig = obs.evaluate_symbol("ETERNAL-EQ", now_utc=t0)
    assert sig.accepted is True

    conn = sqlite3.connect(str(prod_db))
    ticks_seq = [
        (t0 + timedelta(seconds=5), round(entry - 0.50, 2)),
        (t0 + timedelta(seconds=10), round(entry + 1.20, 2)),
        (t0 + timedelta(seconds=15), round(sig.proposed_target + 0.10, 2)),
        (t0 + timedelta(seconds=20), round(sig.proposed_stop_loss - 0.20, 2)),
    ]
    for ts, px in ticks_seq:
        conn.execute(
            "INSERT INTO market_ticks (symbol, token, exchange, ltp, received_at) VALUES ('ETERNAL-EQ', '5097', 'NSE', ?, ?)",
            (px, ts.strftime("%Y-%m-%d %H:%M:%S.%f")),
        )
    conn.commit()
    conn.close()

    t_end = t0 + timedelta(seconds=21)
    obs.tracker.update_all(provider, provider.get_feed_health(t_end), now_utc=t_end)
    rows = storage.query_signals(symbol="ETERNAL-EQ", accepted=True)
    assert len(rows) == 1
    r = rows[0]
    assert r["tracking_status"] == "TARGET_HIT"
    assert r["target_touched"] == 1
    assert r["stop_loss_touched"] == 0
    assert abs(r["mae"] - 0.50) < 0.02
    assert r["mfe"] >= round((sig.proposed_target + 0.10) - entry, 2) - 0.02
    assert r["hypothetical_net_pnl"] > 0


def test_14_sl_first_outcome(tmp_path: Path):
    prod_db, _, _, provider, storage = _make_provider_and_storage(tmp_path)
    t0, _ = _seed_bullish_bars_and_ticks(prod_db, "ETERNAL-EQ")
    obs = SignalObserver(provider=provider, storage=storage, pid_path=tmp_path / "obs.pid")
    sig = obs.evaluate_symbol("ETERNAL-EQ", now_utc=t0)
    assert sig.accepted is True

    conn = sqlite3.connect(str(prod_db))
    for offset, px in [(5, sig.proposed_stop_loss - 0.10), (10, sig.proposed_target + 0.50)]:
        ts = t0 + timedelta(seconds=offset)
        conn.execute(
            "INSERT INTO market_ticks (symbol, token, exchange, ltp, received_at) VALUES ('ETERNAL-EQ', '5097', 'NSE', ?, ?)",
            (px, ts.strftime("%Y-%m-%d %H:%M:%S.%f")),
        )
    conn.commit()
    conn.close()

    t_end = t0 + timedelta(seconds=11)
    obs.tracker.update_all(provider, provider.get_feed_health(t_end), now_utc=t_end)
    r = storage.query_signals(symbol="ETERNAL-EQ", accepted=True)[0]
    assert r["tracking_status"] == "SL_HIT"
    assert r["stop_loss_touched"] == 1
    assert r["target_touched"] == 0
    assert r["hypothetical_net_pnl"] < 0


def test_15_ambiguous_same_candle_outcome(tmp_path: Path):
    prod_db, _, _, provider, storage = _make_provider_and_storage(tmp_path)
    t0, entry = _seed_bullish_bars_and_ticks(prod_db, "ETERNAL-EQ")
    obs = SignalObserver(provider=provider, storage=storage, pid_path=tmp_path / "obs.pid")
    sig = obs.evaluate_symbol("ETERNAL-EQ", now_utc=t0)
    assert sig.accepted is True

    bar_start = datetime(2026, 12, 7, 5, 31, 0)
    bar_end_plus = datetime(2026, 12, 7, 5, 32, 5)
    conn = sqlite3.connect(str(prod_db))
    conn.execute(
        """
        INSERT INTO candles (symbol, interval, candle_start, open, high, low, close, tick_count, volume, source)
        VALUES ('ETERNAL-EQ', '1min', ?, ?, ?, ?, ?, 15, 0, 'live')
        """,
        (bar_start.strftime("%Y-%m-%d %H:%M:%S.%f"), entry, sig.proposed_target + 1.0, sig.proposed_stop_loss - 1.0, entry),
    )
    conn.execute(
        "INSERT INTO market_ticks (symbol, token, exchange, ltp, received_at) VALUES ('ETERNAL-EQ', '5097', 'NSE', ?, ?)",
        (entry, (bar_end_plus - timedelta(seconds=1)).strftime("%Y-%m-%d %H:%M:%S.%f")),
    )
    conn.commit()
    conn.close()

    obs.tracker.update_all(provider, provider.get_feed_health(bar_end_plus), now_utc=bar_end_plus)
    r = storage.query_signals(symbol="ETERNAL-EQ", accepted=True)[0]
    assert r["tracking_status"] == "AMBIGUOUS"
    assert r["target_touched"] == 1
    assert r["stop_loss_touched"] == 1
    assert r["hypothetical_net_pnl"] is None


def test_16_ist_timestamp_correctness(tmp_path: Path):
    prod_db, _, _, provider, storage = _make_provider_and_storage(tmp_path)
    t0, _ = _seed_bullish_bars_and_ticks(prod_db, "ETERNAL-EQ")
    obs = SignalObserver(provider=provider, storage=storage, pid_path=tmp_path / "obs.pid")
    sig = obs.evaluate_symbol("ETERNAL-EQ", now_utc=t0)
    assert sig.observation_timestamp_ist.endswith("+05:30")
    assert sig.candle_timestamp.endswith("+05:30")
    assert "2026-12-07T11:00:15" in sig.observation_timestamp_ist
    assert "2026-12-07T10:55:00" in sig.candle_timestamp
    events = storage.query_events()
    assert events and events[0]["timestamp_ist"].endswith("+05:30")


def test_17_observer_shutdown_and_recovery(tmp_path: Path):
    prod_db, obs_db, _, provider, storage = _make_provider_and_storage(tmp_path)
    t0, entry = _seed_bullish_bars_and_ticks(prod_db, "ETERNAL-EQ")
    pid_path = tmp_path / "observer.pid"

    obs1 = SignalObserver(provider=provider, storage=storage, pid_path=pid_path)
    sig = obs1.evaluate_symbol("ETERNAL-EQ", now_utc=t0)
    assert sig.accepted is True

    conn = sqlite3.connect(str(prod_db))
    t1 = t0 + timedelta(seconds=20)
    conn.execute(
        "INSERT INTO market_ticks (symbol, token, exchange, ltp, received_at) VALUES ('ETERNAL-EQ', '5097', 'NSE', ?, ?)",
        (round(entry + 0.80, 2), t1.strftime("%Y-%m-%d %H:%M:%S.%f")),
    )
    conn.commit()
    conn.close()
    obs1.tracker.update_all(provider, provider.get_feed_health(t1), now_utc=t1)

    obs2 = SignalObserver(provider=provider, storage=ObserverStorage(obs_db), pid_path=pid_path)
    obs2.initialize()
    assert len(obs2.tracker._active) == 1

    t2 = t1 + timedelta(seconds=20)
    conn = sqlite3.connect(str(prod_db))
    conn.execute(
        "INSERT INTO market_ticks (symbol, token, exchange, ltp, received_at) VALUES ('ETERNAL-EQ', '5097', 'NSE', ?, ?)",
        (round(sig.proposed_target + 0.05, 2), t2.strftime("%Y-%m-%d %H:%M:%S.%f")),
    )
    conn.commit()
    conn.close()

    obs2.tracker.update_all(provider, provider.get_feed_health(t2), now_utc=t2)
    r = ObserverStorage(obs_db).query_signals(symbol="ETERNAL-EQ", accepted=True)[0]
    assert r["tracking_status"] == "TARGET_HIT"

    obs2.request_stop()
    obs2.run_forever(poll_seconds=0.05)
    assert not pid_path.exists()
    assert ObserverStorage(obs_db).get_state().get("status") == "STOPPED"


def test_18_db_failure_does_not_affect_production(tmp_path: Path):
    prod_db, _, _, provider, _ = _make_provider_and_storage(tmp_path)
    t0, _ = _seed_bullish_bars_and_ticks(prod_db, "ETERNAL-EQ")
    before_hash = _file_sha256(prod_db)

    class BrokenStorage(ObserverStorage):
        def initialize(self):
            raise sqlite3.OperationalError("Simulated research DB failure")

    obs = SignalObserver(provider=provider, storage=BrokenStorage(tmp_path / "broken.db"))
    result = obs.run_once(now_utc=t0)
    assert "error" in result
    assert _file_sha256(prod_db) == before_hash


def test_19_api_routes_read_only_and_authenticated_controls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    prod_db, obs_db, lock_file, _, storage = _make_provider_and_storage(tmp_path)
    _seed_bullish_bars_and_ticks(prod_db, "ETERNAL-EQ")
    storage.initialize()

    monkeypatch.setattr(api_routes, "OBSERVER_DB_PATH", obs_db)
    monkeypatch.setattr(api_routes, "PROD_DB_PATH", prod_db)
    monkeypatch.setattr(api_routes, "OBSERVER_PID_PATH", tmp_path / "obs.pid")
    orig_build = api_routes.build_observer_status
    monkeypatch.setattr(
        api_routes,
        "build_observer_status",
        lambda: orig_build(
            storage=ObserverStorage(obs_db),
            provider=ReadOnlySqliteFeedProvider(
                prod_db_path=prod_db,
                ws_lock_path=lock_file,
                pid_alive_fn=lambda _pid: True,
            ),
            pid_path=tmp_path / "obs.pid",
        ),
    )

    from app.api.server import app, intraday_engine

    assert intraday_engine._running is False
    client = TestClient(app)

    r_status = client.get("/api/research/observer/status")
    assert r_status.status_code == 200
    body = r_status.json()
    assert body["research_only"] is True
    assert body["approved_symbols_count"] == 11
    assert "TCS-EQ" not in body["approved_symbols"]
    assert body["safety_guarantees"]["intraday_engine_coupled"] is False

    assert client.get("/api/research/observer/signals").status_code == 200
    assert client.get("/api/research/observer/metrics").status_code == 200
    assert client.get("/api/research/observer/events").status_code == 200

    monkeypatch.delenv("SIGNAL_OBSERVER_ADMIN_TOKEN", raising=False)
    assert client.post("/api/research/observer/start").status_code == 503

    monkeypatch.setenv("SIGNAL_OBSERVER_ADMIN_TOKEN", "test-secret-token")
    assert client.post("/api/research/observer/start").status_code == 401
    assert client.post("/api/research/observer/start", headers={"Authorization": "Bearer wrong"}).status_code == 403

    with patch("app.research.signal_observer.api_routes.subprocess.Popen") as popen_mock:
        popen_mock.return_value.pid = 424242
        ok = client.post("/api/research/observer/start", headers={"Authorization": "Bearer test-secret-token"})
        assert ok.status_code == 200
        assert ok.json()["intraday_engine_untouched"] is True
        popen_mock.assert_called_once()

    assert intraday_engine._running is False


def test_20_session_end_marks_unresolved_signal_ended(tmp_path: Path):
    prod_db, obs_db, _, provider, storage = _make_provider_and_storage(tmp_path)
    t0, entry = _seed_bullish_bars_and_ticks(prod_db, "ETERNAL-EQ")
    obs = SignalObserver(provider=provider, storage=storage, pid_path=tmp_path / "obs.pid")
    sig = obs.evaluate_symbol("ETERNAL-EQ", now_utc=t0)
    assert sig.accepted is True

    t_close = datetime(2026, 12, 7, 9, 45, 5)
    close_px = round(entry + 1.0, 2)
    conn = sqlite3.connect(str(prod_db))
    conn.execute(
        "INSERT INTO market_ticks (symbol, token, exchange, ltp, received_at) VALUES ('ETERNAL-EQ', '5097', 'NSE', ?, ?)",
        (close_px, (t_close - timedelta(seconds=1)).strftime("%Y-%m-%d %H:%M:%S.%f")),
    )
    conn.commit()
    conn.close()

    obs.tracker.update_all(provider, provider.get_feed_health(t_close), now_utc=t_close)
    r = ObserverStorage(obs_db).query_signals(symbol="ETERNAL-EQ", accepted=True)[0]
    assert r["tracking_status"] == "SESSION_ENDED"
    assert r["hypothetical_net_pnl"] is not None
