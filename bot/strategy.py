"""Trend-following strategy.

Long:  fast EMA crosses above slow EMA while price is above the long trend EMA.
       Stop at entry - stop_atr * ATR, trailed upward as a chandelier stop
       (highest close since entry - trail_atr * ATR). Exit on a bearish cross.
Short: the mirror image (futures only): fast EMA crosses below slow EMA while
       price is below the trend EMA. Stop above entry, trailed downward from the
       lowest close. Exit on a bullish cross.

The same functions drive the backtest and the live engine, so what you test is
what runs.
"""
from dataclasses import dataclass

import pandas as pd

from .indicators import atr, ema


@dataclass
class StrategyParams:
    fast: int = 20
    slow: int = 50
    trend: int = 200
    atr_period: int = 14
    stop_atr: float = 2.5
    trail_atr: float = 3.0


def add_indicators(df: pd.DataFrame, p: StrategyParams) -> pd.DataFrame:
    df = df.copy()
    df["ema_fast"] = ema(df["close"], p.fast)
    df["ema_slow"] = ema(df["close"], p.slow)
    df["ema_trend"] = ema(df["close"], p.trend)
    df["atr"] = atr(df, p.atr_period)
    above = df["ema_fast"] > df["ema_slow"]
    df["cross_up"] = above & ~above.shift(1, fill_value=False)
    df["cross_down"] = ~above & above.shift(1, fill_value=False)
    df["entry_signal"] = df["cross_up"] & (df["close"] > df["ema_trend"])
    df["short_signal"] = df["cross_down"] & (df["close"] < df["ema_trend"])
    return df


def initial_stop(entry_price: float, atr_value: float, p: StrategyParams, side: str = "long") -> float:
    if side == "short":
        return entry_price + p.stop_atr * atr_value
    return entry_price - p.stop_atr * atr_value


def trailed_stop(current_stop: float, extreme_close: float, atr_value: float, p: StrategyParams,
                 side: str = "long") -> float:
    """Stops only ever move in the trade's favour.

    extreme_close is the highest close since entry for a long, the lowest for a short.
    """
    if side == "short":
        return min(current_stop, extreme_close + p.trail_atr * atr_value)
    return max(current_stop, extreme_close - p.trail_atr * atr_value)
