"""Nifty 50 universe resolution via the local Angel One instrument master.

Reads only ``data/OpenAPIScripMaster.json`` and ``data/EQUITY_L.csv`` via
``InstrumentResolver``. Never mutates candidate configs or database tables.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from app.broker.instruments import EQUITY_L_FILE, InstrumentResolver
from app.core.config import SCRIP_MASTER_FILE

# Official 50 Nifty 50 equity symbols (NSE India, verified against niftyindices.com ind_nifty50list.csv)
NIFTY_50_SYMBOLS: tuple[str, ...] = (
    "ADANIENT",
    "ADANIPORTS",
    "APOLLOHOSP",
    "ASIANPAINT",
    "AXISBANK",
    "BSE",
    "BAJAJ-AUTO",
    "BAJFINANCE",
    "BAJAJFINSV",
    "BEL",
    "BHARTIARTL",
    "CIPLA",
    "COALINDIA",
    "DRREDDY",
    "EICHERMOT",
    "ETERNAL",
    "GRASIM",
    "HCLTECH",
    "HDFCBANK",
    "HDFCLIFE",
    "HINDALCO",
    "HINDUNILVR",
    "ICICIBANK",
    "ITC",
    "INFY",
    "INDIGO",
    "JSWSTEEL",
    "JIOFIN",
    "KOTAKBANK",
    "LT",
    "M&M",
    "MARUTI",
    "MAXHEALTH",
    "NTPC",
    "NESTLEIND",
    "ONGC",
    "POWERGRID",
    "RELIANCE",
    "SBILIFE",
    "SHRIRAMFIN",
    "SBIN",
    "SUNPHARMA",
    "TCS",
    "TATACONSUM",
    "TMPV",
    "TATASTEEL",
    "TECHM",
    "TITAN",
    "TRENT",
    "ULTRACEMCO",
)


def normalize_nifty_query(symbol: str) -> str:
    """Normalize a bare or suffixed symbol query to its base Nifty 50 key."""
    s = symbol.strip().upper()
    if s.startswith("NSE:"):
        s = s.split(":", 1)[1].strip()
    if s.endswith("-EQ"):
        s = s[:-3]
    return s


def resolve_nifty50_universe(
    symbols: list[str] | tuple[str, ...] | None = None,
    master_file: Path = SCRIP_MASTER_FILE,
    equity_l_file: Path = EQUITY_L_FILE,
    strict_nifty50: bool = True,
) -> dict[str, Any]:
    """Resolve and verify Nifty 50 cash-equity instruments from the local scrip master."""
    target_list = [normalize_nifty_query(s) for s in (symbols or NIFTY_50_SYMBOLS)]
    nifty_set = set(NIFTY_50_SYMBOLS)

    resolver = InstrumentResolver(master_file=master_file, equity_l_file=equity_l_file)
    instruments: list[dict[str, Any]] = []
    errors: list[str] = []

    for bare in target_list:
        if strict_nifty50 and bare not in nifty_set:
            errors.append(f"Symbol '{bare}' is not in the verified Nifty 50 constituent list.")
            continue
        try:
            meta = resolver.resolve_candidate(bare)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{bare}: resolution failed ({exc})")
            continue

        if meta.get("exchange") != "NSE" or meta.get("series") != "EQ" or not str(meta.get("symbol", "")).endswith("-EQ"):
            errors.append(
                f"{bare}: expected NSE EQ series, got exchange={meta.get('exchange')}, "
                f"series={meta.get('series')}, symbol={meta.get('symbol')}"
            )
            continue

        if not str(meta.get("token", "")).isdigit():
            errors.append(f"{bare}: invalid non-numeric broker token '{meta.get('token')}'")
            continue

        instruments.append(
            {
                "base_symbol": bare,
                "symbol": meta["symbol"],
                "name": meta["name"],
                "token": str(meta["token"]),
                "exchange": "NSE",
                "series": "EQ",
                "lot_size": int(meta.get("lot_size", 1)),
                "tick_size": float(meta.get("tick_size", 0.05)),
            }
        )

    return {
        "requested_count": len(target_list),
        "resolved_count": len(instruments),
        "instruments": instruments,
        "errors": errors,
    }
