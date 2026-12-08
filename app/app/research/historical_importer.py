"""Isolated Angel One SmartAPI REST historical ONE_MINUTE importer for Nifty 50.

Safety guarantees:
- Uses ONLY SmartConnect REST ``getCandleData`` from a single login session.
- Never opens a WebSocket connection or touches ``angel_one_ws.lock``.
- Never places, modifies, or cancels broker orders.
- Never writes to ``algo_trading.db`` or modifies candidates/strategy files.
"""

from __future__ import annotations

import argparse
import json
import logging
import shutil
import sys
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

from app.core.config import BASE_DIR, SCRIP_MASTER_FILE
from app.research.nifty50 import resolve_nifty50_universe
from app.research.storage import (
    DEFAULT_RESEARCH_DIR,
    ensure_research_dirs,
    list_stored_symbols,
    load_import_state,
    load_symbol_parquet,
    save_import_state,
    upsert_partitioned_parquet,
)
from app.research.validator import (
    HISTORICAL_SOURCE_NAME,
    analyze_symbol_quality,
    parse_angel_candle_rows,
)

IST = ZoneInfo("Asia/Kolkata")
UTC = timezone.utc

DEFAULT_LOG_FILE = BASE_DIR / "logs" / "research_historical_import.log"

_RATE_LIMIT_MARKERS = ("access rate", "exceeding access", "too many", "rate limit", "429", "ab1021")
_AUTH_EXPIRED_MARKERS = ("invalid token", "session expired", "unauthorized", "jwt", "ag8001", "ag8002", "ab1010", "401")


@dataclass
class ImportConfig:
    """Configuration for safe, chunked, resumable REST historical import."""

    symbols: list[str] | None = None
    days: int = 90
    start_date: date | None = None
    end_date: date | None = None
    chunk_days: int = 20
    delay_seconds: float = 3.0
    rate_limit_cooldown_seconds: float = 45.0
    max_retries: int = 3
    max_consecutive_throttles: int = 3
    min_free_disk_mb: int = 500
    resume: bool = True
    research_dir: Path = DEFAULT_RESEARCH_DIR
    log_file: Path = DEFAULT_LOG_FILE
    master_file: Path = SCRIP_MASTER_FILE
    equity_l_file: Path = BASE_DIR / "data" / "EQUITY_L.csv"


@dataclass
class ChunkSpec:
    """One inclusive date-range slice for ``ONE_MINUTE`` REST fetching."""

    start_date: date
    end_date: date

    @property
    def key(self) -> str:
        return f"{self.start_date.isoformat()}__{self.end_date.isoformat()}"

    @property
    def fromdate_str(self) -> str:
        return f"{self.start_date.isoformat()} 09:15"

    @property
    def todate_str(self) -> str:
        return f"{self.end_date.isoformat()} 15:30"


def _build_file_logger(log_file: Path) -> logging.Logger:
    log_file.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger(f"research.importer.{log_file}")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    if not logger.handlers:
        handler = logging.FileHandler(log_file, encoding="utf-8")
        formatter = logging.Formatter("%(asctime)s | %(levelname)s | %(message)s")
        handler.setFormatter(formatter)
        logger.addHandler(handler)
    return logger


def build_date_chunks(
    start_date: date,
    end_date: date,
    chunk_days: int = 20,
) -> list[ChunkSpec]:
    """Split ``[start_date, end_date]`` into <= ``chunk_days`` calendar-day chunks.

    Enforces <= 25 calendar days so every chunk stays safely beneath Angel One's
    30-day / 8,000-record ``ONE_MINUTE`` limit.
    """
    if chunk_days < 1 or chunk_days > 25:
        raise ValueError("chunk_days must be between 1 and 25 to respect Angel One ONE_MINUTE limits.")
    if end_date < start_date:
        raise ValueError(f"end_date ({end_date}) cannot be earlier than start_date ({start_date}).")

    chunks: list[ChunkSpec] = []
    cursor = start_date
    step = timedelta(days=chunk_days - 1)
    while cursor <= end_date:
        chunk_end = min(end_date, cursor + step)
        chunks.append(ChunkSpec(start_date=cursor, end_date=chunk_end))
        cursor = chunk_end + timedelta(days=1)
    return chunks


