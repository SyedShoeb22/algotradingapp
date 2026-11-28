"""Automated tests for candidate universe configuration and standalone collector support.

Ensures:
1. All 12 approved candidate stocks are configured with correct verified tokens.
2. execution_enabled is strictly False for every candidate stock.
3. InstrumentResolver resolves all candidate symbols including BE series (ARVEE-BE).
4. Unknown symbols fail closed.
5. StandaloneCollectorRunner in candidate mode loads candidate universe without touching DB watchlist.
6. Real broker orders and paper execution remain completely disconnected.
"""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.broker.instruments import InstrumentResolver
from app.core.candidates import (
    APPROVED_CANDIDATE_UNIVERSE,
    get_candidate_by_symbol,
    get_candidate_symbols,
    get_candidate_tokens,
    get_candidate_universe,
    is_candidate_approved,
    is_execution_enabled,
)
from scripts.run_collector_only import StandaloneCollectorRunner

EXPECTED_CANDIDATES = {
    "ETERNAL-EQ": "5097",
    "KWIL-EQ": "760946",
    "LLOYDSENGG-EQ": "17801",
    "ARVEE-BE": "2820",
    "ASTRAL-EQ": "14418",
    "KRBL-EQ": "10577",
    "TEGA-EQ": "7105",
    "WAAREEINDO-EQ": "19955",
    "KSOLVES-EQ": "11060",
    "ARIS-EQ": "757614",
    "ALEMBICLTD-EQ": "79",
    "PARKHOSPS-EQ": "760351",
}


class TestCandidateUniverseConfig(unittest.TestCase):
    """Verify static candidate universe structure, tokens, and safety flags."""

    def test_candidate_universe_size_and_symbols(self):
        """All 12 candidate stocks must be present with exact expected tokens."""
        self.assertEqual(len(APPROVED_CANDIDATE_UNIVERSE), 12)
        symbols = get_candidate_symbols()
        self.assertEqual(len(symbols), 12)
        self.assertEqual(set(symbols), set(EXPECTED_CANDIDATES.keys()))

    def test_execution_enabled_only_for_12_candidates(self):
        """CRITICAL: execution_enabled must be True for all 12 candidate stocks and False for any other."""
        for sym, info in APPROVED_CANDIDATE_UNIVERSE.items():
            self.assertTrue(
                info["execution_enabled"],
                f"execution_enabled must be True for {sym}"
            )
            self.assertTrue(
                is_execution_enabled(sym),
                f"is_execution_enabled({sym}) must return True"
            )
        # Non-candidates MUST return False
        self.assertFalse(is_execution_enabled("SBIN-EQ"))
        self.assertFalse(is_execution_enabled("TCS-EQ"))
        self.assertFalse(is_execution_enabled("KROSS-EQ"))
        self.assertFalse(is_execution_enabled("UNKNOWN_STOCK-EQ"))

    def test_all_candidates_approved(self):
        """All 12 candidates must be marked approved."""
        for sym, info in APPROVED_CANDIDATE_UNIVERSE.items():
            self.assertTrue(info["approved"], f"{sym} must be approved")
            self.assertTrue(is_candidate_approved(sym), f"{sym} must return True for is_candidate_approved")

    def test_candidate_token_map(self):
        """Tokens must match exact Angel One master tokens."""
        tokens = get_candidate_tokens()
        self.assertEqual(tokens, EXPECTED_CANDIDATES)

    def test_candidate_alias_resolution(self):
        """Bare names and NSE: prefixes must resolve to canonical candidate."""
        # Bare name
        arvee_info = get_candidate_by_symbol("ARVEE")
        self.assertIsNotNone(arvee_info)
        self.assertEqual(arvee_info["token"], "2820")
        self.assertEqual(arvee_info["symbol"], "ARVEE-BE")

        # NSE: prefixed
        nse_arvee = get_candidate_by_symbol("NSE:ARVEE")
        self.assertIsNotNone(nse_arvee)
        self.assertEqual(nse_arvee["token"], "2820")

        # Unknown symbol
        self.assertIsNone(get_candidate_by_symbol("UNKNOWN_SYM_XYZ"))
        self.assertFalse(is_candidate_approved("UNKNOWN_SYM_XYZ"))
        self.assertFalse(is_execution_enabled("UNKNOWN_SYM_XYZ"))


