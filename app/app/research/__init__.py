"""Isolated historical market data research package.

Safety guarantees:
- Strictly REST-based historical data collection (zero WebSocket connections).
- Zero writes to the production SQLite database (algo_trading.db).
- Zero interaction with positional runner, live collector, intraday engine, or broker orders.
- All datasets, checkpoints, and reports are stored under ``research_data/``.
"""
