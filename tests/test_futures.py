import pytest

from bot.config import Settings
from bot.engine import Engine
from bot.risk import RiskParams, position_size
from bot.store import Store
from bot.strategy import StrategyParams, initial_stop, trailed_stop
from tests.fake_exchange import FakeBinance, FakeFutures, downtrend_candles, synthetic_candles


def make(tmp_path, candles=None, **kw):
    cfg = Settings(mode="demo", api_key="x", api_secret="y", symbols=["BTCUSDT"], db_path=str(tmp_path / "f.db"),
                   market="futures", leverage=kw.pop("leverage", 2), allow_short=kw.pop("allow_short", True), **kw)
    ex = FakeFutures(candles if candles is not None else downtrend_candles())
    st = Store(cfg.db_path)
    return cfg, ex, st, Engine(cfg, st, ex)


def run_all(ex, eng, st, check=None):
    eng.step()
    while ex.i < len(ex.df):
        ex.advance()
        eng.step()
        if check:
            check()


def test_short_stop_and_trail_mirror():
    p = StrategyParams()
    assert initial_stop(100, 2, p, "short") == 100 + p.stop_atr * 2
    assert trailed_stop(110, 95, 2, p, "short") == 95 + p.trail_atr * 2      # moves down
    assert trailed_stop(100, 99, 2, p, "short") == 100                       # never up


def test_position_size_short_and_leverage():
    r = RiskParams(risk_per_trade=0.01, max_position_pct=0.5)
    assert position_size(1000, 100, 105, 1000, r, "short") == position_size(1000, 100, 95, 1000, r, "long")
    assert position_size(1000, 100, 95, 1000, r, "short") == 0          # stop on the wrong side
    # leverage only frees margin, it never raises the risk-based size
    assert position_size(1000, 100, 95, 10, r, "long", 5) == pytest.approx(5 * position_size(1000, 100, 95, 10, r, "long", 1))
    assert position_size(1000, 100, 95, 1000, r, "long", 5) == position_size(1000, 100, 95, 1000, r, "long", 1)


def test_futures_trades_long_and_short_always_with_stop(tmp_path):
    cfg, ex, st, eng = make(tmp_path)

    def check():
        for s, p in st.positions().items():
            assert ex.algos[p["stop_order_id"]]["status"] == "NEW", "open position without live stop"
            amt = ex.position_amt(s)
            assert (amt > 0) == (p["side"] == "long") and amt != 0
            # risk if the stop is hit stays within the per-trade budget
            risk = (p["entry"] - p["stop"]) if p["side"] == "long" else (p["stop"] - p["entry"])
            assert risk * p["qty"] <= st.get("peak_equity") * cfg.risk.risk_per_trade * 1.1 + 1

    run_all(ex, eng, st, check)
    trades = st.q("SELECT * FROM trades")
    assert any(t["reason"] == "short" for t in trades), "expected at least one short"
    assert any(t["reason"] == "entry" for t in trades), "expected at least one long"
    closed = [t for t in trades if t["pnl"] is not None]
    assert closed
    # the bot's books match the exchange wallet: every fee and every exit was recorded
    assert not st.positions()
    assert abs(10_000 + sum(t["pnl"] for t in closed) - ex.wallet_bal) < 0.01
    assert ex.prepared["BTCUSDT"] == 2


def test_no_shorts_when_disabled(tmp_path):
    cfg, ex, st, eng = make(tmp_path, allow_short=False)
    run_all(ex, eng, st)
    assert not st.q("SELECT * FROM trades WHERE reason='short'")


def test_kill_closes_short(tmp_path):
    cfg, ex, st, eng = make(tmp_path)
    eng.step()
    while ex.i < len(ex.df):
        ex.advance(); eng.step()
        if any(p["side"] == "short" for p in st.positions().values()):
            break
    assert st.positions(), "expected a short to test the kill switch"
    st.set("kill_requested", True)
    eng.step()
    assert not st.positions() and ex.position_amt("BTCUSDT") == 0
    assert st.q("SELECT * FROM trades WHERE reason='kill'")


