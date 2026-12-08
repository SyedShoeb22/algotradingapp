"""Strict 5-minute OHLCV derivation from validated 1-minute research Parquet candles.

Guarantees:
- Reads only from ``research_data/nifty50_1min/`` (never touches production SQLite).
- Writes only to ``research_data/nifty50_5min/`` via atomic temp-file replacement.
- Emits a 5-minute bucket ONLY when all 5 contiguous 1-minute constituent bars exist.
- Never fabricates, interpolates, or forward-fills missing bars (including CAS closing bars).
- Preserves null volume as ``pd.NA`` if any constituent 1-minute bar lacks volume.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from datetime import datetime, time as dt_time, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from app.core.config import BASE_DIR
from app.research.storage import DEFAULT_RESEARCH_DIR, list_stored_symbols, load_symbol_parquet
from app.research.validator import HISTORICAL_SOURCE_NAME

IST = ZoneInfo("Asia/Kolkata")
UTC = timezone.utc

DEFAULT_5MIN_DIR = BASE_DIR / "research_data" / "nifty50_5min"
DERIVED_5MIN_SOURCE = "derived_from_angelone_rest_1min"
MARKET_OPEN_TIME = dt_time(9, 15)
LAST_5MIN_BUCKET_TIME = dt_time(15, 25)

PARQUET_5MIN_SCHEMA = pa.schema(
    [
        pa.field("symbol", pa.string(), nullable=False),
        pa.field("token", pa.string(), nullable=False),
        pa.field("exchange", pa.string(), nullable=False),
        pa.field("interval", pa.string(), nullable=False),
        pa.field("exchange_timestamp", pa.timestamp("ns", tz="Asia/Kolkata"), nullable=False),
        pa.field("open", pa.float64(), nullable=False),
        pa.field("high", pa.float64(), nullable=False),
        pa.field("low", pa.float64(), nullable=False),
        pa.field("close", pa.float64(), nullable=False),
        pa.field("volume", pa.int64(), nullable=True),
        pa.field("source", pa.string(), nullable=False),
        pa.field("constituent_bars", pa.int8(), nullable=False),
        pa.field("derived_at", pa.timestamp("ns", tz="UTC"), nullable=False),
    ]
)


def derive_5min_from_1min_df(
    df_1m: pd.DataFrame,
    *,
    derived_at: datetime | None = None,
) -> tuple[pd.DataFrame, dict[str, int]]:
    """Resample validated 1-minute candles into complete 5/5 5-minute buckets."""
    stats = {
        "input_1m_rows": len(df_1m),
        "buckets_seen": 0,
        "complete_5m_buckets": 0,
        "incomplete_buckets_excluded": 0,
        "null_volume_buckets": 0,
    }
    if df_1m.empty:
        return pd.DataFrame(columns=PARQUET_5MIN_SCHEMA.names), stats

    work = df_1m.copy()
    work = work[work["source"].astype(str) == HISTORICAL_SOURCE_NAME].copy()
    if work.empty:
        return pd.DataFrame(columns=PARQUET_5MIN_SCHEMA.names), stats

    ts = pd.to_datetime(work["exchange_timestamp"])
    if ts.dt.tz is None:
        ts = ts.dt.tz_localize(IST)
    else:
        ts = ts.dt.tz_convert(IST)
    work["_ts"] = ts
    work = work.sort_values("_ts").drop_duplicates(subset=["symbol", "_ts"], keep="first")

    # Keep only NSE weekday market hours
    t_only = work["_ts"].dt.time
    wd = work["_ts"].dt.day_of_week
    work = work[(wd < 5) & (t_only >= MARKET_OPEN_TIME) & (t_only <= dt_time(15, 29))].copy()
    if work.empty:
        return pd.DataFrame(columns=PARQUET_5MIN_SCHEMA.names), stats

    work["_bucket"] = work["_ts"].dt.floor("5min")
    work["_date"] = work["_ts"].dt.date

    derived_ts = derived_at or datetime.now(UTC)
    if derived_ts.tzinfo is None:
        derived_ts = derived_ts.replace(tzinfo=UTC)

    records: list[dict[str, Any]] = []
    for (sym, _d, bucket), grp in work.groupby(["symbol", "_date", "_bucket"], sort=True):
        stats["buckets_seen"] += 1
        b_time = bucket.time().replace(tzinfo=None)
        if not (MARKET_OPEN_TIME <= b_time <= LAST_5MIN_BUCKET_TIME):
            stats["incomplete_buckets_excluded"] += 1
            continue

        grp_sorted = grp.sort_values("_ts")
        expected_ts = [bucket + pd.Timedelta(minutes=i) for i in range(5)]
        if len(grp_sorted) != 5 or grp_sorted["_ts"].tolist() != expected_ts:
            stats["incomplete_buckets_excluded"] += 1
            continue

        vols = pd.to_numeric(grp_sorted["volume"], errors="coerce")
        if vols.isna().any():
            vol_val: int | pd.NAType = pd.NA
            stats["null_volume_buckets"] += 1
        else:
            vol_val = int(vols.sum())

        records.append(
            {
                "symbol": str(sym),
                "token": str(grp_sorted["token"].iloc[0]),
                "exchange": str(grp_sorted["exchange"].iloc[0]),
                "interval": "FIVE_MINUTE",
                "exchange_timestamp": bucket,
                "open": float(grp_sorted["open"].iloc[0]),
                "high": float(grp_sorted["high"].max()),
                "low": float(grp_sorted["low"].min()),
                "close": float(grp_sorted["close"].iloc[-1]),
                "volume": vol_val,
                "source": DERIVED_5MIN_SOURCE,
                "constituent_bars": 5,
                "derived_at": derived_ts,
            }
        )
        stats["complete_5m_buckets"] += 1

    if not records:
        return pd.DataFrame(columns=PARQUET_5MIN_SCHEMA.names), stats

    out = pd.DataFrame(records)
    out["exchange_timestamp"] = pd.to_datetime(out["exchange_timestamp"]).dt.tz_convert(IST).astype("datetime64[ns, Asia/Kolkata]")
    out["derived_at"] = pd.to_datetime(out["derived_at"]).dt.tz_convert(UTC).astype("datetime64[ns, UTC]")
    out["volume"] = pd.array(out["volume"].tolist(), dtype="Int64")
    out["constituent_bars"] = out["constituent_bars"].astype("int8")
    return out[PARQUET_5MIN_SCHEMA.names], stats


def write_5min_partitioned_parquet(
    df_5m: pd.DataFrame,
    output_dir: Path = DEFAULT_5MIN_DIR,
) -> dict[str, int]:
    """Atomically persist derived 5-minute candles partitioned by symbol/year/month."""
    candles_dir = output_dir / "candles"
    candles_dir.mkdir(parents=True, exist_ok=True)
    if df_5m.empty:
        return {"written_rows": 0, "partitions": 0}

    work = df_5m.copy()
    work["_year"] = work["exchange_timestamp"].dt.year
    work["_month"] = work["exchange_timestamp"].dt.month

    written_rows = 0
    partitions = 0
    for (symbol, year, month), part_df in work.groupby(["symbol", "_year", "_month"], sort=True):
        part_dir = candles_dir / f"symbol={symbol}" / f"year={int(year)}" / f"month={int(month):02d}"
        part_dir.mkdir(parents=True, exist_ok=True)
        part_file = part_dir / "part-0.parquet"
        payload = part_df.drop(columns=["_year", "_month"]).sort_values("exchange_timestamp").reset_index(drop=True)
        table = pa.Table.from_pandas(payload, schema=PARQUET_5MIN_SCHEMA, preserve_index=False)
        tmp_file = part_dir / f".part-0.{os.getpid()}.tmp.parquet"
        pq.write_table(table, tmp_file, compression="snappy")
        os.replace(tmp_file, part_file)
        written_rows += len(payload)
        partitions += 1

    return {"written_rows": written_rows, "partitions": partitions}


def derive_all_5min_datasets(
    *,
    source_dir: Path = DEFAULT_RESEARCH_DIR,
    output_dir: Path = DEFAULT_5MIN_DIR,
    symbols: list[str] | None = None,
    min_free_disk_mb: int = 500,
) -> dict[str, Any]:
    """Derive 5-minute Parquet datasets for all stored 1-minute symbols."""
    output_dir.mkdir(parents=True, exist_ok=True)
    free_mb = shutil.disk_usage(output_dir).free / (1024 * 1024)
    if free_mb < min_free_disk_mb:
        raise RuntimeError(f"Insufficient disk space for 5-min derivation: {free_mb:.1f} MiB < {min_free_disk_mb} MiB.")

    target_symbols = symbols or list_stored_symbols(source_dir)
    reports_dir = output_dir / "_reports"
    reports_dir.mkdir(parents=True, exist_ok=True)

    per_symbol: list[dict[str, Any]] = []
    total_complete = 0
    total_excluded = 0
    for sym in target_symbols:
        df_1m = load_symbol_parquet(sym, research_dir=source_dir)
        df_5m, stats = derive_5min_from_1min_df(df_1m)
        write_res = write_5min_partitioned_parquet(df_5m, output_dir=output_dir)
        total_complete += stats["complete_5m_buckets"]
        total_excluded += stats["incomplete_buckets_excluded"]
        per_symbol.append(
            {
                "symbol": sym,
                "input_1m_rows": stats["input_1m_rows"],
                "complete_5m_buckets": stats["complete_5m_buckets"],
                "incomplete_buckets_excluded": stats["incomplete_buckets_excluded"],
                "null_volume_buckets": stats["null_volume_buckets"],
                "written_rows": write_res["written_rows"],
                "partitions": write_res["partitions"],
            }
        )

    summary = {
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "source_dir": str(source_dir),
        "output_dir": str(output_dir),
        "symbols_count": len(per_symbol),
        "total_complete_5m_buckets": total_complete,
        "total_incomplete_buckets_excluded": total_excluded,
        "symbols": per_symbol,
    }
    (reports_dir / "resampling_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.research.resample")
    parser.add_argument("--symbol", "-s", action="append", default=None)
    parser.add_argument("--source-dir", default=None)
    parser.add_argument("--output-dir", default=None)
    args = parser.parse_args(argv)

    summary = derive_all_5min_datasets(
        source_dir=Path(args.source_dir) if args.source_dir else DEFAULT_RESEARCH_DIR,
        output_dir=Path(args.output_dir) if args.output_dir else DEFAULT_5MIN_DIR,
        symbols=args.symbol,
    )
    print(json.dumps({k: v for k, v in summary.items() if k != "symbols"}, indent=2))
    print(f"Derived symbols={summary['symbols_count']} complete_5m_buckets={summary['total_complete_5m_buckets']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
