"""Dedicated Intraday Momentum Strategy with Strict Loss-Reduction Confirmations.

Signal & Risk-Reduction Rules:
1. Live Data Integrity (Fail-Closed):
   - Requires LIVE_CONNECTED tick (age <= 5.0s) and fresh completed 'live' 5m candle.
   - Never substitutes candle close for missing/stale live entry price.
2. Multi-Indicator Confirmation (5-minute completed candles):
   - EMA(20) > EMA(50) AND EMA(20) rising slope.
   - MACD(12,26,9) > MACD Signal AND MACD Histogram > 0.
   - Price > Session VWAP (reset daily at 09:15 IST).
   - RSI(14) in [52, 68] AND RSI rising (rsi_14 > prev rsi_14).
   - Source-normalized Activity >= 1.0x 20-period SMA (historical volume vs live tick_count kept separate).
   - Bullish candle (Close > Open) + Buying Pressure Proxy >= 80% (Selling Pressure Proxy <= 20%).
   - Optional 1-minute timing confirmation when 1m live candles are present.
3. Cost-Aware Targets:
   - Stop-Loss: 1.5 * ATR(14) clamped [0.4%, 0.8%].
   - Target: computed for minimum 1:2.5 net reward/risk AFTER all estimated charges & slippage.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.database import engine
from app.core.models import MarketTick
from app.intraday.costs import compute_target_for_net_rr
from app.intraday.models import IntradayPosition

IST = ZoneInfo("Asia/Kolkata")
MAX_TICK_AGE_SECONDS = 5.0
MAX_LIVE_CANDLE_AGE_MINUTES = 10.0

MIN_BUYER_STRENGTH_PCT = 80.0
MAX_SELLER_STRENGTH_PCT = 20.0
MIN_NET_RR_RATIO = 2.5

CANDLE_QUERY = """
SELECT candle_start, open, high, low, close, tick_count, volume, source
FROM candles
WHERE symbol = :symbol AND interval = :interval AND candle_start >= :since
ORDER BY candle_start ASC
"""


def load_intraday_candles(
    symbol: str,
    interval: str = "5min",
    days: int = 7,
    now_utc: datetime | None = None,
) -> pd.DataFrame:
    """Load candles for intraday indicators while preserving source-specific volume/tick_count."""
    ref_utc = now_utc or datetime.now(timezone.utc).replace(tzinfo=None)
    since = ref_utc - timedelta(days=days)
    params = {
        "symbol": symbol,
        "interval": interval,
        "since": since,
    }

    with engine.connect() as conn:
        df = pd.read_sql_query(text(CANDLE_QUERY), conn, params=params)

    if df.empty:
        return df

    df["candle_start"] = pd.to_datetime(df["candle_start"])
    for col in ["open", "high", "low", "close", "tick_count", "volume"]:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0)

    if "source" not in df.columns:
        df["source"] = "live"

    # Keep volume and tick_count scale-consistent per source:
    # historical candles record real traded share volume; live candles record LTP tick_count.
    df["activity_raw"] = np.where(
        df["volume"] > 0,
        df["volume"].astype(float),
        df["tick_count"].astype(float),
    )
    df["effective_volume"] = df["activity_raw"]

    df = df.dropna(subset=["close"]).reset_index(drop=True)
    return df


def calculate_intraday_indicators(df: pd.DataFrame) -> pd.DataFrame:
    """Compute EMA(20/50), MACD(12,26,9), RSI(14), ATR(14), source-normalized Activity SMA(20), and daily IST VWAP."""
    if df.empty or len(df) < 5:
        return df

    df = df.copy()

    if "activity_raw" not in df.columns:
        vol_col = pd.to_numeric(df.get("volume", 0), errors="coerce").fillna(0.0)
        tick_col = pd.to_numeric(df.get("tick_count", 0), errors="coerce").fillna(0.0)
        df["activity_raw"] = np.where(vol_col > 0, vol_col, tick_col)
    if "source" not in df.columns:
        df["source"] = "live"

    # 1. EMAs & Slope
    df["ema_20"] = df["close"].ewm(span=20, adjust=False, min_periods=20).mean()
    df["ema_50"] = df["close"].ewm(span=50, adjust=False, min_periods=50).mean()
    df["ema_20_prev"] = df["ema_20"].shift(1)
    df["ema_20_slope"] = df["ema_20"] - df["ema_20_prev"]

    # 2. MACD (12, 26, 9)
    ema_12 = df["close"].ewm(span=12, adjust=False, min_periods=12).mean()
    ema_26 = df["close"].ewm(span=26, adjust=False, min_periods=26).mean()
    df["macd"] = ema_12 - ema_26
    df["macd_signal"] = df["macd"].ewm(span=9, adjust=False, min_periods=9).mean()
    df["macd_hist"] = df["macd"] - df["macd_signal"]

    # 3. RSI (14, Wilder's smoothing) & Prev RSI
    delta = df["close"].diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()
    avg_loss = loss.ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()
    rs = avg_gain / avg_loss.replace(0, np.nan)
    df["rsi_14"] = 100 - (100 / (1 + rs))
    df.loc[(avg_loss == 0) & (avg_gain > 0), "rsi_14"] = 100.0
    df.loc[(avg_loss == 0) & (avg_gain == 0), "rsi_14"] = 50.0
    df["rsi_prev"] = df["rsi_14"].shift(1)

    # 4. ATR (14)
    high = df["high"]
    low = df["low"]
    prev_close = df["close"].shift(1)
    tr1 = high - low
    tr2 = (high - prev_close).abs()
    tr3 = (low - prev_close).abs()
    tr = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)
    df["atr_14"] = tr.rolling(14, min_periods=14).mean()

    # 5. Source-isolated Activity 20-SMA & Ratio (never mixes historical share volume with live tick_count)
    df["vol_sma_20"] = df.groupby("source", sort=False)["activity_raw"].transform(
        lambda s: s.rolling(20, min_periods=5).mean()
    )
    df["vol_ratio"] = np.where(
        df["vol_sma_20"] > 0,
        df["activity_raw"] / df["vol_sma_20"],
        np.nan,
    )

    # 6. Session VWAP (reset at 09:15 IST each trading date, grouped by IST date & source)
    if df["candle_start"].dt.tz is None:
        candle_utc = df["candle_start"].dt.tz_localize("UTC")
    else:
        candle_utc = df["candle_start"].dt.tz_convert("UTC")
    df["candle_ist"] = candle_utc.dt.tz_convert(IST)
    df["ist_date"] = df["candle_ist"].dt.date

    typical_price = (df["high"] + df["low"] + df["close"]) / 3.0
    act = df["activity_raw"].clip(lower=0.0)
    # Use 1.0 weight only within rows of the same session if activity is 0
    weight = np.where(act > 0, act, 1.0)
    df["_tp_vol"] = typical_price * weight
    df["_vol_w"] = weight

    cum_tp_vol = df.groupby(["ist_date", "source"], sort=False)["_tp_vol"].cumsum()
    cum_vol = df.groupby(["ist_date", "source"], sort=False)["_vol_w"].cumsum()
    df["vwap"] = np.where(cum_vol > 0, cum_tp_vol / cum_vol, typical_price)
    df = df.drop(columns=["_tp_vol", "_vol_w"])

    # 7. Candle Close Location Value (CLV) Buying Pressure Proxy (0..100%)
    bar_range = df["high"] - df["low"]
    df["clv_buying_pct"] = np.where(
        bar_range > 0,
        ((df["close"] - df["low"]) / bar_range) * 100.0,
        np.where(df["close"] > df["open"], 100.0, np.where(df["close"] < df["open"], 0.0, 50.0)),
    )

    return df


def calculate_buying_selling_pressure_proxy(
    candle_row: pd.Series | dict[str, Any],
    recent_ticks: list[float] | None = None,
) -> dict[str, Any]:
    """Calculate clearly labelled buying/selling pressure proxy (0-100%).

    Uses Candle Close Location Value (CLV) combined with recent LTP uptick/downtick
    flow when >= 5 non-flat ticks are available. Does NOT represent order-book depth.
    """
    high = float(candle_row.get("high", 0.0) or 0.0)
    low = float(candle_row.get("low", 0.0) or 0.0)
    close = float(candle_row.get("close", 0.0) or 0.0)
    open_p = float(candle_row.get("open", 0.0) or 0.0)

    bar_range = high - low
    if bar_range > 0:
        clv_pct = ((close - low) / bar_range) * 100.0
    elif close > open_p:
        clv_pct = 100.0
    elif close < open_p:
        clv_pct = 0.0
    else:
        clv_pct = 50.0
    clv_pct = max(0.0, min(100.0, clv_pct))

    tick_buy_pct: float | None = None
    upticks = 0
    downticks = 0
    if recent_ticks and len(recent_ticks) >= 2:
        for i in range(1, len(recent_ticks)):
            if recent_ticks[i] > recent_ticks[i - 1]:
                upticks += 1
            elif recent_ticks[i] < recent_ticks[i - 1]:
                downticks += 1

    if (upticks + downticks) >= 5:
        tick_buy_pct = (upticks / (upticks + downticks)) * 100.0
        buying_proxy = 0.60 * clv_pct + 0.40 * tick_buy_pct
        proxy_source = "CANDLE_CLV_AND_TICK_FLOW_PROXY"
    else:
        buying_proxy = clv_pct
        proxy_source = "CANDLE_CLV_PROXY"

    buying_proxy = round(max(0.0, min(100.0, buying_proxy)), 1)
    selling_proxy = round(100.0 - buying_proxy, 1)

    return {
        "buying_pressure_proxy": buying_proxy,
        "selling_pressure_proxy": selling_proxy,
        "clv_pct": round(clv_pct, 1),
        "tick_flow_buy_pct": round(tick_buy_pct, 1) if tick_buy_pct is not None else None,
        "upticks": upticks,
        "downticks": downticks,
        "proxy_source": proxy_source,
        "proxy_disclaimer": "Proxy derived from candle location & tick uptick/downtick flow (not order-book depth)",
    }


def get_recent_tick_prices(
    db: Session | None,
    symbol: str,
    lookback_minutes: int = 5,
    limit: int = 100,
    now_utc: datetime | None = None,
) -> list[float]:
    """Fetch recent LTP sequence for uptick/downtick flow proxy."""
    if db is None:
        return []
    ref_utc = now_utc or datetime.now(timezone.utc).replace(tzinfo=None)
    since = ref_utc - timedelta(minutes=lookback_minutes)
    ticks = (
        db.query(MarketTick.ltp)
        .filter(
            MarketTick.symbol == symbol,
            MarketTick.received_at >= since,
            MarketTick.ltp > 0,
        )
        .order_by(MarketTick.received_at.asc(), MarketTick.id.asc())
        .limit(limit)
        .all()
    )
    return [float(t[0]) for t in ticks if t[0] and t[0] > 0]


def get_latest_live_tick(
    db: Session | None,
    symbol: str,
    now_utc: datetime | None = None,
) -> tuple[float | None, float | None, str]:
    """Fetch latest tick from market_ticks table and compute tick age in seconds."""
    if db is None:
        return None, None, "NO_TICKS"

    tick = (
        db.query(MarketTick)
        .filter(MarketTick.symbol == symbol)
        .order_by(MarketTick.received_at.desc())
        .first()
    )
    if not tick or tick.ltp is None or float(tick.ltp) <= 0:
        return None, None, "NO_TICKS"

    ref_utc = now_utc or datetime.now(timezone.utc).replace(tzinfo=None)
    tick_time = tick.received_at.replace(tzinfo=None) if tick.received_at else None
    if tick_time is None:
        return float(tick.ltp), None, "STALE"

    age = (ref_utc - tick_time).total_seconds()
    status = "LIVE_CONNECTED" if (-5.0 <= age <= MAX_TICK_AGE_SECONDS) else "STALE"
    return float(tick.ltp), age, status


def _check_1min_confirmation(
    df_1min: pd.DataFrame | None,
    now_utc: datetime | None = None,
) -> tuple[bool | None, str]:
    """Optional 1-minute timing check when fresh 1m live candles exist."""
    if df_1min is None or df_1min.empty or len(df_1min) < 5:
        return None, "1min candles unavailable"

    last_1m = df_1m.iloc[-1]
    c1 = float(last_1m["close"])
    o1 = float(last_1m["open"])
    ema9_1m = float(df_1m["close"].ewm(span=9, adjust=False, min_periods=5).mean().iloc[-1])

    if c1 >= o1 and c1 >= ema9_1m:
        return True, f"1min bullish timing confirmed (Close {c1:.2f} >= EMA9 {ema9_1m:.2f})"
    return False, f"1min timing weak (Close {c1:.2f}, Open {o1:.2f}, EMA9 {ema9_1m:.2f})"


def evaluate_intraday_signal(
    db: Session | None,
    symbol: str,
    df_candles: pd.DataFrame | None = None,
    df_1min: pd.DataFrame | None = None,
    recent_ticks: list[float] | None = None,
    live_tick_override: tuple[float | None, float | None, str] | None = None,
    now_utc: datetime | None = None,
    tick_size: float = 0.05,
    require_live_candle: bool = True,
) -> dict[str, Any]:
    """Evaluate strict intraday momentum strategy for a candidate symbol."""
    ref_utc = now_utc or datetime.now(timezone.utc).replace(tzinfo=None)

    if live_tick_override is not None:
        ltp, tick_age, tick_status = live_tick_override
    else:
        ltp, tick_age, tick_status = get_latest_live_tick(db, symbol, now_utc=ref_utc)

    if df_candles is None or df_candles.empty:
        df_candles = load_intraday_candles(symbol, interval="5min", days=7, now_utc=ref_utc)

    if df_candles.empty or len(df_candles) < 50:
        return {
            "symbol": symbol,
            "signal": "HOLD",
            "reason": f"Insufficient 5m candles for EMA50 warmup ({len(df_candles)} available, need >= 50).",
            "ltp": ltp,
            "tick_age": tick_age,
            "tick_status": tick_status,
            "ema_20": None,
            "ema_50": None,
            "vwap": None,
            "rsi": None,
            "macd": None,
            "macd_signal": None,
            "macd_hist": None,
            "buying_pressure_proxy": None,
            "selling_pressure_proxy": None,
            "stop_loss": None,
            "target": None,
            "candle_start": None,
        }

    df = calculate_intraday_indicators(df_candles)
    last = df.iloc[-1]

    close = float(last["close"])
    open_p = float(last["open"])
    ema20 = float(last["ema_20"]) if pd.notna(last.get("ema_20")) else 0.0
    ema20_prev = float(last["ema_20_prev"]) if pd.notna(last.get("ema_20_prev")) else 0.0
    ema50 = float(last["ema_50"]) if pd.notna(last.get("ema_50")) else 0.0
    macd = float(last["macd"]) if pd.notna(last.get("macd")) else 0.0
    macd_sig = float(last["macd_signal"]) if pd.notna(last.get("macd_signal")) else 0.0
    macd_hist = float(last["macd_hist"]) if pd.notna(last.get("macd_hist")) else 0.0
    vwap = float(last["vwap"]) if pd.notna(last.get("vwap")) else 0.0
    rsi = float(last["rsi_14"]) if pd.notna(last.get("rsi_14")) else 50.0
    rsi_prev = float(last["rsi_prev"]) if pd.notna(last.get("rsi_prev")) else rsi
    vol_ratio = float(last["vol_ratio"]) if pd.notna(last.get("vol_ratio")) else 0.0
    atr = float(last["atr_14"]) if pd.notna(last.get("atr_14")) else 0.0
    candle_source = str(last.get("source", ""))
    candle_start = last["candle_start"].to_pydatetime() if hasattr(last["candle_start"], "to_pydatetime") else None
    if candle_start and candle_start.tzinfo is not None:
        candle_start_naive = candle_start.astimezone(timezone.utc).replace(tzinfo=None)
    else:
        candle_start_naive = candle_start

    # Pressure proxy (candle CLV + uptick/downtick flow)
    ticks_seq = recent_ticks if recent_ticks is not None else get_recent_tick_prices(db, symbol, now_utc=ref_utc)
    pressure = calculate_buying_selling_pressure_proxy(last, ticks_seq)
    buy_proxy = pressure["buying_pressure_proxy"]
    sell_proxy = pressure["selling_pressure_proxy"]

    # Live data validity gates (NEVER substitute candle close for a stale/missing live entry price)
    c_live_tick = (tick_status == "LIVE_CONNECTED") and (ltp is not None and ltp > 0)
    candle_age_min = (
        (ref_utc - (candle_start_naive + timedelta(minutes=5))).total_seconds() / 60.0
        if candle_start_naive is not None
        else 999.0
    )
    if require_live_candle:
        c_live_candle = (candle_source == "live") and (-1.0 <= candle_age_min <= MAX_LIVE_CANDLE_AGE_MINUTES)
    else:
        c_live_candle = True

    exec_price = float(ltp) if c_live_tick else None

    # Indicator & Confirmation Gates
    c_trend = (ema20 > 0 and ema50 > 0 and ema20 > ema50 and ema20 > ema20_prev)
    c_macd = (macd > macd_sig and macd_hist > 0)
    c_vwap = (exec_price > vwap) if (exec_price is not None and vwap > 0) else False
    c_rsi = (52.0 <= rsi <= 68.0 and rsi > rsi_prev)
    c_vol = vol_ratio >= 1.0
    c_candle = close > open_p
    c_pressure = (buy_proxy >= MIN_BUYER_STRENGTH_PCT and sell_proxy <= MAX_SELLER_STRENGTH_PCT)
    c_slippage = (abs(exec_price - close) / close <= 0.005) if (exec_price is not None and close > 0) else False

    one_min_ok, one_min_msg = _check_1min_confirmation(df_1min, now_utc=ref_utc)
    c_1min = True if one_min_ok is None else one_min_ok

    # Compute Stop-Loss and 1:2.5 Net R:R Target using valid live price (or display fallback only for scanner metadata)
    ref_price = exec_price if exec_price is not None else close
    effective_atr = atr if atr > 0 else (ref_price * 0.004)
    risk_per_share = min(max(1.5 * effective_atr, ref_price * 0.004), ref_price * 0.008)
    stop_loss = round(ref_price - risk_per_share, 2)
    target = compute_target_for_net_rr(
        entry_price=ref_price,
        stop_loss_price=stop_loss,
        min_net_rr=MIN_NET_RR_RATIO,
        tick_size=tick_size,
    )

    reasons: list[str] = []
    if not c_live_tick:
        age_txt = f"{tick_age:.1f}s" if tick_age is not None else "N/A"
        reasons.append(f"Live tick {tick_status} (age={age_txt} > {MAX_TICK_AGE_SECONDS:.0f}s; close fallback disabled)")
    if not c_live_candle:
        reasons.append(f"Latest 5m candle invalid/stale (source={candle_source}, age={candle_age_min:.1f}m)")
    if not c_trend:
        reasons.append(f"EMA20 ({ema20:.2f}, prev {ema20_prev:.2f}) <= EMA50 ({ema50:.2f}) or non-rising")
    if not c_macd:
        reasons.append(f"MACD ({macd:.3f}) <= Signal ({macd_sig:.3f}) or hist <= 0")
    if exec_price is not None and not c_vwap:
        reasons.append(f"LTP ({exec_price:.2f}) <= VWAP ({vwap:.2f})")
    if not c_rsi:
        reasons.append(f"RSI ({rsi:.1f}, prev {rsi_prev:.1f}) not rising in [52, 68]")
    if not c_vol:
        reasons.append(f"Activity ratio ({vol_ratio:.2f}x) < 1.0x SMA20")
    if not c_candle:
        reasons.append(f"Non-bullish candle (Close {close:.2f} <= Open {open_p:.2f})")
    if not c_pressure:
        reasons.append(
            f"Buying pressure proxy {buy_proxy:.1f}% < 80% / Selling {sell_proxy:.1f}% > 20% ({pressure['proxy_source']})"
        )
    if exec_price is not None and not c_slippage:
        reasons.append(f"LTP ({exec_price:.2f}) deviated >0.5% from close ({close:.2f})")
    if one_min_ok is False:
        reasons.append(one_min_msg)

    all_passed = (
        c_live_tick
        and c_live_candle
        and c_trend
        and c_macd
        and c_vwap
        and c_rsi
        and c_vol
        and c_candle
        and c_pressure
        and c_slippage
        and c_1min
    )

    if all_passed:
        signal = "BUY"
        reason = (
            f"Confirmed BUY: EMA20>{ema50:.2f} rising, MACD>{macd_sig:.3f}, "
            f"LTP>VWAP, RSI {rsi:.1f} rising, BuyProxy {buy_proxy:.1f}% (>=80%)."
        )
    else:
        signal = "HOLD"
        reason = "; ".join(reasons)

    return {
        "symbol": symbol,
        "signal": signal,
        "reason": reason,
        "ltp": exec_price if exec_price is not None else ltp,
        "tick_age": tick_age,
        "tick_status": tick_status,
        "ema_20": round(ema20, 2),
        "ema_50": round(ema50, 2),
        "vwap": round(vwap, 2),
        "rsi": round(rsi, 1),
        "macd": round(macd, 4),
        "macd_signal": round(macd_sig, 4),
        "macd_hist": round(macd_hist, 4),
        "vol_ratio": round(vol_ratio, 2),
        "buying_pressure_proxy": buy_proxy,
        "selling_pressure_proxy": sell_proxy,
        "pressure_proxy_source": pressure["proxy_source"],
        "stop_loss": stop_loss,
        "target": target,
        "candle_start": candle_start_naive,
    }


def evaluate_position_exit(
    position: IntradayPosition,
    current_ltp: float,
    is_square_off_time: bool,
    latest_candle: dict[str, Any] | None = None,
) -> tuple[bool, str]:
    """Check if an open intraday position should be closed."""
    # 1. Mandatory 15:15 IST Square-Off
    if is_square_off_time:
        return True, "AUTO_SQUARE_OFF"

    # 2. Stop-Loss Trigger
    if current_ltp <= position.stop_loss:
        return True, "STOP_LOSS"

    # 3. Target Reached Trigger
    if current_ltp >= position.target:
        return True, "TARGET"

    # 4. Bearish Reversal Check (completed 5m candle + indicators: structural breakdown below both EMA50 and VWAP)
    if latest_candle:
        close = float(latest_candle.get("close", 0.0) or 0.0)
        ema50 = float(latest_candle.get("ema_50", 0.0) or 0.0)
        vwap = float(latest_candle.get("vwap", 0.0) or 0.0)

        if close > 0 and ema50 > 0 and vwap > 0 and close < ema50 and close < vwap:
            return True, "BEARISH_REVERSAL"

    return False, "HOLD"
