"""Isolated, read-only LIVE signal observer for Phase 5+ forward research.

Strictly read-only with respect to production trading:
- Never starts or invokes IntradayPaperEngine.
- Never opens a second Angel One WebSocket or touches angel_one_ws.lock.
- Never writes to algo_trading.db or calls any broker order endpoint.
- Stores research observations solely in research_data/signal_observer/signal_observer.db.
"""

from app.research.signal_observer.observer import SignalObserver

__all__ = ["SignalObserver"]