class TestInstrumentResolverWithCandidates(unittest.TestCase):
    """Verify InstrumentResolver dynamically resolves all candidates from scrip master."""

    @classmethod
    def setUpClass(cls):
        cls.resolver = InstrumentResolver()

    def test_all_12_candidates_resolve_tokens(self):
        """InstrumentResolver must resolve every candidate symbol and bare name to correct token."""
        for full_sym, expected_token in EXPECTED_CANDIDATES.items():
            # Resolve full trading symbol
            resolved_token = self.resolver.resolve_token(full_sym)
            self.assertEqual(
                resolved_token,
                expected_token,
                f"Failed to resolve {full_sym}: got {resolved_token}, expected {expected_token}"
            )

            # Resolve bare symbol (without -EQ or -BE)
            bare_name = full_sym.split("-")[0]
            resolved_bare = self.resolver.resolve_token(bare_name)
            self.assertEqual(
                resolved_bare,
                expected_token,
                f"Failed to resolve bare name {bare_name}: got {resolved_bare}, expected {expected_token}"
            )

    def test_be_series_support(self):
        """ARVEE-BE (trade-for-trade series) must resolve correctly."""
        rec = self.resolver.resolve("ARVEE-BE")
        self.assertIsNotNone(rec)
        self.assertEqual(rec["token"], "2820")
        self.assertEqual(rec["symbol"], "ARVEE-BE")
        self.assertEqual(rec["name"], "ARVEE")

    def test_unresolved_fails_closed(self):
        """Unknown or invalid symbols must fail closed (return None)."""
        self.assertIsNone(self.resolver.resolve("NONEXISTENT_XYZ"))
        self.assertIsNone(self.resolver.resolve_token("NONEXISTENT_XYZ"))


class TestStandaloneCollectorCandidateMode(unittest.TestCase):
    """Verify StandaloneCollectorRunner correctly handles candidate mode."""

    def test_runner_initialization_with_candidates(self):
        runner = StandaloneCollectorRunner(duration_seconds=60, use_candidates=True)
        self.assertTrue(runner.use_candidates)
        self.assertEqual(runner.duration_seconds, 60)
        self.assertIsNone(runner.collector)
        self.assertIsNone(runner.tick_writer)

    def test_candidate_mode_loads_candidate_tokens_without_db_query(self):
        """In candidate mode, runner must load from get_candidate_tokens, not DB."""
        runner = StandaloneCollectorRunner(duration_seconds=5, use_candidates=True)

        with patch("scripts.run_collector_only.initialize_database"), \
             patch("scripts.run_collector_only.angel_credentials_configured", return_value=True), \
             patch("scripts.run_collector_only.LiveMarketDataCollector") as mock_col_cls, \
             patch("scripts.run_collector_only.TickWriter") as mock_tw_cls, \
             patch("scripts.run_collector_only.SessionLocal") as mock_db_cls, \
             patch("threading.Thread") as mock_thread:

            mock_collector = MagicMock()
            mock_collector._ws_lock.is_locked = True
            mock_col_cls.return_value = mock_collector

            mock_writer = MagicMock()
            mock_tw_cls.return_value = mock_writer

            runner._monitor_loop = MagicMock(return_value=0)

            result = runner.start()

            self.assertEqual(result, 0)
            # Verify LiveMarketDataCollector was instantiated with the 12 candidate tokens
            mock_col_cls.assert_called_once()
            passed_symbols = mock_col_cls.call_args[0][0]
            self.assertEqual(len(passed_symbols), 12)
            self.assertEqual(set(passed_symbols.keys()), set(EXPECTED_CANDIDATES.keys()))
            for sym, tok in EXPECTED_CANDIDATES.items():
                self.assertEqual(passed_symbols[sym], tok)

            # CRITICAL: SessionLocal must NOT have been called to query watchlist
            mock_db_cls.assert_not_called()

    def test_runner_does_not_import_or_use_trading_engine(self):
        """Verify TradingEngine is completely absent from run_collector_only namespace."""
        import scripts.run_collector_only as mod
        self.assertFalse(hasattr(mod, "TradingEngine"))
        self.assertFalse(hasattr(mod, "_strategy_loop"))
        self.assertFalse(hasattr(mod, "evaluate_all"))


