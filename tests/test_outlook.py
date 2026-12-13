import pandas as pd

from bot import outlook
from bot.strategy import StrategyParams, add_indicators
from tests.fake_exchange import FakeBinance, synthetic_candles
from tests.test_engine import make


def test_cross_price_makes_the_emas_meet_on_the_next_candle():
    p = StrategyParams()
    df = add_indicators(synthetic_candles(600), p)
    last = df.iloc[-1]
    price = outlook.cross_price(last["ema_fast"], last["ema_slow"], p)
    nxt = pd.concat([df[["time", "open", "high", "low", "close", "volume"]],
                     pd.DataFrame([{"time": last["time"] + pd.Timedelta("4h"), "open": price, "high": price,
                                    "low": price, "close": price, "volume": 1.0}])], ignore_index=True)
    d = add_indicators(nxt, p).iloc[-1]
    assert abs(d["ema_fast"] / d["ema_slow"] - 1) < 1e-9


def test_outlook_direction_eta_and_filter():
    p = StrategyParams()
    df = add_indicators(synthetic_candles(600), p)
    o = outlook.outlook(df, p, shorts=False)
    assert o["direction"] == ("up" if o["gap_pct"] < 0 else "down")
    assert len(o["series"]) == outlook.SERIES_CANDLES
    if o["closing"]:
        assert o["eta_candles"] > 0 and o["eta_hours"] == o["eta_candles"] * 4
    else:
        assert o["eta_candles"] is None
    if o["direction"] == "down":
        assert o["signal"] is None                     # spot: a cross down is never a buy
    lo, mid, hi = o["typical_hours"]
    assert 0 < lo <= mid <= hi


def test_typical_wait_grows_with_the_estimate():
    assert outlook.typical_wait(0.5)[1] < outlook.typical_wait(10)[1] < outlook.typical_wait(None)[1]


def test_history_stats_and_paging():
    ex = FakeBinance(synthetic_candles(2500))
    ex.i = 2500
    df = outlook.fetch_history(ex, "BTCUSDT", "4h", candles=2400)
    assert len(df) == 2400 and df["time"].is_monotonic_increasing and df["time"].is_unique
    assert df["time"].iloc[-1] == ex.df["time"].iloc[-1]
    h = outlook.history_stats(df, StrategyParams(), shorts=True, now=df["time"].iloc[-1].timestamp())
    assert h["signals"] > 0 and len(h["gaps"]) == h["signals"] - 1
    assert h["max_gap_days"] >= h["median_gap_days"] > 0
    assert 0 <= h["share_shorter"] <= 1
    long_only = outlook.history_stats(df, StrategyParams(), shorts=False)
    assert long_only["signals"] <= h["signals"]


def test_engine_shows_outlook_and_caches_history(tmp_path):
    cfg, ex, st, eng = make(tmp_path)
    eng.step()
    m = st.get("market")["BTCUSDT"]
    assert m["outlook"]["gap_pct"] == m["fast_gap_pct"]
    assert m["history"] is not None and "waiting_days" in m["history"]
    calls = []
    orig = ex.klines
    ex.klines = lambda *a, **k: calls.append(k) or orig(*a, **k)
    ex.advance(); eng.step()
    assert len(calls) == 1                             # history comes from the cache, not refetched


def test_outlook_errors_never_stop_trading(tmp_path, monkeypatch):
    cfg, ex, st, eng = make(tmp_path)
    monkeypatch.setattr(outlook, "outlook", lambda *a: 1 / 0)
    eng.step()
    assert st.get("market")["BTCUSDT"]["outlook"] is None
    assert st.get("connection")["ok"]
