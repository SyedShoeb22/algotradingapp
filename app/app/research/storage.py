"""Partitioned Parquet storage and resumable state tracking for research OHLCV data.

Stores all research candles strictly under ``research_data/nifty50_1min/``:
- ``candles/symbol=<SYMBOL>/year=<YYYY>/month=<MM>/part-0.parquet``
- ``_state/import_state.json``
- ``_reports/``

Never accesses or modifies the production SQLite database.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from app.core.config import BASE_DIR

IST = ZoneInfo("Asia/Kolkata")
UTC = timezone.utc

DEFAULT_RESEARCH_DIR = BASE_DIR / "research_data" / "nifty50_1min"

PARQUET_SCHEMA = pa.schema(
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
        pa.field("imported_at", pa.timestamp("ns", tz="UTC"), nullable=False),
    ]
)


def ensure_research_dirs(research_dir: Path = DEFAULT_RESEARCH_DIR) -> dict[str, Path]:
    """Create isolated research subdirectories if missing and return paths."""
    candles_dir = research_dir / "candles"
    state_dir = research_dir / "_state"
    reports_dir = research_dir / "_reports"
    for path in (research_dir, candles_dir, state_dir, reports_dir):
        path.mkdir(parents=True, exist_ok=True)
    return {
        "root": research_dir,
        "candles": candles_dir,
        "state": state_dir,
        "reports": reports_dir,
        "state_file": state_dir / "import_state.json",
    }


def _normalize_schema_frame(df: pd.DataFrame) -> pd.DataFrame:
    """Align column ordering, dtypes, and timezones to ``PARQUET_SCHEMA``."""
    out = df.copy()
    ts = pd.to_datetime(out["exchange_timestamp"])
    if ts.dt.tz is None:
        ts = ts.dt.tz_localize(IST)
    else:
        ts = ts.dt.tz_convert(IST)
    out["exchange_timestamp"] = ts.astype("datetime64[ns, Asia/Kolkata]")

    imp = pd.to_datetime(out["imported_at"])
    if imp.dt.tz is None:
        imp = imp.dt.tz_localize(UTC)
    else:
        imp = imp.dt.tz_convert(UTC)
    out["imported_at"] = imp.astype("datetime64[ns, UTC]")

    for col in ("symbol", "token", "exchange", "interval", "source"):
        out[col] = out[col].astype(str)
    for col in ("open", "high", "low", "close"):
        out[col] = pd.to_numeric(out[col], errors="coerce").astype("float64")
    # Preserve nulls without turning missing historical volume into zero.
    out["volume"] = pd.to_numeric(out["volume"], errors="coerce").astype("Int64")

    return out[
        [
            "symbol",
            "token",
            "exchange",
            "interval",
            "exchange_timestamp",
            "open",
            "high",
            "low",
            "close",
            "volume",
            "source",
            "imported_at",
        ]
    ]


def upsert_partitioned_parquet(
    df: pd.DataFrame,
    research_dir: Path = DEFAULT_RESEARCH_DIR,
) -> dict[str, int]:
    """Write validated historical candles into symbol/year/month Parquet partitions.

    Idempotent and duplicate-safe:
    - Keyed on ``(symbol, exchange_timestamp)``.
    - Existing validated historical rows win over duplicate re-fetches.
    - Writes atomically via temp file + ``os.replace``.
    """
    dirs = ensure_research_dirs(research_dir)
    if df.empty:
        return {"written_rows": 0, "new_rows": 0, "duplicates_skipped": 0, "partitions": 0}

    norm = _normalize_schema_frame(df)
    norm = norm.drop_duplicates(subset=["symbol", "exchange_timestamp"], keep="first").copy()
    norm["_year"] = norm["exchange_timestamp"].dt.year
    norm["_month"] = norm["exchange_timestamp"].dt.month

    written_rows = 0
    new_rows = 0
    duplicates_skipped = 0
    partitions_touched = 0

    for (symbol, year, month), part_df in norm.groupby(["symbol", "_year", "_month"], sort=True):
        part_dir = dirs["candles"] / f"symbol={symbol}" / f"year={int(year)}" / f"month={int(month):02d}"
        part_dir.mkdir(parents=True, exist_ok=True)
        part_file = part_dir / "part-0.parquet"
        incoming = part_df.drop(columns=["_year", "_month"])

        if part_file.exists():
            existing_tbl = pq.read_table(part_file)
            existing = _normalize_schema_frame(existing_tbl.to_pandas())
            before_count = len(existing)
            existing_ts = set(existing["exchange_timestamp"].tolist())
            incoming_ts = set(incoming["exchange_timestamp"].tolist())
            duplicates_skipped += len(existing_ts & incoming_ts)

            combined = pd.concat([existing, incoming], ignore_index=True)
            combined = (
                combined.sort_values(["exchange_timestamp", "imported_at"], kind="mergesort")
                .drop_duplicates(subset=["symbol", "exchange_timestamp"], keep="first")
                .reset_index(drop=True)
            )
            new_rows += max(0, len(combined) - before_count)
        else:
            combined = incoming.sort_values("exchange_timestamp").reset_index(drop=True)
            new_rows += len(combined)

        table = pa.Table.from_pandas(combined, schema=PARQUET_SCHEMA, preserve_index=False)
        tmp_file = part_dir / f".part-0.{os.getpid()}.tmp.parquet"
        pq.write_table(table, tmp_file, compression="snappy")
        os.replace(tmp_file, part_file)

        written_rows += len(combined)
        partitions_touched += 1

    return {
        "written_rows": written_rows,
        "new_rows": new_rows,
        "duplicates_skipped": duplicates_skipped,
        "partitions": partitions_touched,
    }


def load_symbol_parquet(
    symbol: str,
    research_dir: Path = DEFAULT_RESEARCH_DIR,
) -> pd.DataFrame:
    """Read all partitioned Parquet files for one symbol sorted chronologically."""
    sym_dir = ensure_research_dirs(research_dir)["candles"] / f"symbol={symbol}"
    if not sym_dir.exists():
        return pd.DataFrame(columns=PARQUET_SCHEMA.names)

    files = sorted(sym_dir.rglob("*.parquet"))
    if not files:
        return pd.DataFrame(columns=PARQUET_SCHEMA.names)

    frames = [_normalize_schema_frame(pq.read_table(f).to_pandas()) for f in files]
    combined = pd.concat(frames, ignore_index=True)
    combined = (
        combined.sort_values(["exchange_timestamp", "imported_at"], kind="mergesort")
        .drop_duplicates(subset=["symbol", "exchange_timestamp"], keep="first")
        .reset_index(drop=True)
    )
    return combined


def list_stored_symbols(research_dir: Path = DEFAULT_RESEARCH_DIR) -> list[str]:
    """Return sorted symbol names currently persisted in the Parquet candles directory."""
    candles_dir = ensure_research_dirs(research_dir)["candles"]
    symbols = []
    for entry in sorted(candles_dir.iterdir()):
        if entry.is_dir() and entry.name.startswith("symbol=") and any(entry.rglob("*.parquet")):
            symbols.append(entry.name.split("symbol=", 1)[1])
    return symbols


def load_import_state(research_dir: Path = DEFAULT_RESEARCH_DIR) -> dict[str, Any]:
    """Load resumable checkpoint state JSON."""
    state_file = ensure_research_dirs(research_dir)["state_file"]
    if not state_file.exists():
        return {"symbols": {}, "updated_at_utc": None}
    try:
        return json.loads(state_file.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {"symbols": {}, "updated_at_utc": None}


def save_import_state(state: dict[str, Any], research_dir: Path = DEFAULT_RESEARCH_DIR) -> Path:
    """Atomically persist resumable checkpoint state JSON."""
    state_file = ensure_research_dirs(research_dir)["state_file"]
    state["updated_at_utc"] = datetime.now(UTC).isoformat()
    tmp = state_file.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, state_file)
    return state_file
