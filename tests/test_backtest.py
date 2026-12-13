from backtest.engine import Backtest, BTConfig, stats
from tests.fake_exchange import synthetic_candles


def test_backtest_runs_and_charges_fees():
    data = {"BTCUSDT": synthetic_candles(900)}
    t0, e0 = Backtest(data, BTConfig(fee=0.0, slippage=0.0)).run()
    t1, e1 = Backtest(data, BTConfig(fee=0.002, slippage=0.001)).run()
    assert len(t0) > 0
    assert e1.iloc[-1] < e0.iloc[-1]
    s = stats(t1, e1, 10_000)
    assert s["max_drawdown_pct"] <= 0


def _hourly(df4h):
    """Split each 4h candle into four 1h candles that stay inside its range."""
    import pandas as pd
    rows = []
    for _, b in df4h.iterrows():
        path = [b["open"], b["high"], b["low"], b["close"]] if b["close"] < b["open"] else [b["open"], b["low"], b["high"], b["close"]]
        for k in range(4):
            o, c = path[k], path[min(k + 1, 3)]
            rows.append({"time": b["time"] + pd.Timedelta(hours=k), "open": o, "high": max(o, c), "low": min(o, c),
                         "close": c, "volume": 1.0})
    return pd.DataFrame(rows)


def test_drawdown_stop_blocks_entries_like_live():
    from bot.risk import RiskParams
    data = {"BTCUSDT": synthetic_candles(900)}
    tight = RiskParams(risk_per_trade=0.05, max_position_pct=1.0, max_drawdown_pct=0.02)
    off = Backtest(data, BTConfig(risk=tight, drawdown_stop=False))
    never = Backtest(data, BTConfig(risk=tight, dd_resume_days=None))
    t_off, _ = off.run()
    t_never, _ = never.run()
    assert never.dd_events and never.dd_events[0][1] is None
    assert len(t_never) < len(t_off)
    first_off = never.dd_events[0][0]
    assert (t_never.entry_time <= first_off).all()     # nothing opened after the stop


def test_intrabar_stops_match_and_trailing_runs():
    data = {"BTCUSDT": synthetic_candles(900)}
    fine = {"BTCUSDT": _hourly(data["BTCUSDT"])}
    t4, e4 = Backtest(data, BTConfig()).run()
    t1, e1 = Backtest(data, BTConfig(), fine).run()
    assert len(t1) == len(t4)
    assert abs(e1.iloc[-1] - e4.iloc[-1]) / e4.iloc[-1] < 0.02
    tt, _ = Backtest(data, BTConfig(trail_intrabar=True), fine).run()
    assert len(tt) > 0


def test_research_variants_run():
    data = {"BTCUSDT": synthetic_candles(900), "ETHUSDT": synthetic_candles(900, seed=3)}
    for kw in ({"reentry": "trend"}, {"reentry": "breakout"}, {"exit_on_cross": False}, {"adx_min": 20},
               {"daily_filter": True}, {"momentum_top": 1}):
        t, e = Backtest(data, BTConfig(**kw)).run()
        assert len(e) > 0
