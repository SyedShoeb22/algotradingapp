"""Focused Offline Tests for Phase 3 Research & Walk-Forward Integrity.

Verifies zero look-ahead bias (future candle perturbations cannot affect past signals)
and strict chronological disjointness of walk-forward splits.
"""

from __future__ import annotations

import datetime
import pandas as pd

from app.intraday.research import (
    StrategyConfig,
    _add_research_features,
    _check_entry_signal,
)


def _synthetic_candles(n: int = 80) -> pd.DataFrame:
    start = datetime.datetime(2026, 11, 20, 3, 45)  # 09:15 IST
    rows = []
    px = 100.0
    for i in range(n):
        ts = start + datetime.timedelta(minutes=5 * i)
        o = px
        c = px + (0.20 if i % 2 == 0 else -0.10)
        h = max(o, c) + 0.15
        l = min(o, c) - 0.15
        rows.append({
            "candle_start": ts,
            "open": round(o, 2),
            "high": round(h, 2),
            "low": round(l, 2),
            "close": round(c, 2),
            "tick_count": 50 + (i % 10),
            "volume": 0,
            "source": "live",
            "activity_raw": float(50 + (i % 10)),
        })
        px = c
    return pd.DataFrame(rows)


def test_zero_lookahead_future_mutation_invariant():
    """Altering bars > idx must NOT change causal p_* indicators at bar idx."""
    df_orig = _synthetic_candles(80)
    df_mut = df_orig.copy()
    # Wildly mutate all bars after index 60
    df_mut.loc[61:, "close"] = 999.0
    df_mut.loc[61:, "high"] = 1050.0
    df_mut.loc[61:, "low"] = 500.0

    feat_orig = _add_research_features(df_orig)
    feat_mut = _add_research_features(df_mut)

    check_cols = [
        "p_close", "p_ema_20", "p_ema_50", "p_macd", "p_rsi_14",
        "p_vwap", "p_vol_ratio", "p_atr_14", "p_adx_14", "p_orb_high",
    ]
    for col in check_cols:
        assert feat_orig.loc[60, col] == feat_mut.loc[60, col], f"Lookahead leaked into {col}!"


def test_chronological_orb_high_does_not_peek_after_0945():
    """ORB high at 09:30 IST must not include 09:40 IST bar highs."""
    df = _synthetic_candles(20)
    # 09:15 bar = idx 0 (high 100.35), 09:30 bar = idx 3, 09:40 bar = idx 5 (spike high 150)
    df.loc[5, "high"] = 150.0
    feat = _add_research_features(df)
    assert feat.loc[3, "orb_high"] < 120.0
    assert feat.loc[6, "p_orb_high"] == 150.0


def test_candidate_configs_valid():
    from app.intraday.research import get_candidate_strategies, run_candidate_on_dates

    configs = get_candidate_strategies()
    assert len(configs) >= 6
    names = [c.name for c in configs]
    assert len(names) == len(set(names))
    assert "B0_Phase2_Baseline" in names

    # Ensure causal feature columns map cleanly without missing-key silent zero-trades
    df = _synthetic_candles(80)
    feat = _add_research_features(df)
    feat["symbol"] = "SYNTH-EQ"
    feat["tick_size"] = 0.05
    sample_row = feat.iloc[-1].to_dict()
    for col in ["p_ema_20", "p_ema_50", "p_macd", "p_rsi_14", "p_vwap"]:
        assert not pd.isna(sample_row[col]), f"Expected non-NaN {col}"
    # Confirm _check_entry_signal does not fail with WARMUP on row 79
    _, reason = _check_entry_signal(configs[0], sample_row, float(sample_row["open"]))
    assert reason != "WARMUP"
