"""Isolated unit tests for the Phase 4B historical ONE_MINUTE importer.

Uses synthetic SmartAPI responses and isolated ``tmp_path`` directories so
zero live API calls, zero WebSockets, and zero production DB writes occur.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

from app.research.historical_importer import (
    ImportConfig,
    build_date_chunks,
    estimate_import_plan,
    run_historical_import,
)
from app.research.nifty50 import NIFTY_50_SYMBOLS, resolve_nifty50_universe
from app.research.storage import load_import_state, load_symbol_parquet
from app.research.validator import analyze_symbol_quality, parse_angel_candle_rows

IST = ZoneInfo("Asia/Kolkata")


def _write_mock_master_and_equity(tmp_path: Path) -> tuple[Path, Path]:
    master = [
        {"exch_seg": "NSE", "token": str(1000 + i), "symbol": f"{sym}-EQ", "name": sym, "lotsize": 1, "tick_size": 5.0}
        for i, sym in enumerate(NIFTY_50_SYMBOLS)
    ]
    master_file = tmp_path / "OpenAPIScripMaster.json"
    master_file.write_text(json.dumps(master), encoding="utf-8")

    eq_file = tmp_path / "EQUITY_L.csv"
    eq_file.write_text("SYMBOL,NAME OF COMPANY,SERIES\nRELIANCE,Reliance Industries Limited,EQ\n", encoding="utf-8")
    return master_file, eq_file


def _make_session_rows(day: date, bars: int = 375, include_missing_vol_at: int | None = None) -> list[list]:
    rows = []
    start_dt = datetime(day.year, day.month, day.day, 9, 15, tzinfo=IST)
    for i in range(bars):
        ts = start_dt + timedelta(minutes=i)
        vol = None if (include_missing_vol_at is not None and i == include_missing_vol_at) else (10000 + i)
        rows.append([ts.isoformat(), 1400.0, 1405.0, 1398.0, 1402.0, vol])
    return rows


def test_nifty50_resolution_all_50_symbols(tmp_path: Path):
    master_file, eq_file = _write_mock_master_and_equity(tmp_path)
    res = resolve_nifty50_universe(master_file=master_file, equity_l_file=eq_file)
    assert res["requested_count"] == 50
    assert res["resolved_count"] == 50
    assert res["errors"] == []
    assert all(inst["series"] == "EQ" and inst["symbol"].endswith("-EQ") for inst in res["instruments"])


def test_validator_filters_offhours_duplicates_and_preserves_missing_volume():
    day = date(2026, 11, 27)
    rows = _make_session_rows(day, bars=5, include_missing_vol_at=2)
    # Add duplicate timestamp, off-hours bar (15:35), weekend bar (2026-11-28), and invalid OHLC
    rows.append([datetime(2026, 11, 27, 9, 15, tzinfo=IST).isoformat(), 1400.0, 1405.0, 1398.0, 1402.0, 999])
    rows.append([datetime(2026, 11, 27, 15, 35, tzinfo=IST).isoformat(), 1400.0, 1405.0, 1398.0, 1402.0, 500])
    rows.append([datetime(2026, 11, 28, 10, 0, tzinfo=IST).isoformat(), 1400.0, 1405.0, 1398.0, 1402.0, 500])
    rows.append([datetime(2026, 11, 27, 9, 25, tzinfo=IST).isoformat(), 1400.0, 1390.0, 1395.0, 1402.0, 500])

    df, audit = parse_angel_candle_rows(rows, symbol="RELIANCE-EQ", token="2885")
    assert len(df) == 5
    assert audit["duplicate_timestamps"] == 1
    assert audit["off_hours_rows"] == 1
    assert audit["weekend_rows"] == 1
    assert audit["invalid_ohlc_rows"] == 1
    assert audit["missing_volume_rows"] == 1
    # Missing volume must stay NA, never coerced to 0
    assert pd.isna(df.loc[2, "volume"])
    assert int(df.loc[0, "volume"]) == 10000
    assert str(df["exchange_timestamp"].dt.tz) == "Asia/Kolkata"


def test_importer_chunking_retry_auth_resume_idempotency_and_db_isolation(tmp_path: Path):
    master_file, eq_file = _write_mock_master_and_equity(tmp_path)
    # Create decoy SQLite DB to prove importer never writes or opens production DB
    decoy_db = tmp_path / "algo_trading.db"
    conn = sqlite3.connect(decoy_db)
    conn.execute("CREATE TABLE candles (id INTEGER PRIMARY KEY)")
    conn.commit()
    conn.close()
    db_mtime_before = decoy_db.stat().st_mtime_ns

    chunks = build_date_chunks(date(2026, 11, 1), date(2026, 11, 30), chunk_days=15)
    assert len(chunks) == 2

    calls = []
    login_count = {"n": 0}

    class FakeSmartAPI:
        def __init__(self, fail_once_for_auth: bool = False):
            self.fail_once_for_auth = fail_once_for_auth

        def getCandleData(self, params):
            calls.append(dict(params))
            # First chunk hits rate limit once, then auth expiry once, then succeeds
            if len(calls) == 1:
                raise RuntimeError("Access denied because of exceeding access rate")
            if len(calls) == 2:
                return {"status": False, "errorcode": "AG8001", "message": "Invalid Token"}
            if params["fromdate"].startswith("2026-11-01"):
                return {"status": True, "data": _make_session_rows(date(2026, 11, 2), bars=375)}
            return {"status": True, "data": _make_session_rows(date(2026, 11, 27), bars=361)}

    def fake_connect():
        login_count["n"] += 1
        return {"smart_api": FakeSmartAPI(), "client_code": "TEST_CLIENT"}

    research_dir = tmp_path / "research_data"
    log_file = tmp_path / "logs" / "import.log"
    cfg = ImportConfig(
        symbols=["RELIANCE"],
        start_date=date(2026, 11, 1),
        end_date=date(2026, 11, 30),
        chunk_days=15,
        delay_seconds=0.0,
        rate_limit_cooldown_seconds=0.0,
        max_retries=3,
        min_free_disk_mb=50,
        research_dir=research_dir,
        log_file=log_file,
        master_file=master_file,
        equity_l_file=eq_file,
    )

    plan = estimate_import_plan(cfg)
    assert plan["total_pending_requests"] == 2

    res1 = run_historical_import(cfg, connector=fake_connect, sleep_fn=lambda _: None)
    assert res1["status"] == "COMPLETED"
    assert login_count["n"] == 2  # initial session + 1 auth refresh
    assert res1["new_rows"] == 375 + 361

    stored = load_symbol_parquet("RELIANCE-EQ", research_dir=research_dir)
    assert len(stored) == 736
    assert (stored["volume"].dropna() > 0).all()

    qual = analyze_symbol_quality(stored, "RELIANCE-EQ")
    assert qual["exact_375_sessions"] == 1
    assert qual["usable_300plus_sessions"] == 2
    assert qual["duplicate_timestamps"] == 0
    assert qual["live_overwrite_violations"] == 0

    # Resume run must make 0 additional API calls because state marked both chunks complete
    calls_before_resume = len(calls)
    res2 = run_historical_import(cfg, connector=fake_connect, sleep_fn=lambda _: None)
    assert len(calls) == calls_before_resume
    assert res2["new_rows"] == 0

    # Idempotent no-resume re-run must detect duplicates and keep exact row count 736
    cfg_no_resume = ImportConfig(
        symbols=["RELIANCE"],
        start_date=date(2026, 11, 1),
        end_date=date(2026, 11, 30),
        chunk_days=15,
        delay_seconds=0.0,
        rate_limit_cooldown_seconds=0.0,
        resume=False,
        min_free_disk_mb=50,
        research_dir=research_dir,
        log_file=log_file,
        master_file=master_file,
        equity_l_file=eq_file,
    )
    res3 = run_historical_import(cfg_no_resume, connector=fake_connect, sleep_fn=lambda _: None)
    assert res3["new_rows"] == 0
    assert res3["duplicates_skipped"] >= 736
    assert len(load_symbol_parquet("RELIANCE-EQ", research_dir=research_dir)) == 736

    state = load_import_state(research_dir)
    assert state["symbols"]["RELIANCE-EQ"]["last_completed_date"] == "2026-11-30"
    assert log_file.exists() and "API_OK" in log_file.read_text(encoding="utf-8")
    assert decoy_db.stat().st_mtime_ns == db_mtime_before


def test_disk_space_guard_aborts_before_login(tmp_path: Path):
    import pytest

    master_file, eq_file = _write_mock_master_and_equity(tmp_path)
    called = {"n": 0}

    def should_not_login():
        called["n"] += 1
        return {}

    cfg = ImportConfig(
        symbols=["RELIANCE"],
        start_date=date(2026, 11, 25),
        end_date=date(2026, 11, 30),
        min_free_disk_mb=999_999_999,
        research_dir=tmp_path / "research_data",
        log_file=tmp_path / "logs" / "guard.log",
        master_file=master_file,
        equity_l_file=eq_file,
    )
    with pytest.raises(RuntimeError, match="Insufficient disk space"):
        run_historical_import(cfg, connector=should_not_login)
    assert called["n"] == 0


def test_validator_distinguishes_full_375_cas_361_and_mid_session_gaps():
    full_day = date(2026, 12, 8)
    cas_day = date(2026, 12, 4)
    gapped_day = date(2026, 12, 3)

    rows_full = _make_session_rows(full_day, bars=375)

    # CAS session: 09:15..15:14 (360 bars) + 15:28 closing auction bar
    rows_cas = _make_session_rows(cas_day, bars=360)
    rows_cas.append([datetime(2026, 12, 4, 15, 28, tzinfo=IST).isoformat(), 1341.6, 1341.6, 1341.6, 1341.6, 1793518])

    # Mid-session gap: drop 11:00..11:04 from continuous window
    rows_gap = [
        r for r in _make_session_rows(gapped_day, bars=360)
        if "T11:00:00" not in r[0] and "T11:01:00" not in r[0] and "T11:02:00" not in r[0] and "T11:03:00" not in r[0] and "T11:04:00" not in r[0]
    ]

    df, audit = parse_angel_candle_rows(rows_full + rows_cas + rows_gap, symbol="RELIANCE-EQ", token="2885")
    assert audit["accepted_rows"] == 375 + 361 + 355
    qual = analyze_symbol_quality(df, "RELIANCE-EQ", market_dates_calendar=[gapped_day, cas_day, full_day])
    assert qual["sessions_present"] == 3
    assert qual["exact_375_sessions"] == 1
    assert qual["cas_closing_sessions"] == 1
    assert qual["continuous_360_sessions"] == 2
    assert qual["complete_sessions"] == 2
    assert qual["mid_session_gap_sessions_count"] == 1
    assert qual["continuous_missing_bars_total"] == 5
    assert qual["usable_300plus_sessions"] == 3


def test_strict_5min_derivation_excludes_incomplete_and_cas_buckets(tmp_path: Path):
    from app.research.resample import DERIVED_5MIN_SOURCE, derive_5min_from_1min_df, derive_all_5min_datasets
    from app.research.storage import upsert_partitioned_parquet

    day = date(2026, 12, 4)
    # Full 360 continuous bars (09:15..15:14) + 1 CAS closing bar (15:28) -> 72 complete 5m buckets + 1 excluded
    rows = _make_session_rows(day, bars=360, include_missing_vol_at=2)
    rows.append([datetime(2026, 12, 4, 15, 28, tzinfo=IST).isoformat(), 1341.6, 1341.6, 1341.6, 1341.6, 1793518])
    # Drop 09:22 so the 09:20 bucket has only 4/5 bars and must be excluded
    rows = [r for r in rows if "T09:22:00" not in r[0]]

    df_1m, _ = parse_angel_candle_rows(rows, symbol="RELIANCE-EQ", token="2885")
    src_dir = tmp_path / "nifty50_1min"
    out_dir = tmp_path / "nifty50_5min"
    upsert_partitioned_parquet(df_1m, research_dir=src_dir)

    df_5m, stats = derive_5min_from_1min_df(df_1m)
    assert stats["complete_5m_buckets"] == 71  # 72 - 1 (09:20 excluded)
    assert stats["incomplete_buckets_excluded"] == 2  # 09:20 (4/5) + 15:25 (1/5)
    assert (df_5m["constituent_bars"] == 5).all()
    assert (df_5m["source"] == DERIVED_5MIN_SOURCE).all()
    # 09:15 bucket had missing volume at 09:17 -> must stay pd.NA, not coerced
    assert pd.isna(df_5m.iloc[0]["volume"])
    # 09:20 bucket must not exist
    assert not any(t.strftime("%H:%M") == "09:20" for t in df_5m["exchange_timestamp"].dt.tz_convert(IST))

    summary = derive_all_5min_datasets(source_dir=src_dir, output_dir=out_dir, min_free_disk_mb=50)
    assert summary["symbols_count"] == 1
    assert summary["total_complete_5m_buckets"] == 71
