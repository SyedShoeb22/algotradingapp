"""NSE symbol <-> token resolution backed by the Angel One scrip master.

The scrip master file (OpenAPIScripMaster.json) is downloaded once and
cached under ``data/``; symbols are resolved against it dynamically, so
adding a new stock to the watchlist never requires a code change.
"""

from __future__ import annotations

import csv
import json
import re
import time
from pathlib import Path
from typing import Any

import requests

from app.core.config import SCRIP_MASTER_FILE, SCRIP_MASTER_URL
from app.core.events import log_event

DOWNLOAD_ATTEMPTS = 5
DOWNLOAD_BACKOFF_SECONDS = 3
EQUITY_L_FILE = Path("data/EQUITY_L.csv")
EQUITY_L_URL = "https://archives.nseindia.com/content/equities/EQUITY_L.csv"

# Instrument types used by Angel One for the NSE cash market.
CASH_INSTRUMENT_TYPES = {"EQ", "BE"}


def download_scrip_master(
    output_file: Path = SCRIP_MASTER_FILE,
    force: bool = False,
) -> Path:
    """Download the scrip master JSON (retries with backoff)."""

    if output_file.exists() and not force:
        return output_file

    output_file.parent.mkdir(parents=True, exist_ok=True)

    last_error = None

    for attempt in range(1, DOWNLOAD_ATTEMPTS + 1):
        try:
            response = requests.get(SCRIP_MASTER_URL, timeout=60)
            response.raise_for_status()

            records = response.json()
            if not isinstance(records, list) or not records:
                raise ValueError("Scrip master response was empty")

            output_file.write_text(json.dumps(records))
            log_event(
                "INFO",
                "instruments",
                f"Scrip master downloaded ({len(records)} instruments)",
            )
            return output_file

        except Exception as error:  # noqa: BLE001 - retried below
            last_error = error
            if attempt < DOWNLOAD_ATTEMPTS:
                time.sleep(DOWNLOAD_BACKOFF_SECONDS)

    raise RuntimeError(
        f"Could not download scrip master after {DOWNLOAD_ATTEMPTS} "
        f"attempts: {last_error}"
    )