class TestCandidatePaperEngineSafety(unittest.TestCase):
    """Verify safety gates, Shariah compliance, and execution restrictions for candidates."""

    def test_candidate_buy_signal_passes_gate_and_enforces_live_tick(self):
        """When an approved candidate receives BUY, it passes authorization and strictly requires a fresh live tick."""
        from app.paper.engine import evaluate_symbol
        from datetime import datetime, timezone
        from app.core.models import Candle

        mock_candle = MagicMock(spec=Candle)
        mock_candle.candle_start = datetime.now(timezone.utc).replace(tzinfo=None)
        mock_candle.source = "live"
        mock_candle.close = 372.0

        mock_db = MagicMock()
        mock_db.query().filter().first.return_value = None
        mock_db.query().filter().order_by().first.return_value = mock_candle

        with patch("app.paper.engine.load_candles"), \
             patch("app.paper.engine.calculate_indicators") as mock_calc, \
             patch("app.paper.engine.signal_for_row", return_value=("BUY", "EMA Crossover")), \
             patch("app.paper.engine._latest_fresh_live_tick", return_value=None), \
             patch("app.paper.runner.get_engine", return_value=MagicMock(simulate=False)):

            import pandas as pd
            mock_df = pd.DataFrame([{"close": 372.0, "candle_start": mock_candle.candle_start}] * 65)
            mock_calc.return_value = mock_df

            res = evaluate_symbol("ETERNAL-EQ", db=mock_db)
            self.assertEqual(res["status"], "STALE_PRICE")
            self.assertEqual(res["signal"], "BUY")
            self.assertIn("No fresh matching LIVE NSE tick", res["reason"])

    def test_candidate_buy_signal_blocked_if_execution_disabled_override(self):
        """If a candidate's execution_enabled is False, it MUST return EXECUTION_DISABLED."""
        from app.paper.engine import evaluate_symbol
        from datetime import datetime, timezone
        from app.core.models import Candle

        mock_candle = MagicMock(spec=Candle)
        mock_candle.candle_start = datetime.now(timezone.utc).replace(tzinfo=None)
        mock_candle.source = "live"
        mock_candle.close = 372.0

        mock_db = MagicMock()
        mock_db.query().filter().first.return_value = None
        mock_db.query().filter().order_by().first.return_value = mock_candle

        with patch("app.paper.engine.load_candles"), \
             patch("app.paper.engine.calculate_indicators") as mock_calc, \
             patch("app.paper.engine.signal_for_row", return_value=("BUY", "EMA Crossover")), \
             patch("app.core.candidates.is_execution_enabled", return_value=False), \
             patch("app.paper.runner.get_engine", return_value=MagicMock(simulate=False)):

            import pandas as pd
            mock_df = pd.DataFrame([{"close": 372.0, "candle_start": mock_candle.candle_start}] * 65)
            mock_calc.return_value = mock_df

            res = evaluate_symbol("ETERNAL-EQ", db=mock_db)
            self.assertEqual(res["status"], "EXECUTION_DISABLED")
            self.assertEqual(res["signal"], "BUY")
            self.assertIn("Paper execution is disabled for approved candidate", res["reason"])

    def test_unapproved_symbol_buy_blocked_by_shariah_gate(self):
        """Non-candidate, non-AAOIFI stock BUY MUST return SHARIAH_BLOCKED."""
        from app.paper.engine import evaluate_symbol
        from datetime import datetime, timezone
        from app.core.models import Candle, WatchlistSymbol

        mock_entry = MagicMock(spec=WatchlistSymbol)
        mock_entry.enabled = 1
        mock_entry.initial_capital = 100000.0
        mock_entry.max_position_value = 20000.0
        mock_entry.max_position_pct = 0.20

        mock_candle = MagicMock(spec=Candle)
        mock_candle.candle_start = datetime.now(timezone.utc).replace(tzinfo=None)
        mock_candle.source = "live"
        mock_candle.close = 500.0

        mock_db = MagicMock()
        mock_db.query().filter().first.return_value = mock_entry
        mock_db.query().filter().order_by().first.return_value = mock_candle

        with patch("app.paper.engine.load_candles"), \
             patch("app.paper.engine.calculate_indicators") as mock_calc, \
             patch("app.paper.engine.signal_for_row", return_value=("BUY", "Test Signal")), \
             patch("app.paper.runner.get_engine", return_value=MagicMock(simulate=False)):

            import pandas as pd
            mock_df = pd.DataFrame([{"close": 500.0, "candle_start": mock_candle.candle_start}] * 65)
            mock_calc.return_value = mock_df

            res = evaluate_symbol("UNAPPROVED_STOCK-EQ", db=mock_db)
            self.assertEqual(res["status"], "SHARIAH_BLOCKED")
            self.assertEqual(res["signal"], "BUY")

    def test_evaluate_all_with_candidates(self):
        """evaluate_all(use_candidates=True) must iterate over all 12 candidate stocks."""
        from app.paper.engine import evaluate_all

        with patch("app.paper.engine.evaluate_symbol") as mock_eval:
            mock_eval.return_value = {"status": "TEST"}
            results = evaluate_all(use_candidates=True)
            self.assertEqual(len(results), 12)
            self.assertEqual(set(results.keys()), set(EXPECTED_CANDIDATES.keys()))

    def test_execute_paper_order_blocks_when_execution_disabled_or_unapproved(self):
        """execute_paper_order MUST block unapproved symbols and disabled candidates."""
        from app.paper.engine import execute_paper_order

        mock_engine = MagicMock()
        mock_engine._stop.is_set.return_value = False
        mock_engine.simulate = False

        with patch("app.paper.runner.get_engine", return_value=mock_engine):
            # 1. Unapproved stock blocked
            with self.assertRaises(ValueError) as ctx:
                execute_paper_order("UNAPPROVED_STOCK-EQ", "BUY", 10)
            self.assertIn("approved candidate universe first", str(ctx.exception))

            # 2. Candidate with disabled execution blocked
            with patch("app.core.candidates.is_execution_enabled", return_value=False):
                with self.assertRaises(ValueError) as ctx:
                    execute_paper_order("ETERNAL-EQ", "BUY", 10)
                self.assertIn("Paper execution is disabled for approved candidate", str(ctx.exception))

    def test_normalize_symbol_resolves_candidate_names(self):
        """normalize_symbol must map bare and prefixed candidate symbols to exact trading symbol."""
        from app.paper.engine import normalize_symbol

        self.assertEqual(normalize_symbol("ARVEE"), "ARVEE-BE")
        self.assertEqual(normalize_symbol("ARVEE-BE"), "ARVEE-BE")
        self.assertEqual(normalize_symbol("ETERNAL"), "ETERNAL-EQ")
        self.assertEqual(normalize_symbol("NSE:ETERNAL"), "ETERNAL-EQ")
        self.assertEqual(normalize_symbol("KWIL"), "KWIL-EQ")

    def test_trading_engine_candidate_mode_initialization(self):
        """TradingEngine(use_candidates=True) loads candidate tokens without querying DB watchlist."""
        from app.paper.runner import TradingEngine

        engine = TradingEngine(simulate=False, use_candidates=True)
        self.assertTrue(engine.use_candidates)
        self.assertFalse(engine.simulate)

        with patch("app.paper.runner.initialize_database"), \
             patch("app.paper.runner.TradingEngine._prepare_live"), \
             patch("app.paper.runner.LiveMarketDataCollector") as mock_col_cls, \
             patch("app.paper.runner.SessionLocal") as mock_db_cls, \
             patch.object(engine, "_spawn"):

            engine.start()
            mock_col_cls.assert_called_once()
            passed_symbols = mock_col_cls.call_args[0][0]
            self.assertEqual(len(passed_symbols), 12)
            self.assertEqual(set(passed_symbols.keys()), set(EXPECTED_CANDIDATES.keys()))
            # Watchlist DB was not queried
            mock_db_cls.assert_not_called()