def resolve_date_bounds(config: ImportConfig, now_ist: datetime | None = None) -> tuple[date, date]:
    """Resolve effective ``[start_date, end_date]`` bounds in IST."""
    ref = now_ist or datetime.now(IST)
    if config.end_date is not None:
        end_d = config.end_date
    else:
        # Before market close (15:35 IST), default end date to yesterday so only completed sessions are pulled.
        end_d = ref.date() if (ref.hour, ref.minute) >= (15, 35) else (ref.date() - timedelta(days=1))

    if config.start_date is not None:
        start_d = config.start_date
    else:
        start_d = end_d - timedelta(days=max(1, config.days) - 1)
    return start_d, end_d


def check_free_disk_space_mb(path: Path) -> float:
    """Return free disk space in MiB for the filesystem hosting ``path``."""
    target = path if path.exists() else path.parent
    while not target.exists() and target != target.parent:
        target = target.parent
    usage = shutil.disk_usage(target)
    return usage.free / (1024 * 1024)


def estimate_import_plan(config: ImportConfig) -> dict[str, Any]:
    """Estimate exact symbols, remaining chunks, request count, and duration without API calls."""
    universe = resolve_nifty50_universe(
        symbols=config.symbols,
        master_file=config.master_file,
        equity_l_file=config.equity_l_file,
    )
    start_d, end_d = resolve_date_bounds(config)
    chunks = build_date_chunks(start_d, end_d, chunk_days=config.chunk_days)
    state = load_import_state(config.research_dir) if config.resume else {"symbols": {}}

    per_symbol = []
    total_pending_requests = 0
    for inst in universe["instruments"]:
        sym = inst["symbol"]
        sym_state = state.get("symbols", {}).get(sym, {})
        completed = set(sym_state.get("completed_chunks", [])) if config.resume else set()
        pending_chunks = [c.key for c in chunks if c.key not in completed]
        total_pending_requests += len(pending_chunks)
        per_symbol.append(
            {
                "symbol": sym,
                "token": inst["token"],
                "total_chunks": len(chunks),
                "completed_chunks": len(completed),
                "pending_chunks": len(pending_chunks),
                "last_completed_date": sym_state.get("last_completed_date"),
            }
        )

    est_seconds = round(total_pending_requests * (config.delay_seconds + 0.5), 1)
    free_mb = round(check_free_disk_space_mb(config.research_dir), 1)

    return {
        "start_date": start_d.isoformat(),
        "end_date": end_d.isoformat(),
        "chunk_days": config.chunk_days,
        "chunks_per_symbol": len(chunks),
        "symbols_resolved": universe["resolved_count"],
        "resolution_errors": universe["errors"],
        "total_pending_requests": total_pending_requests,
        "delay_seconds": config.delay_seconds,
        "estimated_duration_seconds": est_seconds,
        "estimated_duration_minutes": round(est_seconds / 60.0, 2),
        "free_disk_mb": free_mb,
        "min_free_disk_mb": config.min_free_disk_mb,
        "disk_ok": free_mb >= config.min_free_disk_mb,
        "per_symbol": per_symbol,
    }


def _default_connector():
    from app.broker.angel_one import connect_angel_one

    return connect_angel_one()


def _is_marker_match(text: str, markers: tuple[str, ...]) -> bool:
    low = text.lower()
    return any(m in low for m in markers)


