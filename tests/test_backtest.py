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