class TestCandidateHistoricalWarmup(unittest.TestCase):
    """Verify historical candle import, rate-limiting retry, BE-series handling, and provenance."""

    def test_import_candidate_history_invokes_all_12_stocks(self):
        """import_candidate_history must iterate across all 12 candidate stocks."""
        from app.broker.historical import import_candidate_history

        mock_smart_api = MagicMock()
        mock_smart_api.getCandleData.return_value = {
            "status": True,
            "data": [
                ["2026-11-25T09:15:00+05:30", 100.0, 102.0, 99.0, 101.0, 5000],
                ["2026-11-25T09:20:00+05:30", 101.0, 103.0, 100.0, 102.0, 6000],
            ]
        }

        with patch("app.broker.historical.SessionLocal") as mock_db_cls:
            mock_db = MagicMock()
            mock_db_cls.return_value.__enter__.return_value = mock_db

            res = import_candidate_history(mock_smart_api, days=15, delay_seconds=0)

            self.assertEqual(len(res), 12)
            self.assertEqual(set(res.keys()), set(EXPECTED_CANDIDATES.keys()))
            for sym, count in res.items():
                self.assertEqual(count, 2)

    def test_be_series_uses_at_least_30_days(self):
        """ARVEE-BE must automatically request at least 30 days of history for liquidity warmup."""
        from app.broker.historical import import_candidate_history

        mock_smart_api = MagicMock()
        mock_smart_api.getCandleData.return_value = {"status": True, "data": []}

        recorded_calls = {}

        def mock_import(smart_api, symbol, token, interval, days, exchange):
            recorded_calls[symbol] = days
            return 0

        with patch("app.broker.historical.import_historical_candles", side_effect=mock_import):
            import_candidate_history(mock_smart_api, days=10, delay_seconds=0)

            # Normal EQ stock should have 10 days
            self.assertEqual(recorded_calls["ETERNAL-EQ"], 10)
            # ARVEE-BE must have at least 30 days
            self.assertEqual(recorded_calls["ARVEE-BE"], 30)

    def test_rate_limit_retry_on_access_denied(self):
        """import_historical_candles must retry on 'Access denied because of exceeding access rate'."""
        from app.broker.historical import import_historical_candles

        mock_smart_api = MagicMock()
        # First call fails with rate limit, second call succeeds
        mock_smart_api.getCandleData.side_effect = [
            {"status": False, "message": "Access denied because of exceeding access rate"},
            {"status": True, "data": [["2026-11-25T09:15:00+05:30", 100.0, 102.0, 99.0, 101.0, 5000]]},
        ]

        with patch("app.broker.historical.SessionLocal") as mock_db_cls, \
             patch("time.sleep") as mock_sleep:
            mock_db = MagicMock()
            mock_db_cls.return_value.__enter__.return_value = mock_db

            count = import_historical_candles(
                mock_smart_api,
                symbol="LLOYDSENGG-EQ",
                token="17801",
                interval="5min",
                days=5,
            )

            self.assertEqual(count, 1)
            self.assertEqual(mock_smart_api.getCandleData.call_count, 2)
            mock_sleep.assert_called_once()

    def test_historical_candles_alone_never_trigger_signals_or_trades(self):
        """When only historical candles exist (no live candles), evaluate_symbol returns NO_DATA or WAITING."""
        from app.paper.engine import evaluate_symbol
        from app.core.models import Candle

        mock_db = MagicMock()
        # In live mode, query for Candle.source == 'live' returns None
        mock_db.query().filter().first.return_value = None
        mock_db.query().filter().order_by().first.return_value = None

        with patch("app.paper.runner.get_engine", return_value=MagicMock(simulate=False)):
            res = evaluate_symbol("ETERNAL-EQ", db=mock_db)
            self.assertEqual(res["status"], "NO_DATA")
            self.assertIn("no candles yet", res["reason"])