class InstrumentResolver:
    """Resolve NSE trading symbols to broker tokens using the master file.

    The index maps both ``"SBIN-EQ"`` style symbols and bare names like
    ``"SBIN"`` (plus ``"NSE:SBIN"``) to their instrument record. When a
    symbol is not found the master file is refreshed once before giving up.
    Also supports company name resolution (e.g. "Tata Consultancy Services").
    """

    def __init__(self, master_file: Path = SCRIP_MASTER_FILE, equity_l_file: Path = EQUITY_L_FILE):
        self.master_file = Path(master_file)
        self.equity_l_file = Path(equity_l_file)
        self._index: dict[str, dict] = {}
        self._company_name_index: dict[str, tuple[str, str]] = {}
        self._loaded_at: float | None = None
        self.load()

    def _load_equity_l(self):
        """Load official NSE equities list for company name mapping."""
        self._company_name_index = {}
        if not self.equity_l_file.exists():
            try:
                self.equity_l_file.parent.mkdir(parents=True, exist_ok=True)
                resp = requests.get(EQUITY_L_URL, headers={"User-Agent": "Mozilla/5.0"}, timeout=15)
                if resp.status_code == 200 and resp.text:
                    self.equity_l_file.write_text(resp.text, encoding="utf-8")
            except Exception as e:
                log_event("WARN", "instruments", f"Could not download EQUITY_L.csv: {e}")
                return

        if self.equity_l_file.exists():
            try:
                with open(self.equity_l_file, mode="r", encoding="utf-8") as f:
                    reader = csv.reader(f)
                    header = next(reader, None)
                    for row in reader:
                        if len(row) >= 3:
                            sym = row[0].strip().upper()
                            cname = row[1].strip().upper()
                            series = row[2].strip().upper()
                            self._company_name_index[cname] = (sym, series)
                            # Strip common corporate suffixes for more natural matching
                            clean_name = re.sub(r"\b(LIMITED|LTD\.?|CORP\.?|CORPORATION|INC\.?)\b", "", cname).strip()
                            clean_name = re.sub(r"\s+", " ", clean_name)
                            if clean_name and clean_name != cname:
                                self._company_name_index[clean_name] = (sym, series)
            except Exception as e:
                log_event("WARN", "instruments", f"Error reading EQUITY_L.csv: {e}")

    def load(self):
        if not self.master_file.exists():
            raise FileNotFoundError(
                f"Scrip master not found at {self.master_file}. "
                "Run: python3 -m app.main instruments"
            )

        records = json.loads(self.master_file.read_text())

        self._index = {}
        for record in records:
            if record.get("exch_seg") != "NSE":
                continue

            token = str(record.get("token", "")).strip()
            symbol = str(record.get("symbol", "")).strip().upper()
            name = str(record.get("name", "")).strip().upper()

            if not token or not symbol:
                continue

            # In Angel One scrip master, cash equities end with -EQ or -BE (trade-for-trade)
            instrument_type = str(record.get("instrumenttype") or "").strip().upper()
            is_cash_equity = (
                symbol.endswith("-EQ")
                or symbol.endswith("-BE")
                or instrument_type in CASH_INSTRUMENT_TYPES
            )
            if not is_cash_equity:
                continue

            # Primary key: full trading symbol (e.g. SBIN-EQ, ARVEE-BE).
            self._index.setdefault(symbol, record)
            # Bare name (e.g. SBIN, ARVEE).
            if name:
                self._index.setdefault(name, record)
            for suffix in ("-EQ", "-BE"):
                if symbol.endswith(suffix):
                    bare_sym = symbol[:-len(suffix)]
                    self._index.setdefault(bare_sym, record)

        self._load_equity_l()
        self._loaded_at = time.time()

    @property
    def size(self) -> int:
        return len(self._index)

    def resolve(self, symbol: str, exchange: str = "NSE") -> dict | None:
        """Return the instrument record for a symbol or company name, or None."""

        if exchange != "NSE":
            return None

        key = symbol.upper().strip()

        # 1. Direct symbol / bare name match
        record = self._index.get(key)
        if record is not None:
            return record

        # 2. Check NSE: prefix
        if key.startswith("NSE:"):
            bare = key.split(":", 1)[1].strip()
            record = self._index.get(bare)
            if record is not None:
                return record

        # 3. Check official NSE company name index
        clean_key = re.sub(r"\b(LIMITED|LTD\.?|CORP\.?|CORPORATION|INC\.?)\b", "", key).strip()
        clean_key = re.sub(r"\s+", " ", clean_key)

        matched_sym_series = self._company_name_index.get(key) or self._company_name_index.get(clean_key)
        if matched_sym_series:
            sym, series = matched_sym_series
            # Check full symbol like TCS-EQ
            cand_key = f"{sym}-{series}"
            if cand_key in self._index:
                return self._index[cand_key]
            if sym in self._index:
                return self._index[sym]

        # 4. Fuzzy / word match in company names if query has multiple words or is distinctive
        if len(clean_key) >= 4:
            pattern = re.compile(r"\b" + re.escape(clean_key) + r"\b", re.IGNORECASE)
            candidates = set()
            for cname, (sym, series) in self._company_name_index.items():
                if pattern.search(cname) or clean_key == cname:
                    candidates.add((sym, series))
            if len(candidates) == 1:
                sym, series = next(iter(candidates))
                cand_key = f"{sym}-{series}"
                if cand_key in self._index:
                    return self._index[cand_key]
                if sym in self._index:
                    return self._index[sym]

        # One automatic refresh before declaring the symbol unknown --
        # the master file changes daily and symbols migrate.
        self.load()
        record = self._index.get(key)
        if record is not None:
            return record
        if key.startswith("NSE:"):
            bare = key.split(":", 1)[1].strip()
            return self._index.get(bare)

        # Retry company name after reload
        matched_sym_series = self._company_name_index.get(key) or self._company_name_index.get(clean_key)
        if matched_sym_series:
            sym, series = matched_sym_series
            cand_key = f"{sym}-{series}"
            if cand_key in self._index:
                return self._index[cand_key]
            if sym in self._index:
                return self._index[sym]

        return None

    def resolve_candidate(self, query: str) -> dict[str, Any]:
        """Resolve a user-provided symbol or company name into validated candidate metadata.

        Strict safety rules:
        - Must resolve to an official Angel One instrument token.
        - Must be in the NSE cash market segment (NSE:EQ or NSE:BE).
        - No guessing or fabricating tokens.
        """
        q = query.strip()
        if not q:
            raise ValueError("Stock symbol or name cannot be empty.")

        record = self.resolve(q, exchange="NSE")
        if not record:
            raise ValueError(
                f"Could not find an official NSE equity instrument for '{q}'. "
                "Please verify the NSE symbol or company name."
            )

        token = str(record.get("token", "")).strip()
        symbol = str(record.get("symbol", "")).strip().upper()
        name = str(record.get("name", "")).strip().upper()
        exch_seg = str(record.get("exch_seg", "")).strip().upper()

        if not token or not symbol:
            raise ValueError(f"Instrument record for '{q}' is missing valid symbol or token.")

        if exch_seg != "NSE":
            raise ValueError(f"Instrument '{symbol}' is on {exch_seg}, not NSE.")

        # Determine series: prefer explicit -EQ or -BE suffix
        series = "EQ"
        if symbol.endswith("-BE"):
            series = "BE"
        elif symbol.endswith("-EQ"):
            series = "EQ"
        else:
            inst_type = str(record.get("instrumenttype") or "").strip().upper()
            if inst_type in CASH_INSTRUMENT_TYPES:
                series = inst_type
            else:
                # If symbol doesn't have suffix, canonicalize to -EQ
                symbol = f"{symbol}-EQ"

        lot_size = 1
        try:
            lot_size = int(record.get("lotsize", 1))
        except (ValueError, TypeError):
            lot_size = 1

        tick_size = 0.05
        try:
            raw_tick = float(record.get("tick_size", 5.0))
            if raw_tick >= 1.0:
                # Angel One scrip master reports tick size in paise (e.g. 10.0 paise = Rs 0.10, 5.0 paise = Rs 0.05)
                tick_size = round(raw_tick / 100.0, 4)
            elif raw_tick > 0:
                tick_size = round(raw_tick, 4)
        except (ValueError, TypeError):
            tick_size = 0.05

        return {
            "symbol": symbol,
            "name": name or symbol.split("-")[0],
            "token": token,
            "exchange": "NSE",
            "series": series,
            "lot_size": lot_size,
            "tick_size": tick_size,
            "approved": True,
            "execution_enabled": True,
            "collection_enabled": True,
        }

    def resolve_token(self, symbol: str, exchange: str = "NSE") -> str | None:
        record = self.resolve(symbol, exchange)
        return str(record["token"]) if record else None

    def resolve_many(
        self,
        symbols: list[str],
        exchange: str = "NSE",
    ) -> dict[str, str | None]:
        """Resolve several symbols at once -> {symbol: token | None}."""
        return {
            symbol: self.resolve_token(symbol, exchange)
            for symbol in symbols
        }
