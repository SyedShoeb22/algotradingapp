"""Typed data structures for the isolated LIVE signal observer."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Optional


@dataclass(frozen=True)
class CandidateInfo:
    """Approved universe candidate metadata."""

    symbol: str
    name: str
    token: str
    exchange: str
    series: str
    tick_size: float
    approved: bool
    execution_enabled: bool
    eligible: bool
    eligibility_reason: str


@dataclass(frozen=True)
class FeedHealthStatus:
    """Health snapshot of the shared Angel One WebSocket collector (read-only)."""

    feed_connected: bool
    ws_lock_pid: Optional[int]
    ws_lock_alive: bool
    last_tick_utc: Optional[datetime]
    last_tick_ist: Optional[str]
    tick_age_seconds: Optional[float]
    reason: str


@dataclass(frozen=True)
class SignalEvaluationResult:
    """Complete research evaluation output for one symbol on one 5m candle."""

    observation_timestamp_ist: str
    symbol: str
    signal_type: str
    reference_price: Optional[float]
    proposed_entry: Optional[float]
    proposed_stop_loss: Optional[float]
    proposed_target: Optional[float]
    ema20: Optional[float]
    ema50: Optional[float]
    rsi14: Optional[float]
    macd: Optional[float]
    vwap: Optional[float]
    volume: Optional[float]
    buying_pressure_proxy: Optional[float]
    selling_pressure_proxy: Optional[float]
    estimated_net_rr: Optional[float]
    market_data_age_seconds: Optional[float]
    candle_timestamp: str
    accepted: bool
    rejection_reason: Optional[str]
    strategy_version: str
    proposed_quantity: int = 0
    macd_signal: Optional[float] = None
    macd_hist: Optional[float] = None
    activity_ratio: Optional[float] = None


@dataclass(frozen=True)
class SignalTrackingSnapshot:
    """Point-in-time or terminal forward tracking update for an accepted signal."""

    signal_id: int
    tracking_timestamp_ist: str
    ltp: float
    favorable_excursion: float
    adverse_excursion: float
    target_touched: bool
    stop_loss_touched: bool
    time_elapsed_minutes: float
    tracking_status: str
    hypothetical_net_pnl: Optional[float] = None
    estimated_charges: Optional[float] = None


@dataclass(frozen=True)
class ObserverEventRecord:
    """Structured research observer event record."""

    timestamp_ist: str
    event_type: str
    symbol: Optional[str]
    message: str
    severity: str