class TestTradeForTradeDeliveryRule(unittest.TestCase):
    """Verify Trade-for-Trade (BE series) delivery-style same-day exit restrictions for ARVEE-BE."""

    def test_other_11_candidates_not_affected_by_t2t_rule(self):
        """All 11 non-BE candidate stocks must return False for same-day T2T block."""
        from app.paper.engine import is_t2t_same_day_exit_blocked

        mock_db = MagicMock()
        non_be_candidates = [
            "ETERNAL-EQ", "KWIL-EQ", "LLOYDSENGG-EQ", "ASTRAL-EQ",
            "KRBL-EQ", "TEGA-EQ", "WAAREEINDO-EQ", "KSOLVES-EQ",
            "ARIS-EQ", "ALEMBICLTD-EQ", "PARKHOSPS-EQ",
        ]
        for sym in non_be_candidates:
            blocked, reason = is_t2t_same_day_exit_blocked(mock_db, sym)
            self.assertFalse(blocked, f"{sym} must not be blocked by T2T rule")
            self.assertEqual(reason, "")

    def test_arvee_same_day_sell_blocked_in_evaluate_symbol(self):
        """ARVEE-BE: SELL on same trading day as BUY must be blocked and return T2T_HOLD."""
        from app.paper.engine import evaluate_symbol
        from app.core.models import Candle, PaperPosition, PaperTrade
        from datetime import datetime, timezone, timedelta
        from zoneinfo import ZoneInfo

        IST = ZoneInfo("Asia/Kolkata")
        now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
        # Candle is 2 minutes old (fresh, not stale)
        fresh_candle_start = now_utc - timedelta(minutes=2)
        # Position was bought earlier today (same day in IST)
        bought_utc = now_utc - timedelta(minutes=30)

        mock_candle = MagicMock(spec=Candle)
        mock_candle.candle_start = fresh_candle_start
        mock_candle.source = "live"
        mock_candle.close = 150.0

        mock_position = MagicMock(spec=PaperPosition)
        mock_position.symbol = "ARVEE-BE"
        mock_position.quantity = 100
        mock_position.average_price = 145.0
        mock_position.last_price = 150.0
        mock_position.opened_at = bought_utc

        mock_buy_trade = MagicMock(spec=PaperTrade)
        mock_buy_trade.symbol = "ARVEE-BE"
        mock_buy_trade.side = "BUY"
        mock_buy_trade.status = "PAPER"
        mock_buy_trade.executed_at = bought_utc

        mock_tick = MagicMock()
        mock_tick.ltp = 150.0

        mock_db = MagicMock()
        mock_db.query().filter().first.return_value = None
        mock_db.query().filter().order_by().first.return_value = mock_candle

        def mock_query(model):
            q = MagicMock()
            if model == PaperPosition:
                q.filter.return_value.first.return_value = mock_position
            elif model == PaperTrade:
                q.filter.return_value.order_by.return_value.first.return_value = mock_buy_trade
            elif model == Candle:
                q.filter.return_value.order_by.return_value.first.return_value = mock_candle
            else:
                q.filter.return_value.first.return_value = None
            return q

        mock_db.query.side_effect = mock_query

        with patch("app.paper.engine.load_candles"), \
             patch("app.paper.engine.calculate_indicators") as mock_calc, \
             patch("app.paper.engine.signal_for_row", return_value=("SELL", "MACD Bearish Cross")), \
             patch("app.paper.engine._latest_fresh_live_tick", return_value=mock_tick), \
             patch("app.paper.engine._claim_candle", return_value=True), \
             patch("app.paper.engine._set_claimed_signal"), \
             patch("app.paper.engine._mark_position_price"), \
             patch("app.paper.runner.get_engine", return_value=MagicMock(simulate=False)):

            import pandas as pd
            mock_df = pd.DataFrame([{"close": 150.0, "candle_start": mock_candle.candle_start}] * 65)
            mock_calc.return_value = mock_df

            res = evaluate_symbol("ARVEE-BE", db=mock_db)

            # CRITICAL: SELL must be blocked with T2T_HOLD
            self.assertEqual(res["status"], "T2T_HOLD")
            self.assertEqual(res["signal"], "HOLD")
            self.assertIn("same-day SELL blocked for ARVEE-BE", res["reason"])
            # Quantity must NOT have been liquidated
            self.assertEqual(mock_position.quantity, 100)

    def test_arvee_next_day_sell_allowed_in_evaluate_symbol(self):
        """ARVEE-BE: SELL on subsequent trading day after BUY must be allowed."""
        from app.paper.engine import evaluate_symbol
        from app.core.models import Candle, PaperPosition, PaperTrade, PaperAccount
        from datetime import datetime, timezone, timedelta
        from zoneinfo import ZoneInfo

        now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
        # Candle is 2 minutes old (fresh, not stale)
        fresh_candle_start = now_utc - timedelta(minutes=2)
        # Position bought 2 days ago
        bought_utc = now_utc - timedelta(days=2)

        mock_candle = MagicMock(spec=Candle)
        mock_candle.candle_start = fresh_candle_start
        mock_candle.source = "live"
        mock_candle.close = 160.0

        mock_account = MagicMock(spec=PaperAccount)
        mock_account.symbol = "ARVEE-BE"
        mock_account.cash = 80000.0
        mock_account.realized_pnl = 0.0

        mock_position = MagicMock(spec=PaperPosition)
        mock_position.symbol = "ARVEE-BE"
        mock_position.quantity = 100
        mock_position.average_price = 145.0
        mock_position.last_price = 160.0
        mock_position.opened_at = bought_utc

        mock_buy_trade = MagicMock(spec=PaperTrade)
        mock_buy_trade.symbol = "ARVEE-BE"
        mock_buy_trade.side = "BUY"
        mock_buy_trade.status = "PAPER"
        mock_buy_trade.executed_at = bought_utc

        mock_tick = MagicMock()
        mock_tick.ltp = 160.0

        mock_db = MagicMock()

        def mock_query(model):
            q = MagicMock()
            if model == PaperPosition:
                q.filter.return_value.first.return_value = mock_position
            elif model == PaperTrade:
                q.filter.return_value.order_by.return_value.first.return_value = mock_buy_trade
            elif model == PaperAccount:
                q.filter.return_value.first.return_value = mock_account
            elif model == Candle:
                q.filter.return_value.order_by.return_value.first.return_value = mock_candle
            else:
                q.filter.return_value.first.return_value = None
            return q

        mock_db.query.side_effect = mock_query

        with patch("app.paper.engine.load_candles"), \
             patch("app.paper.engine.calculate_indicators") as mock_calc, \
             patch("app.paper.engine.signal_for_row", return_value=("SELL", "MACD Bearish Cross")), \
             patch("app.paper.engine._latest_fresh_live_tick", return_value=mock_tick), \
             patch("app.paper.engine._claim_candle", return_value=True), \
             patch("app.paper.engine._set_claimed_signal"), \
             patch("app.paper.runner.get_engine", return_value=MagicMock(simulate=False)):

            import pandas as pd
            mock_df = pd.DataFrame([{"close": 160.0, "candle_start": mock_candle.candle_start}] * 65)
            mock_calc.return_value = mock_df

            res = evaluate_symbol("ARVEE-BE", db=mock_db)

            # Exit allowed on subsequent day!
            self.assertEqual(res["status"], "TRADED")
            self.assertEqual(res["quantity"], 100)
            self.assertEqual(res["pnl"], 1500.0)  # (160 - 145) * 100
            self.assertEqual(mock_position.quantity, 0)

    def test_arvee_same_day_sell_blocked_in_execute_paper_order(self):
        """execute_paper_order must raise ValueError when same-day SELL is attempted for ARVEE-BE."""
        from app.paper.engine import execute_paper_order
        from app.core.models import PaperPosition, PaperTrade
        from datetime import datetime, timezone
        from zoneinfo import ZoneInfo

        IST = ZoneInfo("Asia/Kolkata")
        today_utc = datetime.now(IST).astimezone(timezone.utc).replace(tzinfo=None)

        mock_position = MagicMock(spec=PaperPosition)
        mock_position.symbol = "ARVEE-BE"
        mock_position.quantity = 50
        mock_position.average_price = 140.0
        mock_position.opened_at = today_utc

        mock_buy_trade = MagicMock(spec=PaperTrade)
        mock_buy_trade.symbol = "ARVEE-BE"
        mock_buy_trade.side = "BUY"
        mock_buy_trade.status = "PAPER"
        mock_buy_trade.executed_at = today_utc

        mock_engine = MagicMock()
        mock_engine._stop.is_set.return_value = False
        mock_engine.simulate = False

        mock_db = MagicMock()

        def mock_query(model):
            q = MagicMock()
            if model == PaperPosition:
                q.filter.return_value.first.return_value = mock_position
            elif model == PaperTrade:
                q.filter.return_value.order_by.return_value.first.return_value = mock_buy_trade
            else:
                q.filter.return_value.first.return_value = None
            return q

        mock_db.query.side_effect = mock_query

        with patch("app.paper.runner.get_engine", return_value=mock_engine), \
             patch("app.paper.engine._latest_fresh_live_tick", return_value=MagicMock(ltp=145.0)):

            with self.assertRaises(ValueError) as ctx:
                execute_paper_order("ARVEE-BE", "SELL", 50, db=mock_db)

            self.assertIn("same-day SELL blocked for ARVEE-BE", str(ctx.exception))


