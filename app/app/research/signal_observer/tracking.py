"""Forward price tracking for accepted BUY signal observations (research-only).

Strictly tracks hypothetical MFE, MAE, target-first vs SL-first vs AMBIGUOUS
outcomes without creating paper positions or calling broker order endpoints.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from app.intraday.costs import calculate_intraday_costs
from app.research.signal_observer.config import IST, SESSION_END_IST
from app.research.signal_observer.market_data import (
    MarketDataProvider,
    utc_naive_to_ist_iso,
)
from app.research.signal_observer.models import FeedHealthStatus, SignalTrackingSnapshot
from app.research.signal_observer.storage import ObserverStorage


@dataclass
class _ActiveSignalState:
    signal_id: int
    symbol: str
    entry_price: float
    stop_loss: float
    target: float
    quantity: int
    obs_time_utc: datetime
    last_checked_utc: datetime
    max_price: float
    min_price: float
    last_ltp: float
    status: str = "ACTIVE"


def _parse_ist_to_utc_naive(ist_iso: str) -> datetime:
    dt = datetime.fromisoformat(ist_iso)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=IST)
    return dt.astimezone(timezone.utc).replace(tzinfo=None)


def _compute_hypothetical_pnl(entry: float, exit_price: float, qty: int) -> tuple[float | None, float | None]:
    if entry <= 0 or exit_price <= 0 or qty <= 0:
        return None, None
    res = calculate_intraday_costs(buy_price=entry, sell_price=exit_price, quantity=qty)
    return float(res["net_pnl"]), float(res["total_charges"])


class ForwardSignalTracker:
    """Maintains forward tracking state across polls and observer restarts."""

    def __init__(self, storage: ObserverStorage):
        self.storage = storage
        self._active: dict[int, _ActiveSignalState] = {}

    def recover_from_storage(self) -> int:
        """Hydrate active un-terminated signals from signal_observer.db after restart."""
        rows = self.storage.get_active_signals_for_tracking()
        recovered = 0
        for row in rows:
            sid = int(row["id"])
            if sid in self._active:
                continue
            entry = float(row.get("proposed_entry") or row.get("reference_price") or 0.0)
            sl = float(row.get("proposed_stop_loss") or 0.0)
            tgt = float(row.get("proposed_target") or 0.0)
            if entry <= 0 or sl <= 0 or tgt <= 0:
                continue
            obs_utc = _parse_ist_to_utc_naive(str(row["observation_timestamp_ist"]))
            last_track_str = row.get("latest_tracking_timestamp_ist")
            last_checked_utc = (
                _parse_ist_to_utc_naive(str(last_track_str)) if last_track_str else obs_utc
            )
            latest_mfe = float(row.get("latest_mfe") or 0.0)
            latest_mae = float(row.get("latest_mae") or 0.0)
            last_ltp = float(row.get("latest_ltp") or entry)
            self._active[sid] = _ActiveSignalState(
                signal_id=sid,
                symbol=str(row["symbol"]),
                entry_price=entry,
                stop_loss=sl,
                target=tgt,
                quantity=max(1, int(row.get("proposed_quantity") or 1)),
                obs_time_utc=obs_utc,
                last_checked_utc=last_checked_utc,
                max_price=max(entry + latest_mfe, last_ltp),
                min_price=min(entry - latest_mae, last_ltp),
                last_ltp=last_ltp,
                status=str(row.get("latest_tracking_status") or "ACTIVE"),
            )
            recovered += 1
        return recovered

    def register_signal(self, signal_id: int, signal_row: dict[str, Any]) -> None:
        """Register a newly accepted signal for forward tracking if not already tracked."""
        if signal_id in self._active:
            return
        entry = float(signal_row.get("proposed_entry") or signal_row.get("reference_price") or 0.0)
        sl = float(signal_row.get("proposed_stop_loss") or 0.0)
        tgt = float(signal_row.get("proposed_target") or 0.0)
        if entry <= 0 or sl <= 0 or tgt <= 0:
            return
        obs_utc = _parse_ist_to_utc_naive(str(signal_row["observation_timestamp_ist"]))
        state = _ActiveSignalState(
            signal_id=signal_id,
            symbol=str(signal_row["symbol"]),
            entry_price=entry,
            stop_loss=sl,
            target=tgt,
            quantity=max(1, int(signal_row.get("proposed_quantity") or 1)),
            obs_time_utc=obs_utc,
            last_checked_utc=obs_utc,
            max_price=entry,
            min_price=entry,
            last_ltp=entry,
            status="ACTIVE",
        )
        self._active[signal_id] = state
        self.storage.record_tracking(
            SignalTrackingSnapshot(
                signal_id=signal_id,
                tracking_timestamp_ist=str(signal_row["observation_timestamp_ist"]),
                ltp=entry,
                favorable_excursion=0.0,
                adverse_excursion=0.0,
                target_touched=False,
                stop_loss_touched=False,
                time_elapsed_minutes=0.0,
                tracking_status="ACTIVE",
            )
        )

    def _resolve_same_candle_ambiguity(
        self,
        state: _ActiveSignalState,
        provider: MarketDataProvider,
        now_utc: datetime,
    ) -> SignalTrackingSnapshot | None:
        """Conservatively classify completed 1m bars touching both SL and Target."""
        c1m_res = provider.get_candle_series(state.symbol, interval="1min", days=1, now_utc=now_utc)
        df = c1m_res.df
        if df.empty:
            return None

        for _, bar in df.iterrows():
            raw_cs = bar["candle_start"]
            bar_start = raw_cs.to_pydatetime() if hasattr(raw_cs, "to_pydatetime") else raw_cs
            if bar_start.tzinfo is not None:
                bar_start = bar_start.astimezone(timezone.utc).replace(tzinfo=None)
            bar_end = bar_start + timedelta(minutes=1)
            if bar_end <= state.last_checked_utc:
                continue

            bar_high = float(bar["high"])
            bar_low = float(bar["low"])
            state.max_price = max(state.max_price, bar_high)
            state.min_price = min(state.min_price, bar_low)

            hit_tgt = bar_high >= state.target
            hit_sl = bar_low <= state.stop_loss
            if not (hit_tgt and hit_sl):
                continue

            bar_ticks = provider.get_ticks_between(
                state.symbol,
                max(state.obs_time_utc, bar_start),
                min(now_utc, bar_end),
            )
            first_tgt_ts: datetime | None = None
            first_sl_ts: datetime | None = None
            for t_utc, px in bar_ticks:
                if px >= state.target and first_tgt_ts is None:
                    first_tgt_ts = t_utc
                if px <= state.stop_loss and first_sl_ts is None:
                    first_sl_ts = t_utc

            elapsed = round(max(0.0, (bar_end - state.obs_time_utc).total_seconds() / 60.0), 3)
            mfe = round(max(0.0, state.max_price - state.entry_price), 4)
            mae = round(max(0.0, state.entry_price - state.min_price), 4)
            ts_ist = utc_naive_to_ist_iso(bar_end) or datetime.now(IST).isoformat()

            if first_tgt_ts is not None and (first_sl_ts is None or first_tgt_ts < first_sl_ts):
                net_pnl, charges = _compute_hypothetical_pnl(state.entry_price, state.target, state.quantity)
                return SignalTrackingSnapshot(state.signal_id, ts_ist, state.target, mfe, mae, True, False, elapsed, "TARGET_HIT", net_pnl, charges)
            if first_sl_ts is not None and (first_tgt_ts is None or first_sl_ts < first_tgt_ts):
                net_pnl, charges = _compute_hypothetical_pnl(state.entry_price, state.stop_loss, state.quantity)
                return SignalTrackingSnapshot(state.signal_id, ts_ist, state.stop_loss, mfe, mae, False, True, elapsed, "SL_HIT", net_pnl, charges)

            return SignalTrackingSnapshot(
                signal_id=state.signal_id,
                tracking_timestamp_ist=ts_ist,
                ltp=float(bar["close"]),
                favorable_excursion=mfe,
                adverse_excursion=mae,
                target_touched=True,
                stop_loss_touched=True,
                time_elapsed_minutes=elapsed,
                tracking_status="AMBIGUOUS",
                hypothetical_net_pnl=None,
                estimated_charges=None,
            )
        return None

    def update_all(
        self,
        provider: MarketDataProvider,
        feed_health: FeedHealthStatus,
        now_utc: datetime | None = None,
    ) -> list[SignalTrackingSnapshot]:
        """Advance tracking for every active signal using fresh ticks only."""
        ref_utc = (
            now_utc.astimezone(timezone.utc).replace(tzinfo=None)
            if (now_utc and now_utc.tzinfo)
            else (now_utc or datetime.now(timezone.utc).replace(tzinfo=None))
        )
        now_ist = ref_utc.replace(tzinfo=timezone.utc).astimezone(IST)
        updates: list[SignalTrackingSnapshot] = []

        for sid in list(self._active.keys()):
            state = self._active[sid]
            obs_ist = state.obs_time_utc.replace(tzinfo=timezone.utc).astimezone(IST)
            session_ended = (now_ist.date() > obs_ist.date()) or (
                now_ist.date() == obs_ist.date() and now_ist.time() >= SESSION_END_IST
            )

            ambig_or_bar_outcome = self._resolve_same_candle_ambiguity(state, provider, ref_utc)
            if ambig_or_bar_outcome is not None:
                self.storage.record_tracking(ambig_or_bar_outcome)
                updates.append(ambig_or_bar_outcome)
                self._active.pop(sid, None)
                self.storage.log_event(
                    "TRACKING_RESOLVED",
                    f"{state.symbol} signal #{sid} resolved via bar analysis: {ambig_or_bar_outcome.tracking_status}",
                    severity="WARN" if ambig_or_bar_outcome.tracking_status == "AMBIGUOUS" else "INFO",
                    symbol=state.symbol,
                    timestamp_ist=now_ist.isoformat(),
                )
                continue

            if not feed_health.feed_connected:
                if session_ended:
                    elapsed = round(max(0.0, (ref_utc - state.obs_time_utc).total_seconds() / 60.0), 3)
                    mfe = round(max(0.0, state.max_price - state.entry_price), 4)
                    mae = round(max(0.0, state.entry_price - state.min_price), 4)
                    net_pnl, charges = _compute_hypothetical_pnl(state.entry_price, state.last_ltp, state.quantity)
                    snap = SignalTrackingSnapshot(sid, now_ist.isoformat(), state.last_ltp, mfe, mae, False, False, elapsed, "SESSION_ENDED", net_pnl, charges)
                    self.storage.record_tracking(snap)
                    updates.append(snap)
                    self._active.pop(sid, None)
                continue

            ticks = provider.get_ticks_between(state.symbol, state.last_checked_utc, ref_utc)
            ticks = [(ts, px) for ts, px in ticks if ts > state.last_checked_utc and px > 0]

            ltp, _, tick_status, tick_utc, _ = provider.get_latest_tick(state.symbol, now_utc=ref_utc)
            if not ticks and tick_status == "LIVE_CONNECTED" and ltp is not None and ltp > 0:
                ticks = [(tick_utc or ref_utc, float(ltp))]

            if not ticks and not session_ended:
                continue

            terminal_snap: SignalTrackingSnapshot | None = None
            idx = 0
            while idx < len(ticks):
                cur_ts = ticks[idx][0]
                same_ts_prices: list[float] = []
                while idx < len(ticks) and ticks[idx][0] == cur_ts:
                    same_ts_prices.append(ticks[idx][1])
                    idx += 1

                for px in same_ts_prices:
                    state.max_price = max(state.max_price, px)
                    state.min_price = min(state.min_price, px)
                    state.last_ltp = px

                tgt_now = any(p >= state.target for p in same_ts_prices)
                sl_now = any(p <= state.stop_loss for p in same_ts_prices)
                mfe = round(max(0.0, state.max_price - state.entry_price), 4)
                mae = round(max(0.0, state.entry_price - state.min_price), 4)
                elapsed = round(max(0.0, (cur_ts - state.obs_time_utc).total_seconds() / 60.0), 3)
                ts_ist = utc_naive_to_ist_iso(cur_ts) or now_ist.isoformat()

                if tgt_now and sl_now:
                    terminal_snap = SignalTrackingSnapshot(sid, ts_ist, same_ts_prices[-1], mfe, mae, True, True, elapsed, "AMBIGUOUS", None, None)
                    break
                if sl_now:
                    exit_px = min(p for p in same_ts_prices if p <= state.stop_loss)
                    net_pnl, charges = _compute_hypothetical_pnl(state.entry_price, exit_px, state.quantity)
                    terminal_snap = SignalTrackingSnapshot(sid, ts_ist, exit_px, mfe, mae, False, True, elapsed, "SL_HIT", net_pnl, charges)
                    break
                if tgt_now:
                    exit_px = max(p for p in same_ts_prices if p >= state.target)
                    net_pnl, charges = _compute_hypothetical_pnl(state.entry_price, exit_px, state.quantity)
                    terminal_snap = SignalTrackingSnapshot(sid, ts_ist, exit_px, mfe, mae, True, False, elapsed, "TARGET_HIT", net_pnl, charges)
                    break

                state.last_checked_utc = cur_ts

            if terminal_snap is not None:
                self.storage.record_tracking(terminal_snap)
                updates.append(terminal_snap)
                self._active.pop(sid, None)
                self.storage.log_event(
                    "TRACKING_RESOLVED",
                    f"{state.symbol} signal #{sid} outcome={terminal_snap.tracking_status} @ Rs {terminal_snap.ltp:.2f} (MFE={terminal_snap.favorable_excursion:.2f}, MAE={terminal_snap.adverse_excursion:.2f})",
                    severity="INFO",
                    symbol=state.symbol,
                    timestamp_ist=terminal_snap.tracking_timestamp_ist,
                )
                continue

            mfe = round(max(0.0, state.max_price - state.entry_price), 4)
            mae = round(max(0.0, state.entry_price - state.min_price), 4)
            elapsed = round(max(0.0, (ref_utc - state.obs_time_utc).total_seconds() / 60.0), 3)

            if session_ended:
                net_pnl, charges = _compute_hypothetical_pnl(state.entry_price, state.last_ltp, state.quantity)
                snap = SignalTrackingSnapshot(sid, now_ist.isoformat(), state.last_ltp, mfe, mae, False, False, elapsed, "SESSION_ENDED", net_pnl, charges)
                self.storage.record_tracking(snap)
                updates.append(snap)
                self._active.pop(sid, None)
                self.storage.log_event(
                    "SESSION_ENDED",
                    f"{state.symbol} signal #{sid} closed tracking at 15:15 IST session end (LTP={state.last_ltp:.2f}).",
                    severity="INFO",
                    symbol=state.symbol,
                    timestamp_ist=now_ist.isoformat(),
                )
            else:
                snap = SignalTrackingSnapshot(sid, now_ist.isoformat(), state.last_ltp, mfe, mae, False, False, elapsed, "ACTIVE", None, None)
                self.storage.record_tracking(snap)
                updates.append(snap)
                state.last_checked_utc = ref_utc

        return updates