def test_futures_min_notional_is_respected(tmp_path):
    cfg, ex, st, eng = make(tmp_path)
    ex.wallet_bal = 17.0
    run_all(ex, eng, st)
    assert not st.q("SELECT * FROM trades")
    assert st.q("SELECT * FROM events WHERE msg LIKE '%zu wenig Geld%'")


def test_spot_crash_fallback_sells_when_stop_limit_is_skipped(tmp_path):
    cfg = Settings(mode="demo", api_key="x", api_secret="y", symbols=["BTCUSDT"], db_path=str(tmp_path / "s.db"))
    ex = FakeBinance(synthetic_candles())
    st = Store(cfg.db_path)
    eng = Engine(cfg, st, ex)
    eng.step()
    while not st.positions():
        ex.advance(); eng.step()
    p = st.positions()["BTCUSDT"]
    p["stop"] = ex.price("BTCUSDT") * 1.05          # pretend price gapped 5% below an unfilled stop
    st.save_position(p)
    eng.step()
    assert not st.positions()
    assert st.q("SELECT * FROM trades WHERE reason='stop'")


def _until_position(ex, eng, st):
    eng.step()
    while not st.positions() and ex.i < len(ex.df):
        ex.advance(); eng.step()
    assert st.positions()


def test_rejected_stop_after_entry_closes_position(tmp_path):
    cfg, ex, st, eng = make(tmp_path)
    ex.fail.add("stop_market")
    eng.step()
    while ex.i < len(ex.df) and not st.q("SELECT * FROM trades WHERE reason='no_stop'"):
        ex.advance(); eng.step()
    assert st.q("SELECT * FROM trades WHERE reason='no_stop'")
    assert ex.position_amt("BTCUSDT") == 0 or st.positions()


def test_stop_that_cannot_be_replaced_closes_position(tmp_path):
    cfg, ex, st, eng = make(tmp_path)
    _until_position(ex, eng, st)
    p = st.positions()["BTCUSDT"]
    ex.algos[p["stop_order_id"]]["status"] = "FINISHED"     # triggered but position still open
    ex.fail.add("stop_market")                               # and the new stop is refused
    eng.step()
    assert not st.positions() and ex.position_amt("BTCUSDT") == 0
    assert st.q("SELECT * FROM trades WHERE reason='no_stop'")


def test_triggered_stop_with_open_position_is_replaced(tmp_path):
    cfg, ex, st, eng = make(tmp_path)
    _until_position(ex, eng, st)
    p = st.positions()["BTCUSDT"]
    ex.algos[p["stop_order_id"]]["status"] = "FINISHED"
    eng.step()
    p2 = st.positions()["BTCUSDT"]
    assert p2["stop_order_id"] != p["stop_order_id"] and ex.algos[p2["stop_order_id"]]["status"] == "NEW"


def test_lost_order_answer_position_is_adopted_with_stop(tmp_path):
    cfg, ex, st, eng = make(tmp_path)
    ex.fail.add("market_after_fill")
    _until_position(ex, eng, st)
    p = st.positions()["BTCUSDT"]
    assert ex.algos[p["stop_order_id"]]["status"] == "NEW"
    assert abs(abs(ex.position_amt("BTCUSDT")) - p["qty"]) < 1e-9


def test_unknown_position_is_adopted(tmp_path):
    cfg, ex, st, eng = make(tmp_path)
    eng.step()
    ex._trade("BTCUSDT", "SELL", 0.01, ex.price("BTCUSDT"))   # e.g. opened while the bot's DB was lost
    eng.step()
    p = st.positions()["BTCUSDT"]
    assert p["side"] == "short" and ex.algos[p["stop_order_id"]]["status"] == "NEW"