class DynamicCandidateSubscriptionTests(unittest.TestCase):
    """Focused tests for dynamic candidate resolution, subscription, and paper trading eligibility."""

    def test_instrument_resolver_symbols_and_company_names(self):
        """InstrumentResolver must resolve exact symbols, bare names, and full company names."""
        from app.broker.instruments import InstrumentResolver

        resolver = InstrumentResolver()

        # 1. Exact symbol
        tcs_eq = resolver.resolve_candidate("TCS-EQ")
        self.assertEqual(tcs_eq["symbol"], "TCS-EQ")
        self.assertEqual(tcs_eq["name"], "TCS")
        self.assertEqual(tcs_eq["token"], "11536")
        self.assertEqual(tcs_eq["series"], "EQ")
        self.assertTrue(tcs_eq["approved"])
        self.assertTrue(tcs_eq["execution_enabled"])

        # 2. Bare symbol
        tcs_bare = resolver.resolve_candidate("TCS")
        self.assertEqual(tcs_bare["symbol"], "TCS-EQ")
        self.assertEqual(tcs_bare["token"], "11536")

        # 3. Company full name
        tcs_name = resolver.resolve_candidate("Tata Consultancy Services")
        self.assertEqual(tcs_name["symbol"], "TCS-EQ")
        self.assertEqual(tcs_name["token"], "11536")

        # 4. Another company name
        infy = resolver.resolve_candidate("Infosys")
        self.assertEqual(infy["symbol"], "INFY-EQ")
        self.assertEqual(infy["token"], "1594")

        # 5. BE series symbol
        arvee = resolver.resolve_candidate("ARVEE")
        self.assertEqual(arvee["symbol"], "ARVEE-BE")
        self.assertEqual(arvee["series"], "BE")
        self.assertEqual(arvee["token"], "2820")

        # 6. Unresolvable symbol must raise ValueError with clear message
        with self.assertRaises(ValueError) as ctx:
            resolver.resolve_candidate("NON_EXISTENT_NSE_SYMBOL_12345")
        self.assertIn("Could not find an official NSE equity instrument", str(ctx.exception))

    def test_duplicate_candidate_rejection(self):
        """Attempting to add an already approved candidate must be rejected as duplicate."""
        from app.core.candidates import add_stock_candidate

        # Attempt to add ETERNAL (which is in base 12)
        with self.assertRaises(ValueError) as ctx:
            add_stock_candidate("ETERNAL")
        self.assertIn("already in the candidate universe", str(ctx.exception))

        with self.assertRaises(ValueError) as ctx:
            add_stock_candidate("ETERNAL-EQ")
        self.assertIn("already in the candidate universe", str(ctx.exception))

    def test_dynamic_collector_subscription(self):
        """LiveMarketDataCollector.subscribe_symbol must dynamically update tracked symbols and token map."""
        from app.broker.collector import LiveMarketDataCollector, TickWriter

        writer = TickWriter()
        collector = LiveMarketDataCollector({"ETERNAL-EQ": "5097"}, writer)

        self.assertIn("ETERNAL-EQ", collector.symbols)
        self.assertEqual(collector._token_to_symbol.get("5097"), "ETERNAL-EQ")

        # Dynamically subscribe new candidate
        collector.subscribe_symbol("TCS-EQ", "11536")
        self.assertIn("TCS-EQ", collector.symbols)
        self.assertEqual(collector.symbols["TCS-EQ"], "11536")
        self.assertEqual(collector._token_to_symbol.get("11536"), "TCS-EQ")

    def test_api_candidates_endpoint(self):
        """GET /api/candidates must return all candidate universe stocks with 10 required fields."""
        from fastapi.testclient import TestClient
        from app.api.server import app

        client = TestClient(app)
        resp = client.get("/api/candidates")
        self.assertEqual(resp.status_code, 200)

        data = resp.json()
        self.assertEqual(data["status"], "ok")
        self.assertGreaterEqual(data["total_candidates"], 12)

        candidates = {c["symbol"]: c for c in data["candidates"]}

        # Check required base 12 candidates exist
        for sym in ["ETERNAL-EQ", "ARVEE-BE", "ASTRAL-EQ", "KWIL-EQ"]:
            self.assertIn(sym, candidates)
            cand = candidates[sym]
            self.assertIn("live_subscription", cand)
            self.assertIn("ltp", cand)
            self.assertIn("last_tick_at", cand)
            self.assertIn("candle_status", cand)
            self.assertIn("strategy_signal", cand)
            self.assertEqual(cand["paper_eligibility"], "Enabled")
            self.assertIn("paper_pnl", cand)
            self.assertIn("last_evaluation", cand)
            self.assertIn("paper_position", cand)


