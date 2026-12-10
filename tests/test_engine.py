from bot.config import Settings
from bot.engine import Engine
from bot.store import Store
from tests.fake_exchange import FakeBinance, synthetic_candles


def make(tmp_path, n=900):
    cfg = Settings(mode="demo", api_key="x", api_secret="y", symbols=["BTCUSDT"], db_path=str(tmp_path / "t.db"))
    ex = FakeBinance(synthetic_candles(n))
    st = Store(cfg.db_path)
    return cfg, ex, st, Engine(cfg, st, ex)


def run(ex, eng, steps):
    for _ in range(steps):
        ex.advance()
        eng.step()


def test_engine_trades_and_always_has_a_stop(tmp_path):
    cfg, ex, st, eng = make(tmp_path)
    eng.step()
    for _ in range(590):
        ex.advance()
        eng.step()
        for s, p in st.positions().items():
            assert ex.orders[p["stop_order_id"]]["status"] == "NEW", "open position without live stop"
    trades = st.q("SELECT * FROM trades")
    assert any(t["side"] == "BUY" for t in trades)
    assert any(t["side"] == "SELL" for t in trades)


def test_risk_per_trade_respected(tmp_path):
    cfg, ex, st, eng = make(tmp_path)
    eng.step()
    for _ in range(590):
        eq_before = st.get("last_equity")
        ex.advance()
        eng.step()
        for p in st.positions().values():
            risk = (p["entry"] - p["stop"]) * p["qty"]
            assert risk <= eq_before * cfg.risk.risk_per_trade * 1.05 + 1


def test_disable_blocks_entries_and_kill_closes(tmp_path):
    cfg, ex, st, eng = make(tmp_path)
    st.set("enabled", False)
    run(ex, eng, 300)
    assert st.q("SELECT * FROM trades") == []
    st.set("enabled", True)
    for _ in range(590):
        ex.advance(); eng.step()
        if st.positions():
            break
    assert st.positions(), "expected a position to test the kill switch"
    st.set("kill_requested", True)
    eng.step()
    assert not st.positions()
    assert st.get("enabled") is False
    assert st.q("SELECT * FROM trades WHERE reason='kill'")


def test_daily_loss_pauses_entries(tmp_path):
    cfg, ex, st, eng = make(tmp_path)
    eng.step()
    st.set("day_start_equity", st.get("last_equity") * 1.05)   # pretend we're already down 5% today
    st.set("paused_reason", None)
    eng.risk_gate(st.get("last_equity"))
    assert st.get("paused_reason") == "daily_loss"


def test_dashboard_snapshots(tmp_path):
    cfg, ex, st, eng = make(tmp_path)
    eng.step()
    acct = st.get("account")
    assert acct["free_quote"] == 10_000 and acct["can_trade"]
    m = st.get("market")["BTCUSDT"]
    assert m["price"] > 0 and m["decision"]["text"]
    assert m["decision"]["action"] in ("wait", "buy", "skip", "hold", "sell")
    assert st.get("connection")["ok"]


def test_every_candle_gets_a_decision(tmp_path):
    cfg, ex, st, eng = make(tmp_path)
    eng.step()
    seen = set()
    for _ in range(300):
        ex.advance(); eng.step()
        d = st.get("market")["BTCUSDT"]["decision"]
        assert d["candle"] == st.get("market")["BTCUSDT"]["candle_time"]
        seen.add(d["action"])
    assert "wait" in seen
