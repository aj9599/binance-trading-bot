"""How close is the next trade signal? Display only: nothing here places or changes orders.

Two parts, both shown per coin in the dashboard:

* outlook(): from the current candles, how far EMA fast is from EMA slow, whether that gap is
  shrinking, a rough "at this pace in ~N candles" and the closing price that would make the two
  cross already on the next candle. Plus whether the EMA trend filter would let that cross become
  a trade.
* history_stats(): from about two years of candles, how often a real signal (cross + trend
  filter) came for this coin, the usual and the longest wait between two signals, and how the
  current wait compares.

Both are estimates from the past. Markets do not follow a schedule.
"""
import time

import pandas as pd

from .strategy import StrategyParams, add_indicators

PACE_CANDLES = 6          # the gap's pace is measured over the last 6 candles (one day on 4h)
SERIES_CANDLES = 42       # gap history for the small chart (one week on 4h)
HISTORY_CANDLES = 4400    # about two years of 4h candles
HISTORY_MAX_AGE = 12 * 3600

# How long it actually took until the next EMA cross, by what "at this pace" said at the time.
# Measured on 4h candles of BTC, ETH, SOL, ADA, BNB and XRP, 2021-2026 (about 85,000 candles):
# (estimate up to N candles, 25th percentile, median, 75th percentile of the real wait, in candles).
# The simple estimate is good for the last one or two candles and too optimistic beyond that,
# because the EMAs usually slow down as they get close.
CALIBRATION = [
    (1, 1, 1, 2), (2, 2, 2, 5), (4, 3, 5, 18), (8, 5, 11, 36), (15, 10, 23, 53),
    (30, 16, 34, 69), (60, 20, 41, 80), (float("inf"), 24, 48, 85),
]


def typical_wait(eta_candles: float | None) -> tuple:
    """(25th percentile, median, 75th percentile) of the real wait in candles, from the table above."""
    e = float("inf") if eta_candles is None else eta_candles
    for limit, q1, q2, q3 in CALIBRATION:
        if e <= limit:
            return q1, q2, q3
    return CALIBRATION[-1][1:]


def _alpha(period: int) -> float:
    return 2 / (period + 1)


def cross_price(fast: float, slow: float, p: StrategyParams) -> float | None:
    """Closing price of the next candle at which EMA fast would end up exactly on EMA slow."""
    af, as_ = _alpha(p.fast), _alpha(p.slow)
    if af == as_:
        return None
    price = (slow * (1 - as_) - fast * (1 - af)) / (af - as_)
    return price if price > 0 else None


def outlook(df: pd.DataFrame, p: StrategyParams, shorts: bool) -> dict | None:
    """Where the EMAs stand and how fast they move towards each other. df has add_indicators() columns."""
    if len(df) < PACE_CANDLES + 2:
        return None
    gap = (df["ema_fast"] / df["ema_slow"] - 1) * 100
    g0, gp = float(gap.iloc[-1]), float(gap.iloc[-1 - PACE_CANDLES])
    pace = (g0 - gp) / PACE_CANDLES                    # %-points per candle, + = fast moving up vs slow
    closing = pace != 0 and (pace > 0) == (g0 < 0)     # moving towards zero
    eta = abs(g0) / abs(pace) if closing else None
    last = df.iloc[-1]
    close, trend = float(last["close"]), float(last["ema_trend"])
    direction = "up" if g0 < 0 else "down"             # the only cross that can come next
    if direction == "up":
        signal = "long" if close > trend else None
    else:
        signal = "short" if shorts and close < trend else None
    cp = cross_price(float(last["ema_fast"]), float(last["ema_slow"]), p)
    candle_h = (df["time"].iloc[-1] - df["time"].iloc[-2]).total_seconds() / 3600
    return {
        "gap_pct": g0,
        "pace_pct": pace,                              # per candle
        "closing": bool(closing),
        "eta_candles": eta,
        "eta_hours": eta * candle_h if eta is not None else None,
        "candle_hours": candle_h,
        # what such an estimate meant in the past (hours): half of the real waits fell in [low, high]
        "typical_hours": [q * candle_h for q in typical_wait(eta)],
        "direction": direction,
        "signal": signal,                              # what the cross would be with the filter as it is now
        "filter_ok": signal is not None,
        "trend_gap_pct": (close / trend - 1) * 100,
        "cross_price": cp,
        "cross_move_pct": (cp / close - 1) * 100 if cp else None,
        "series": [round(float(v), 3) for v in gap.tail(SERIES_CANDLES)],
    }


def signal_times(df: pd.DataFrame, shorts: bool) -> list:
    sig = df["entry_signal"] | (df["short_signal"] if shorts else False)
    return [t.timestamp() for t in df.loc[sig, "time"]]


def history_stats(df: pd.DataFrame, p: StrategyParams, shorts: bool, now: float | None = None) -> dict | None:
    """Signals in the past and the waits between them. df is raw candles (oldest first)."""
    if len(df) < p.trend + 50:
        return None
    d = add_indicators(df, p).iloc[p.trend:]           # skip the trend EMA's warm-up
    times = signal_times(d, shorts)
    now = now or time.time()
    start, end = d["time"].iloc[0].timestamp(), d["time"].iloc[-1].timestamp()
    days = (end - start) / 86400
    gaps = [round((b - a) / 86400, 2) for a, b in zip(times, times[1:])]
    return with_wait({
        "updated": now, "shorts": shorts,
        "from": start, "days": days, "signals": len(times),
        "last_signal": times[-1] if times else None,
        "avg_days": days / len(times) if times else None,   # one signal every N days on average
        "median_gap_days": sorted(gaps)[len(gaps) // 2] if gaps else None,
        "max_gap_days": max(gaps) if gaps else None,
        "gaps": gaps,
    }, now)


def with_wait(h: dict, now: float | None = None) -> dict:
    """Add how long the coin has been waiting now and how that compares with past waits."""
    now = now or time.time()
    waiting = (now - (h["last_signal"] or h["from"])) / 86400
    gaps = h.get("gaps") or []
    return h | {
        "waiting_days": waiting,
        # share of past waits that were already over after as long as the current one
        "share_shorter": sum(g <= waiting for g in gaps) / len(gaps) if gaps else None,
    }


def fetch_history(ex, symbol: str, interval: str, candles: int = HISTORY_CANDLES) -> pd.DataFrame:
    """About `candles` closed candles, paging backwards 1000 at a time."""
    frames, end, got = [], None, 0
    while got < candles:
        df = ex.klines(symbol, interval, 1000, end_time=end) if end else ex.klines(symbol, interval, 1000)
        if df.empty:
            break
        frames.insert(0, df)
        got += len(df)
        if len(df) < 1000:
            break
        end = int(df["time"].iloc[0].timestamp() * 1000) - 1
    if not frames:
        return pd.DataFrame(columns=["time", "open", "high", "low", "close", "volume"])
    out = pd.concat(frames).drop_duplicates("time").sort_values("time").reset_index(drop=True)
    return out.tail(candles).reset_index(drop=True)