def run_historical_import(
    config: ImportConfig,
    *,
    connector: Callable[[], dict[str, Any]] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Run resumable REST historical import for the configured Nifty 50 symbols."""
    ensure_research_dirs(config.research_dir)
    logger = _build_file_logger(config.log_file)

    free_mb = check_free_disk_space_mb(config.research_dir)
    if free_mb < config.min_free_disk_mb:
        msg = f"Insufficient disk space: {free_mb:.1f} MiB free < minimum {config.min_free_disk_mb} MiB."
        logger.error(msg)
        raise RuntimeError(msg)

    universe = resolve_nifty50_universe(
        symbols=config.symbols,
        master_file=config.master_file,
        equity_l_file=config.equity_l_file,
    )
    if universe["errors"]:
        msg = f"Instrument verification errors: {universe['errors']}"
        logger.error(msg)
        raise ValueError(msg)

    start_d, end_d = resolve_date_bounds(config)
    chunks = build_date_chunks(start_d, end_d, chunk_days=config.chunk_days)
    state = load_import_state(config.research_dir)
    symbols_state: dict[str, Any] = state.setdefault("symbols", {})

    connect_fn = connector or _default_connector
    session = connect_fn()
    smart_api = session["smart_api"]
    logger.info(
        "SESSION_START client=%s symbols=%d range=%s..%s chunk_days=%d delay=%.2fs resume=%s free_mb=%.1f",
        session.get("client_code", "unknown"),
        len(universe["instruments"]),
        start_d.isoformat(),
        end_d.isoformat(),
        config.chunk_days,
        config.delay_seconds,
        config.resume,
        free_mb,
    )
    # Give SmartAPI rate-limit bucket brief breathing room right after generateSession + getProfile.
    if config.delay_seconds > 0:
        sleep_fn(min(config.delay_seconds, 3.0))

    total_api_calls = 0
    total_accepted_rows = 0
    total_new_rows = 0
    total_duplicates_skipped = 0
    consecutive_throttles = 0
    aborted_reason: str | None = None
    chunk_summaries: list[dict[str, Any]] = []

    for inst in universe["instruments"]:
        sym = inst["symbol"]
        token = inst["token"]
        sym_state = symbols_state.setdefault(
            sym,
            {
                "token": token,
                "completed_chunks": [],
                "last_completed_date": None,
                "last_imported_at_utc": None,
                "rows_imported_total": 0,
            },
        )
        completed_set = set(sym_state.get("completed_chunks", []))

        for chunk in chunks:
            if config.resume and chunk.key in completed_set:
                logger.info("SKIP_RESUMED symbol=%s token=%s chunk=%s", sym, token, chunk.key)
                continue

            cur_free = check_free_disk_space_mb(config.research_dir)
            if cur_free < config.min_free_disk_mb:
                aborted_reason = f"Storage guard triggered mid-import ({cur_free:.1f} MiB free)."
                logger.error(aborted_reason)
                break

            params = {
                "exchange": "NSE",
                "symboltoken": token,
                "interval": "ONE_MINUTE",
                "fromdate": chunk.fromdate_str,
                "todate": chunk.todate_str,
            }

            raw_rows: list[list[Any]] | None = None
            last_error: str | None = None
            reauthed_this_chunk = False
            throttled_this_chunk = False

            for attempt in range(1, config.max_retries + 2):
                t0 = time.monotonic()
                total_api_calls += 1
                try:
                    resp = smart_api.getCandleData(params)
                    latency_ms = round((time.monotonic() - t0) * 1000.0, 1)

                    if isinstance(resp, dict) and resp.get("status") is True:
                        raw_rows = resp.get("data") or []
                        logger.info(
                            "API_OK symbol=%s token=%s from=%s to=%s attempt=%d rows=%d latency_ms=%.1f",
                            sym, token, chunk.fromdate_str, chunk.todate_str, attempt, len(raw_rows), latency_ms,
                        )
                        consecutive_throttles = 0
                        throttled_this_chunk = False
                        break

                    msg = str(resp.get("message", "Unknown API response")) if isinstance(resp, dict) else str(resp)
                    err_code = str(resp.get("errorcode", "")) if isinstance(resp, dict) else ""
                    combined_err = f"{err_code} {msg}".strip()
                    last_error = combined_err
                    logger.warning(
                        "API_WARN symbol=%s token=%s from=%s to=%s attempt=%d latency_ms=%.1f err=%s",
                        sym, token, chunk.fromdate_str, chunk.todate_str, attempt, latency_ms, combined_err,
                    )

                    if _is_marker_match(combined_err, _AUTH_EXPIRED_MARKERS) and not reauthed_this_chunk:
                        reauthed_this_chunk = True
                        logger.warning("AUTH_REFRESH triggered for symbol=%s chunk=%s", sym, chunk.key)
                        sleep_fn(2.0)
                        session = connect_fn()
                        smart_api = session["smart_api"]
                        sleep_fn(min(config.delay_seconds, 3.0))
                        continue

                    if _is_marker_match(combined_err, _RATE_LIMIT_MARKERS):
                        throttled_this_chunk = True
                        wait_s = config.rate_limit_cooldown_seconds * attempt
                        logger.warning("THROTTLE_WAIT symbol=%s chunk=%s wait_s=%.1f", sym, chunk.key, wait_s)
                        if attempt <= config.max_retries:
                            sleep_fn(wait_s)
                            continue
                        break

                    if attempt <= config.max_retries:
                        sleep_fn(2.0 * (2 ** (attempt - 1)))
                        continue
                    break

                except Exception as exc:  # noqa: BLE001
                    latency_ms = round((time.monotonic() - t0) * 1000.0, 1)
                    err_text = str(exc)
                    last_error = err_text
                    logger.warning(
                        "API_EXC symbol=%s token=%s from=%s to=%s attempt=%d latency_ms=%.1f exc=%s",
                        sym, token, chunk.fromdate_str, chunk.todate_str, attempt, latency_ms, err_text,
                    )

                    if _is_marker_match(err_text, _AUTH_EXPIRED_MARKERS) and not reauthed_this_chunk:
                        reauthed_this_chunk = True
                        logger.warning("AUTH_REFRESH on exception for symbol=%s chunk=%s", sym, chunk.key)
                        sleep_fn(2.0)
                        session = connect_fn()
                        smart_api = session["smart_api"]
                        sleep_fn(min(config.delay_seconds, 3.0))
                        continue

                    if _is_marker_match(err_text, _RATE_LIMIT_MARKERS):
                        throttled_this_chunk = True
                        wait_s = config.rate_limit_cooldown_seconds * attempt
                        logger.warning("THROTTLE_WAIT symbol=%s chunk=%s wait_s=%.1f", sym, chunk.key, wait_s)
                        if attempt <= config.max_retries:
                            sleep_fn(wait_s)
                            continue
                        break

                    if attempt <= config.max_retries:
                        sleep_fn(2.0 * (2 ** (attempt - 1)))
                        continue
                    break

            if raw_rows is None:
                if throttled_this_chunk:
                    consecutive_throttles += 1
                else:
                    consecutive_throttles += 1
                logger.error("CHUNK_FAILED symbol=%s chunk=%s err=%s", sym, chunk.key, last_error)
                chunk_summaries.append(
                    {"symbol": sym, "chunk": chunk.key, "status": "FAILED", "error": last_error}
                )
                if consecutive_throttles >= config.max_consecutive_throttles:
                    aborted_reason = (
                        f"Stopped safely after {consecutive_throttles} consecutive failed/throttled chunks "
                        f"(last error: {last_error}). Run with --resume to continue."
                    )
                    logger.error(aborted_reason)
                    break
                continue

            parsed_df, audit = parse_angel_candle_rows(
                raw_rows,
                symbol=sym,
                token=token,
                exchange="NSE",
                interval="ONE_MINUTE",
                source=HISTORICAL_SOURCE_NAME,
            )
            storage_res = upsert_partitioned_parquet(parsed_df, research_dir=config.research_dir)
            total_accepted_rows += audit["accepted_rows"]
            total_new_rows += storage_res["new_rows"]
            total_duplicates_skipped += storage_res["duplicates_skipped"] + audit["duplicate_timestamps"]

            completed_set.add(chunk.key)
            sym_state["completed_chunks"] = sorted(completed_set)
            prev_last = sym_state.get("last_completed_date")
            if prev_last is None or chunk.end_date.isoformat() > prev_last:
                sym_state["last_completed_date"] = chunk.end_date.isoformat()
            sym_state["last_imported_at_utc"] = datetime.now(UTC).isoformat()
            sym_state["rows_imported_total"] = int(sym_state.get("rows_imported_total", 0)) + storage_res["new_rows"]
            save_import_state(state, research_dir=config.research_dir)

            chunk_summaries.append(
                {
                    "symbol": sym,
                    "chunk": chunk.key,
                    "status": "OK",
                    "raw_rows": audit["raw_rows"],
                    "accepted_rows": audit["accepted_rows"],
                    "new_rows": storage_res["new_rows"],
                    "duplicates_skipped": storage_res["duplicates_skipped"],
                    "audit": audit,
                }
            )

            if config.delay_seconds > 0:
                sleep_fn(config.delay_seconds)

        if aborted_reason:
            break

    save_import_state(state, research_dir=config.research_dir)
    reports = generate_research_reports(
        research_dir=config.research_dir,
        symbols=[i["symbol"] for i in universe["instruments"]],
    )

    return {
        "status": "ABORTED_SAFE" if aborted_reason else "COMPLETED",
        "aborted_reason": aborted_reason,
        "date_range": f"{start_d.isoformat()}..{end_d.isoformat()}",
        "api_calls": total_api_calls,
        "accepted_rows": total_accepted_rows,
        "new_rows": total_new_rows,
        "duplicates_skipped": total_duplicates_skipped,
        "chunk_summaries": chunk_summaries,
        "reports": reports,
    }


def generate_research_reports(
    research_dir: Path = DEFAULT_RESEARCH_DIR,
    symbols: list[str] | None = None,
) -> dict[str, Any]:
    """Generate per-symbol coverage & data-quality reports from stored Parquet files."""
    dirs = ensure_research_dirs(research_dir)
    target_symbols = symbols or list_stored_symbols(research_dir)

    # Derive global observed weekday market calendar across stored symbols
    per_symbol_dfs = {sym: load_symbol_parquet(sym, research_dir) for sym in target_symbols}
    observed_dates: set[date] = set()
    for df in per_symbol_dfs.values():
        if not df.empty:
            ts = df["exchange_timestamp"].dt.tz_convert(IST)
            observed_dates.update(d for d, wd in zip(ts.dt.date, ts.dt.day_of_week) if wd < 5)
    market_cal = sorted(observed_dates) if observed_dates else None

    symbol_reports = [
        analyze_symbol_quality(per_symbol_dfs[sym], sym, market_dates_calendar=market_cal)
        for sym in target_symbols
    ]

    coverage_payload = {
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "research_dir": str(research_dir),
        "symbols_count": len(symbol_reports),
        "market_dates_observed": len(market_cal) if market_cal else 0,
        "symbols": [
            {
                "symbol": r["symbol"],
                "total_rows": r["total_rows"],
                "first_timestamp_ist": r["first_timestamp_ist"],
                "last_timestamp_ist": r["last_timestamp_ist"],
                "sessions_present": r["sessions_present"],
                "exact_375_sessions": r["exact_375_sessions"],
                "continuous_360_sessions": r["continuous_360_sessions"],
                "cas_closing_sessions": r["cas_closing_sessions"],
                "complete_sessions": r["complete_sessions"],
                "mid_session_gap_sessions_count": r["mid_session_gap_sessions_count"],
                "usable_300plus_sessions": r["usable_300plus_sessions"],
                "incomplete_sessions_count": r["incomplete_sessions_count"],
                "missing_market_dates_count": r["missing_market_dates_count"],
                "total_volume": r["total_volume"],
            }
            for r in symbol_reports
        ],
    }

    quality_payload = {
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "research_dir": str(research_dir),
        "symbols": symbol_reports,
    }

    cov_json = dirs["reports"] / "coverage_report.json"
    qual_json = dirs["reports"] / "data_quality_report.json"
    cov_md = dirs["reports"] / "coverage_report.md"
    qual_md = dirs["reports"] / "data_quality_report.md"

    cov_json.write_text(json.dumps(coverage_payload, indent=2), encoding="utf-8")
    qual_json.write_text(json.dumps(quality_payload, indent=2), encoding="utf-8")

    # Render concise Markdown tables
    cov_lines = [
        "# Research Parquet Coverage Report",
        "",
        f"Generated: `{coverage_payload['generated_at_utc']}`",
        "",
        "| Symbol | Rows | Sessions | Exact 375 | CAS 360+Close | Mid-Gap Sessions | Usable >=300 | Incomplete | Missing Dates | First IST | Last IST | Total Volume |",
        "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :--- | :--- | ---: |",
    ]
    for s in coverage_payload["symbols"]:
        cov_lines.append(
            f"| `{s['symbol']}` | {s['total_rows']} | {s['sessions_present']} | "
            f"{s['exact_375_sessions']} | {s['cas_closing_sessions']} | "
            f"{s['mid_session_gap_sessions_count']} | {s['usable_300plus_sessions']} | "
            f"{s['incomplete_sessions_count']} | {s['missing_market_dates_count']} | "
            f"{s['first_timestamp_ist'] or '-'} | {s['last_timestamp_ist'] or '-'} | {s['total_volume']:,} |"
        )
    cov_md.write_text("\n".join(cov_lines) + "\n", encoding="utf-8")

    qual_lines = [
        "# Research Parquet Data Quality Report",
        "",
        f"Generated: `{quality_payload['generated_at_utc']}`",
        "",
        "| Symbol | Dups | Bad OHLC | Off-Hrs/Wknd | Missing Vol | Neg Vol | Zero Vol | Nonzero Vol | Live Overwrite Violations |",
        "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for q in symbol_reports:
        qual_lines.append(
            f"| `{q['symbol']}` | {q['duplicate_timestamps']} | {q['invalid_ohlc_count']} | "
            f"{q['off_hours_or_weekend_count']} | {q['missing_volume_count']} | "
            f"{q['negative_volume_count']} | {q['zero_volume_count']} | "
            f"{q['nonzero_volume_count']} | {q['live_overwrite_violations']} |"
        )
    qual_md.write_text("\n".join(qual_lines) + "\n", encoding="utf-8")

    return {
        "coverage_json": str(cov_json),
        "coverage_md": str(cov_md),
        "quality_json": str(qual_json),
        "quality_md": str(qual_md),
        "coverage": coverage_payload,
        "quality": quality_payload,
    }


def _parse_date_arg(val: str | None) -> date | None:
    return date.fromisoformat(val) if val else None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.research.historical_importer",
        description="Isolated Angel One REST ONE_MINUTE historical importer for Nifty 50 research",
    )
    parser.add_argument("--symbol", "-s", action="append", default=None, help="Single/multiple Nifty 50 symbols")
    parser.add_argument("--all-nifty50", action="store_true", help="Explicitly target all 50 Nifty 50 symbols")
    parser.add_argument("--days", type=int, default=90, help="Lookback calendar days (default: 90)")
    parser.add_argument("--start-date", default=None, help="Explicit start date YYYY-MM-DD (IST)")
    parser.add_argument("--end-date", default=None, help="Explicit end date YYYY-MM-DD (IST)")
    parser.add_argument("--chunk-days", type=int, default=20, help="Calendar days per REST call (1-25)")
    parser.add_argument("--delay", type=float, default=3.0, help="Seconds to sleep between API calls")
    parser.add_argument("--no-resume", action="store_true", help="Ignore prior chunk checkpoints")
    parser.add_argument("--plan", action="store_true", help="Show request count & duration plan only (no API calls)")
    parser.add_argument("--report-only", action="store_true", help="Regenerate Parquet reports without API calls")
    parser.add_argument("--research-dir", default=None, help="Override research dataset output directory")
    parser.add_argument("--log-file", default=None, help="Override importer log file path")
    args = parser.parse_args(argv)

    research_dir = Path(args.research_dir) if args.research_dir else DEFAULT_RESEARCH_DIR
    log_file = Path(args.log_file) if args.log_file else DEFAULT_LOG_FILE

    if args.report_only:
        res = generate_research_reports(research_dir=research_dir)
        print(json.dumps(res["coverage"], indent=2))
        return 0

    if not args.symbol and not args.all_nifty50:
        parser.error("Specify --symbol <SYM> (for targeted test) or --all-nifty50 (with --plan or explicit import).")

    cfg = ImportConfig(
        symbols=None if args.all_nifty50 else args.symbol,
        days=args.days,
        start_date=_parse_date_arg(args.start_date),
        end_date=_parse_date_arg(args.end_date),
        chunk_days=args.chunk_days,
        delay_seconds=args.delay,
        resume=not args.no_resume,
        research_dir=research_dir,
        log_file=log_file,
    )

    plan = estimate_import_plan(cfg)
    if args.plan:
        print(json.dumps(plan, indent=2))
        return 0

    if args.all_nifty50 and plan["total_pending_requests"] > 20:
        print(
            f"[PLAN] Nifty 50 pending requests={plan['total_pending_requests']}, "
            f"est={plan['estimated_duration_minutes']} min, free_disk={plan['free_disk_mb']} MiB"
        )

    result = run_historical_import(cfg)
    print(json.dumps({k: v for k, v in result.items() if k != "reports"}, indent=2, default=str))
    return 0 if result["status"] == "COMPLETED" else 2


if __name__ == "__main__":
    sys.exit(main())
