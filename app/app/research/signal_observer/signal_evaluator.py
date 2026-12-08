"""Baseline intraday signal evaluator for research observation only.

Reproduces existing strategy indicator & risk logic faithfully without creating
paper positions, writing to algo_trading.db, or optimizing strategy parameters.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import pandas as pd

from app.intraday.costs import compute_target_for_net_rr, evaluate_net_rr
from app.intraday.risk import calculate_position_size, is_entry_window_active
from app.intraday.strategy import (
    calculate_buying_selling_pressure_proxy,
    calculate_intraday_indicators,
)
from app.research.signal_observer.config import (
    CANDLE_LOOKBACK_DAYS,
    IST,
    MAX_LIVE_CANDLE_AGE_MINUTES,
    MAX_SELLER_STRENGTH_PCT,
    MAX_SLIPPAGE_SIGNAL_DEVIATION,
    MAX_TICK_AGE_SECONDS,
    MAX_TOTAL_LOSS_PER_TRADE,
    MIN_BUYER_STRENGTH_PCT,
    MIN_CANDLES_WARMUP,
    MIN_NET_RR_RATIO,
    REFERENCE_NOTIONAL_CAPITAL,
    STRATEGY_VERSION,
)
from app.research.signal_observer.market_data import (
    MarketDataProvider,
    utc_naive_to_ist_iso,
)
from app.research.signal_observer.models import (
    CandidateInfo,
    FeedHealthStatus,
    SignalEvaluationResult,
)


def _utc_naive(dt: datetime | None = None) -> datetime:
    ref = dt or datetime.now(timezone.utc)
    if ref.tzinfo is not None:
        return ref.astimezone(timezone.utc).replace(tzinfo=None)
    return ref


def _check_1min_timing(df_1min: pd.DataFrame | None) -> tuple[bool | None, str]:
    """Optional 1-minute timing confirmation when >= 5 completed 1m candles exist."""
    if df_1min is None or df_1min.empty or len(df_1min) < 5:
        return None, "1min candles unavailable"
    last_1m = df_1min.iloc[-1]
    c1 = float(last_1m["close"])
    o1 = float(last_1m["open"])
    ema9_1m = float(df_1min["close"].ewm(span=9, adjust=False, min_periods=5).mean().iloc[-1])
    if c1 >= o1 and c1 >= ema9_1m:
        return True, f"1min bullish timing confirmed (Close {c1:.2f} >= EMA9 {ema9_1m:.2f})"
    return False, f"1min timing weak (Close {c1:.2f}, Open {o1:.2f}, EMA9 {ema9_1m:.2f})"


def _fallback_candle_bucket_ist(now_ist: datetime) -> str:
    floored_min = (now_ist.minute // 5) * 5
    bucket = now_ist.replace(minute=floored_min, second=0, microsecond=0)
    return f"NO_CANDLE:{bucket.isoformat()}"


def _safe_float(val: Any, digits: int | None = None) -> float | None:
    if val is None or pd.isna(val):
        return None
    f = float(val)
    return round(f, digits) if digits is not None else f


def evaluate_symbol_signal(
    symbol: str,
    candidate: CandidateInfo | None,
    feed_health: FeedHealthStatus,
    provider: MarketDataProvider,
    now_utc: datetime | None = None,
) -> SignalEvaluationResult:
    """Evaluate one symbol using read-only LIVE data and return a research observation."""
    ref_utc = _utc_naive(now_utc)
    now_ist = ref_utc.replace(tzinfo=timezone.utc).astimezone(IST)
    obs_ts_ist = now_ist.isoformat()
    default_candle_ts = _fallback_candle_bucket_ist(now_ist)

    if candidate is None or not candidate.eligible:
        reason = (
            candidate.eligibility_reason
            if candidate is not None
            else f"Symbol \'{symbol}\' is not in the approved candidate universe."
        )
        return SignalEvaluationResult(
            observation_timestamp_ist=obs_ts_ist,
            symbol=symbol,
            signal_type="REJECTED",
            reference_price=None,
            proposed_entry=None,
            proposed_stop_loss=None,
            proposed_target=None,
            ema20=None,
            ema50=None,
            rsi14=None,
            macd=None,
            vwap=None,
            volume=None,
            buying_pressure_proxy=None,
            selling_pressure_proxy=None,
            estimated_net_rr=None,
            market_data_age_seconds=None,
            candle_timestamp=default_candle_ts,
            accepted=False,
            rejection_reason=reason,
            strategy_version=STRATEGY_VERSION,
        )

    ltp, tick_age, tick_status, _, _ = provider.get_latest_tick(symbol, now_utc=ref_utc)
    candle_res = provider.get_candle_series(symbol, interval="5min", days=CANDLE_LOOKBACK_DAYS, now_utc=ref_utc)
    df_5m = candle_res.df

    candle_start_utc: datetime | None = None
    candle_ts_ist = default_candle_ts
    if not df_5m.empty:
        raw_cs = df_5m.iloc[-1]["candle_start"]
        candle_start_utc = raw_cs.to_pydatetime() if hasattr(raw_cs, "to_pydatetime") else raw_cs
        if candle_start_utc is not None:
            candle_start_utc = _utc_naive(candle_start_utc)
            candle_ts_ist = utc_naive_to_ist_iso(candle_start_utc) or default_candle_ts

    reasons: list[str] = []
    if not feed_health.feed_connected:
        reasons.append(f"LIVE feed disconnected ({feed_health.reason})")

    window_ok, window_msg = is_entry_window_active(now_ist)
    if not window_ok:
        reasons.append(f"Entry window invalid: {window_msg}")

    c_live_tick = (tick_status == "LIVE_CONNECTED") and (ltp is not None and ltp > 0)
    if not c_live_tick:
        age_txt = f"{tick_age:.1f}s" if tick_age is not None else "N/A"
        reasons.append(f"Live tick {tick_status} (age={age_txt} > {MAX_TICK_AGE_SECONDS:.0f}s)")

    if candle_res.has_incomplete:
        reasons.append(candle_res.diagnostic or "Incomplete 5m candle rejected")
    if candle_res.has_invalid:
        reasons.append(candle_res.diagnostic or "Invalid 5m candle OHLC/activity rejected")

    if df_5m.empty:
        reasons.append("Missing 5m completed candle data")
        return SignalEvaluationResult(
            observation_timestamp_ist=obs_ts_ist,
            symbol=symbol,
            signal_type="REJECTED",
            reference_price=_safe_float(ltp),
            proposed_entry=None,
            proposed_stop_loss=None,
            proposed_target=None,
            ema20=None,
            ema50=None,
            rsi14=None,
            macd=None,
            vwap=None,
            volume=None,
            buying_pressure_proxy=None,
            selling_pressure_proxy=None,
            estimated_net_rr=None,
            market_data_age_seconds=_safe_float(tick_age, 3),
            candle_timestamp=candle_ts_ist,
            accepted=False,
            rejection_reason="; ".join(reasons),
            strategy_version=STRATEGY_VERSION,
        )

    if len(df_5m) < MIN_CANDLES_WARMUP:
        reasons.append(f"Insufficient 5m candles for warmup ({len(df_5m)} < {MIN_CANDLES_WARMUP})")
        return SignalEvaluationResult(
            observation_timestamp_ist=obs_ts_ist,
            symbol=symbol,
            signal_type="REJECTED",
            reference_price=_safe_float(ltp),
            proposed_entry=None,
            proposed_stop_loss=None,
            proposed_target=None,
            ema20=None,
            ema50=None,
            rsi14=None,
            macd=None,
            vwap=None,
            volume=_safe_float(df_5m.iloc[-1].get("activity_raw"), 2),
            buying_pressure_proxy=None,
            selling_pressure_proxy=None,
            estimated_net_rr=None,
            market_data_age_seconds=_safe_float(tick_age, 3),
            candle_timestamp=candle_ts_ist,
            accepted=False,
            rejection_reason="; ".join(reasons),
            strategy_version=STRATEGY_VERSION,
        )

    df = calculate_intraday_indicators(df_5m)
    last = df.iloc[-1]

    close = float(last["close"])
    open_p = float(last["open"])
    ema20 = _safe_float(last.get("ema_20"))
    ema20_prev = _safe_float(last.get("ema_20_prev"))
    ema50 = _safe_float(last.get("ema_50"))
    macd = _safe_float(last.get("macd"))
    macd_sig = _safe_float(last.get("macd_signal"))
    macd_hist = _safe_float(last.get("macd_hist"))
    vwap = _safe_float(last.get("vwap"))
    rsi = _safe_float(last.get("rsi_14"))
    rsi_prev = _safe_float(last.get("rsi_prev"))
    atr = _safe_float(last.get("atr_14"))
    vol_sma_20 = _safe_float(last.get("vol_sma_20"))
    vol_ratio = _safe_float(last.get("vol_ratio"))
    activity_raw = _safe_float(last.get("activity_raw")) or 0.0
    candle_source = str(last.get("source", ""))

    candle_age_min = (
        (ref_utc - (candle_start_utc + timedelta(minutes=5))).total_seconds() / 60.0
        if candle_start_utc is not None
        else 999.0
    )
    if candle_source != "live" or not (-1.0 <= candle_age_min <= MAX_LIVE_CANDLE_AGE_MINUTES):
        reasons.append(f"Latest 5m candle invalid/stale (source={candle_source}, age={candle_age_min:.1f}m)")

    recent_ticks = provider.get_recent_tick_prices(symbol, now_utc=ref_utc)
    pressure = calculate_buying_selling_pressure_proxy(last, recent_ticks)
    buy_proxy = float(pressure["buying_pressure_proxy"])
    sell_proxy = float(pressure["selling_pressure_proxy"])

    required_ind = (ema20, ema20_prev, ema50, macd, macd_sig, macd_hist, vwap, rsi, rsi_prev, atr)
    indicators_ready = all(v is not None for v in required_ind)
    if not indicators_ready:
        reasons.append("Required technical indicators unavailable (NaN)")

    volume_present = (activity_raw > 0) and (vol_sma_20 is not None and vol_sma_20 > 0) and (vol_ratio is not None)
    if not volume_present:
        reasons.append("Required volume/activity information missing")

    exec_price = float(ltp) if c_live_tick else None
    ref_price = exec_price if exec_price is not None else close

    c1m_res = provider.get_candle_series(symbol, interval="1min", days=2, now_utc=ref_utc)
    if c1m_res.has_incomplete or c1m_res.has_invalid:
        one_min_ok, one_min_msg = False, (c1m_res.diagnostic or "Incomplete/invalid 1m candle")
    else:
        one_min_ok, one_min_msg = _check_1min_timing(c1m_res.df)

    effective_atr = atr if (atr is not None and atr > 0) else (ref_price * 0.004)
    risk_per_share = min(max(1.5 * effective_atr, ref_price * 0.004), ref_price * 0.008)
    stop_loss = round(ref_price - risk_per_share, 2)
    qty = calculate_position_size(
        entry_price=ref_price,
        stop_loss_price=stop_loss,
        capital=REFERENCE_NOTIONAL_CAPITAL,
        available_cash=REFERENCE_NOTIONAL_CAPITAL,
        max_total_loss=MAX_TOTAL_LOSS_PER_TRADE,
    )
    target = compute_target_for_net_rr(
        entry_price=ref_price,
        stop_loss_price=stop_loss,
        quantity=qty if qty > 0 else None,
        min_net_rr=MIN_NET_RR_RATIO,
        tick_size=candidate.tick_size,
    )
    rr_eval = evaluate_net_rr(ref_price, stop_loss, target, max(qty, 1))
    est_net_rr = float(rr_eval["net_rr_ratio"])

    if qty < 1:
        reasons.append(f"Position sizing <= 0 shares under Rs {MAX_TOTAL_LOSS_PER_TRADE:.0f} risk cap")
    if est_net_rr < MIN_NET_RR_RATIO or rr_eval["net_reward"] <= 0:
        reasons.append(f"Net R:R {est_net_rr:.2f} below required 1:{MIN_NET_RR_RATIO}")

    if indicators_ready:
        if not (ema20 > ema50 and ema20 > ema20_prev):
            reasons.append(f"EMA20 ({ema20:.2f}, prev {ema20_prev:.2f}) <= EMA50 ({ema50:.2f}) or non-rising")
        if not (macd > macd_sig and macd_hist > 0):
            reasons.append(f"MACD ({macd:.3f}) <= Signal ({macd_sig:.3f}) or hist <= 0")
        if exec_price is not None and not (exec_price > vwap):
            reasons.append(f"LTP ({exec_price:.2f}) <= VWAP ({vwap:.2f})")
        if not (52.0 <= rsi <= 68.0 and rsi > rsi_prev):
            reasons.append(f"RSI ({rsi:.1f}, prev {rsi_prev:.1f}) not rising in [52, 68]")

    if volume_present and vol_ratio < 1.0:
        reasons.append(f"Activity ratio ({vol_ratio:.2f}x) < 1.0x SMA20")
    if not (close > open_p):
        reasons.append(f"Non-bullish candle (Close {close:.2f} <= Open {open_p:.2f})")
    if not (buy_proxy >= MIN_BUYER_STRENGTH_PCT and sell_proxy <= MAX_SELLER_STRENGTH_PCT):
        reasons.append(
            f"Buying pressure proxy {buy_proxy:.1f}% < 80% / Selling {sell_proxy:.1f}% > 20% ({pressure['proxy_source']})"
        )
    if exec_price is not None and close > 0 and abs(exec_price - close) / close > MAX_SLIPPAGE_SIGNAL_DEVIATION:
        reasons.append(f"LTP ({exec_price:.2f}) deviated >0.5% from close ({close:.2f})")
    if one_min_ok is False:
        reasons.append(one_min_msg)

    accepted = len(reasons) == 0
    return SignalEvaluationResult(
        observation_timestamp_ist=obs_ts_ist,
        symbol=symbol,
        signal_type="BUY" if accepted else "REJECTED",
        reference_price=_safe_float(ref_price, 4),
        proposed_entry=_safe_float(exec_price, 4) if accepted else None,
        proposed_stop_loss=stop_loss,
        proposed_target=target,
        ema20=_safe_float(ema20, 4),
        ema50=_safe_float(ema50, 4),
        rsi14=_safe_float(rsi, 2),
        macd=_safe_float(macd, 4),
        vwap=_safe_float(vwap, 4),
        volume=_safe_float(activity_raw, 2),
        buying_pressure_proxy=round(buy_proxy, 2),
        selling_pressure_proxy=round(sell_proxy, 2),
        estimated_net_rr=round(est_net_rr, 4),
        market_data_age_seconds=_safe_float(tick_age, 3),
        candle_timestamp=candle_ts_ist,
        accepted=accepted,
        rejection_reason=None if accepted else "; ".join(reasons),
        strategy_version=STRATEGY_VERSION,
        proposed_quantity=int(qty) if qty > 0 else 0,
        macd_signal=_safe_float(macd_sig, 4),
        macd_hist=_safe_float(macd_hist, 4),
        activity_ratio=_safe_float(vol_ratio, 3),
    )
