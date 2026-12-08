"""Validation and data-quality diagnostics for historical 1-minute NSE candles."""

from __future__ import annotations

from datetime import date, datetime, time as dt_time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd

IST = ZoneInfo("Asia/Kolkata")
UTC = timezone.utc

EXPECTED_BARS_PER_SESSION = 375
EXPECTED_CONTINUOUS_BARS_CAS = 360
USABLE_SESSION_MIN_BARS = 300
MARKET_OPEN_TIME = dt_time(9, 15)
CONTINUOUS_LAST_BAR_TIME = dt_time(15, 14)
CAS_AUCTION_START_TIME = dt_time(15, 25)
LAST_MINUTE_BAR_TIME = dt_time(15, 29)
HISTORICAL_SOURCE_NAME = "angelone_rest_getCandleData"


def parse_angel_candle_rows(
    rows: list[list[Any]],
    *,
    symbol: str,
    token: str,
    exchange: str = "NSE",
    interval: str = "ONE_MINUTE",
    source: str = HISTORICAL_SOURCE_NAME,
    imported_at: datetime | None = None,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Parse raw Angel One SmartAPI rows without mutating missing volume to zero.

    Returns ``(clean_valid_df, audit_stats)``.
    - Filters out malformed rows, invalid OHLC, negative volume, off-hours, and weekend bars.
    - Deduplicates duplicate ``exchange_timestamp`` values keeping first valid entry.
    - Preserves null/missing volume as ``pd.NA`` (never turns missing volume into ``0``).
    """
    imp_ts = imported_at or datetime.now(UTC)
    if imp_ts.tzinfo is None:
        imp_ts = imp_ts.replace(tzinfo=UTC)

    audit: dict[str, Any] = {
        "raw_rows": len(rows),
        "malformed_rows": 0,
        "invalid_ohlc_rows": 0,
        "negative_volume_rows": 0,
        "missing_volume_rows": 0,
        "zero_volume_rows": 0,
        "off_hours_rows": 0,
        "weekend_rows": 0,
        "duplicate_timestamps": 0,
        "accepted_rows": 0,
        "off_hours_samples": [],
    }

    if not rows:
        return pd.DataFrame(), audit

    parsed_records: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, (list, tuple)) or len(row) < 6:
            audit["malformed_rows"] += 1
            continue

        raw_ts, raw_o, raw_h, raw_l, raw_c, raw_v = row[:6]
        try:
            ts = datetime.fromisoformat(str(raw_ts).replace("Z", "+00:00"))
        except ValueError:
            audit["malformed_rows"] += 1
            continue

        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=IST)
        else:
            ts = ts.astimezone(IST)

        try:
            o = float(raw_o)
            h = float(raw_h)
            l = float(raw_l)
            c = float(raw_c)
        except (TypeError, ValueError):
            audit["malformed_rows"] += 1
            continue

        # OHLC sanity check
        if (
            any(pd.isna(x) or x <= 0.0 for x in (o, h, l, c))
            or h < l
            or h < max(o, c)
            or l > min(o, c)
        ):
            audit["invalid_ohlc_rows"] += 1
            continue

        # Preserve missing volume as pd.NA rather than coercing to 0.
        vol: int | pd.NAType
        if raw_v is None or (isinstance(raw_v, str) and not raw_v.strip()) or pd.isna(raw_v):
            vol = pd.NA
            audit["missing_volume_rows"] += 1
        else:
            try:
                v_num = float(raw_v)
                if v_num < 0:
                    audit["negative_volume_rows"] += 1
                    continue
                vol = int(round(v_num))
                if vol == 0:
                    audit["zero_volume_rows"] += 1
            except (TypeError, ValueError):
                audit["missing_volume_rows"] += 1
                vol = pd.NA

        # NSE weekday & market hours validation: Mon-Fri, 09:15:00 to 15:29:59 IST
        if ts.weekday() >= 5:
            audit["weekend_rows"] += 1
            if len(audit["off_hours_samples"]) < 5:
                audit["off_hours_samples"].append(ts.isoformat())
            continue

        t_only = ts.time().replace(tzinfo=None)
        if not (MARKET_OPEN_TIME <= t_only <= LAST_MINUTE_BAR_TIME):
            audit["off_hours_rows"] += 1
            if len(audit["off_hours_samples"]) < 5:
                audit["off_hours_samples"].append(ts.isoformat())
            continue

        parsed_records.append(
            {
                "symbol": symbol,
                "token": str(token),
                "exchange": exchange,
                "interval": interval,
                "exchange_timestamp": ts,
                "open": o,
                "high": h,
                "low": l,
                "close": c,
                "volume": vol,
                "source": source,
                "imported_at": imp_ts,
            }
        )

    if not parsed_records:
        return pd.DataFrame(), audit

    df = pd.DataFrame(parsed_records)
    df["exchange_timestamp"] = pd.to_datetime(df["exchange_timestamp"]).dt.tz_convert(IST)
    df["volume"] = pd.array(df["volume"].tolist(), dtype="Int64")

    before_dedup = len(df)
    df = (
        df.sort_values("exchange_timestamp")
        .drop_duplicates(subset=["symbol", "exchange_timestamp"], keep="first")
        .reset_index(drop=True)
    )
    audit["duplicate_timestamps"] = before_dedup - len(df)
    audit["accepted_rows"] = len(df)
    return df, audit


def analyze_symbol_quality(
    df: pd.DataFrame,
    symbol: str,
    *,
    market_dates_calendar: list[date] | None = None,
) -> dict[str, Any]:
    """Produce detailed coverage & data-quality metrics for one symbol's Parquet dataset."""
    if df.empty:
        return {
            "symbol": symbol,
            "total_rows": 0,
            "first_timestamp_ist": None,
            "last_timestamp_ist": None,
            "sessions_present": 0,
            "exact_375_sessions": 0,
            "continuous_360_sessions": 0,
            "cas_closing_sessions": 0,
            "complete_sessions": 0,
            "mid_session_gap_sessions_count": 0,
            "continuous_missing_bars_total": 0,
            "usable_300plus_sessions": 0,
            "incomplete_sessions_count": 0,
            "incomplete_sessions": [],
            "missing_market_dates_count": len(market_dates_calendar or []),
            "missing_market_dates": [d.isoformat() for d in (market_dates_calendar or [])],
            "duplicate_timestamps": 0,
            "invalid_ohlc_count": 0,
            "off_hours_or_weekend_count": 0,
            "missing_volume_count": 0,
            "negative_volume_count": 0,
            "zero_volume_count": 0,
            "nonzero_volume_count": 0,
            "total_volume": 0,
            "live_overwrite_violations": 0,
        }

    work = df.copy()
    ts = pd.to_datetime(work["exchange_timestamp"])
    if ts.dt.tz is None:
        ts = ts.dt.tz_localize(IST)
    else:
        ts = ts.dt.tz_convert(IST)
    work["_ts_ist"] = ts
    work["_date"] = ts.dt.date
    work["_time"] = ts.dt.time
    work["_weekday"] = ts.dt.day_of_week

    dups = int(work.duplicated(subset=["symbol", "_ts_ist"]).sum())
    bad_ohlc = int(
        (
            work["open"].isna()
            | work["high"].isna()
            | work["low"].isna()
            | work["close"].isna()
            | (work["open"] <= 0)
            | (work["high"] <= 0)
            | (work["low"] <= 0)
            | (work["close"] <= 0)
            | (work["high"] < work["low"])
            | (work["high"] < work[["open", "close"]].max(axis=1))
            | (work["low"] > work[["open", "close"]].min(axis=1))
        ).sum()
    )
    off_or_wknd = int(
        (
            (work["_weekday"] >= 5)
            | (work["_time"] < MARKET_OPEN_TIME)
            | (work["_time"] > LAST_MINUTE_BAR_TIME)
        ).sum()
    )

    vol = pd.to_numeric(work["volume"], errors="coerce")
    missing_vol = int(vol.isna().sum())
    neg_vol = int((vol.dropna() < 0).sum())
    zero_vol = int((vol.dropna() == 0).sum())
    nonzero_vol = int((vol.dropna() > 0).sum())
    total_vol = int(vol.dropna().sum()) if nonzero_vol > 0 else 0
    live_violations = int((work["source"].astype(str) != HISTORICAL_SOURCE_NAME).sum())

    valid_mkt = work[
        (work["_weekday"] < 5)
        & (work["_time"] >= MARKET_OPEN_TIME)
        & (work["_time"] <= LAST_MINUTE_BAR_TIME)
    ]

    exact_375 = 0
    continuous_360 = 0
    cas_closing = 0
    mid_session_gap_sessions = 0
    continuous_missing_total = 0
    usable_300 = 0
    incomplete_sessions = []
    dates_present: list[date] = []
    missing_bars_examples: list[dict[str, Any]] = []

    for d_val, grp in valid_mkt.groupby("_date", sort=True):
        dates_present.append(d_val)
        n = len(grp)
        expected_set = {
            datetime.combine(d_val, MARKET_OPEN_TIME, tzinfo=IST) + timedelta(minutes=i)
            for i in range(EXPECTED_BARS_PER_SESSION)
        }
        continuous_expected_set = {
            datetime.combine(d_val, MARKET_OPEN_TIME, tzinfo=IST) + timedelta(minutes=i)
            for i in range(EXPECTED_CONTINUOUS_BARS_CAS)
        }
        actual_set = set(grp["_ts_ist"].tolist())
        missing_mins = sorted(expected_set - actual_set)
        missing_count = len(missing_mins)
        continuous_missing = sorted(continuous_expected_set - actual_set)
        continuous_missing_count = len(continuous_missing)
        continuous_missing_total += continuous_missing_count

        is_exact_375 = n == EXPECTED_BARS_PER_SESSION and missing_count == 0
        is_continuous_360 = continuous_missing_count == 0
        times_only = grp["_time"].tolist()
        is_cas = (
            not is_exact_375
            and is_continuous_360
            and any(t >= CAS_AUCTION_START_TIME for t in times_only)
            and all(t <= CONTINUOUS_LAST_BAR_TIME or t >= CAS_AUCTION_START_TIME for t in times_only)
        )

        if is_exact_375:
            exact_375 += 1
        if is_continuous_360:
            continuous_360 += 1
        else:
            mid_session_gap_sessions += 1
        if is_cas:
            cas_closing += 1
        if n >= USABLE_SESSION_MIN_BARS:
            usable_300 += 1
        else:
            incomplete_sessions.append(
                {
                    "date": d_val.isoformat(),
                    "bars": n,
                    "missing_bars": missing_count,
                    "first_bar": grp["_ts_ist"].min().strftime("%H:%M"),
                    "last_bar": grp["_ts_ist"].max().strftime("%H:%M"),
                }
            )
        if missing_count > 0 and len(missing_bars_examples) < 5:
            missing_bars_examples.append(
                {
                    "date": d_val.isoformat(),
                    "bars": n,
                    "missing_bars": missing_count,
                    "sample_missing": [m.strftime("%H:%M") for m in missing_mins[:15]],
                }
            )

    if market_dates_calendar is not None:
        cal_dates = sorted(set(market_dates_calendar))
    elif dates_present:
        d_min, d_max = min(dates_present), max(dates_present)
        cal_dates = [
            d_min + timedelta(days=i)
            for i in range((d_max - d_min).days + 1)
            if (d_min + timedelta(days=i)).weekday() < 5
        ]
    else:
        cal_dates = []

    present_set = set(dates_present)
    missing_dates = [d.isoformat() for d in cal_dates if d not in present_set]

    return {
        "symbol": symbol,
        "total_rows": len(work),
        "first_timestamp_ist": work["_ts_ist"].min().isoformat(),
        "last_timestamp_ist": work["_ts_ist"].max().isoformat(),
        "sessions_present": len(dates_present),
        "exact_375_sessions": exact_375,
        "continuous_360_sessions": continuous_360,
        "cas_closing_sessions": cas_closing,
        "complete_sessions": exact_375 + cas_closing,
        "mid_session_gap_sessions_count": mid_session_gap_sessions,
        "continuous_missing_bars_total": continuous_missing_total,
        "usable_300plus_sessions": usable_300,
        "incomplete_sessions_count": len(incomplete_sessions),
        "incomplete_sessions": incomplete_sessions,
        "missing_bars_examples": missing_bars_examples,
        "missing_market_dates_count": len(missing_dates),
        "missing_market_dates": missing_dates,
        "duplicate_timestamps": dups,
        "invalid_ohlc_count": bad_ohlc,
        "off_hours_or_weekend_count": off_or_wknd,
        "missing_volume_count": missing_vol,
        "negative_volume_count": neg_vol,
        "zero_volume_count": zero_vol,
        "nonzero_volume_count": nonzero_vol,
        "total_volume": total_vol,
        "live_overwrite_violations": live_violations,
    }
