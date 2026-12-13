from fastapi.testclient import TestClient

from bot import settings as bot_settings
from dashboard.app import create_app
from tests.test_engine import make, run


def test_arnos_example_fixed_pot(tmp_path):
    """Pot 25, trade made +10, 60 % set aside: 6 aside, pot 29."""
    cfg, ex, st, eng = make(tmp_path)
    cfg.max_capital, cfg.profit_out_pct = 25.0, 0.6
    st.set("peak_equity", 35.0)
    assert eng.book_result(10.0) == 6.0
    assert eng.pot() == 29.0 and eng.reserved() == 6.0
    assert st.get("peak_equity") == 29.0          # setting money aside is not a drawdown
    eng.book_result(-3.0)                         # a loss comes out of the pot in full, nothing taken from the reserve
    assert eng.pot() == 26.0 and eng.reserved() == 6.0


def test_default_keeps_everything_and_new_capital_resets_pot(tmp_path):
    cfg, ex, st, eng = make(tmp_path)
    cfg.max_capital = 25.0
    assert eng.book_result(10.0) == 0.0 and eng.pot() == 35.0 and eng.reserved() == 0.0
    st.set("settings", {"max_capital": 50.0})
    eng.apply_settings()
    assert eng.pot() == 50.0


def test_reserved_money_is_not_traded(tmp_path):
    cfg, ex, st, eng = make(tmp_path)          # whole wallet (10,000 USDT)
    eq0, free0 = eng.equity()
    st.set("reserved", 4000.0)
    eq, free = eng.equity()
    assert abs(eq - (eq0 - 4000)) < 1e-6 and abs(free - (free0 - 4000)) < 1e-6
    cfg.max_capital = 100.0
    assert eng.equity()[1] == 100.0            # fixed pot is still the limit when enough is left


def test_engine_sets_profit_aside_on_real_trades(tmp_path):
    cfg, ex, st, eng = make(tmp_path)
    st.set("settings", {"profit_out_pct": 0.5})     # as saved in the dashboard
    eng.step()
    run(ex, eng, 590)
    wins = sum(t["pnl"] for t in st.q("SELECT pnl FROM trades WHERE pnl > 0"))
    assert wins > 0 and abs(eng.reserved() - wins * 0.5) < 1e-6


def test_setting_and_reset_api(tmp_path):
    cfg, ex, st, eng = make(tmp_path)
    c = TestClient(create_app(cfg, st, price_fn=ex.price, ex=ex))
    assert c.post("/api/settings", json={"profit_out_pct": 1.5}).status_code == 400
    assert c.post("/api/settings", json={"profit_out_pct": 0.6}).status_code == 200
    assert bot_settings.effective(cfg, st)["profit_out_pct"] == 0.6
    st.set("reserved", 6.0)
    a = c.get("/api/status").json()["markets"]["spot"]
    assert a["reserved"] == 6.0 and a["profit_out_pct"] == 0.6
    assert c.delete("/api/reserved?market=spot").status_code == 200 and st.get("reserved") == 0.0


def test_capital_changed_while_off_drops_old_pot(tmp_path):
    from bot.engine import Engine
    cfg, ex, st, eng = make(tmp_path)
    st.set("settings", {"max_capital": 1000.0})
    eng.apply_settings()
    eng.book_result(500.0)
    assert eng.pot() == 1500.0
    st.set("settings", {"max_capital": 100.0})        # changed in the dashboard-only process
    eng2 = Engine(cfg, st, ex)                         # restart
    assert eng2.pot() == 100.0
    eng2.apply_settings()
    assert st.get("pot_extra") == 0.0 and st.get("peak_equity") is None


def test_release_reserve_blocks_entries_and_is_no_loss(tmp_path):
    import time
    cfg, ex, st, eng = make(tmp_path)
    st.set("reserved", 3000.0)
    st.set("enabled", True)
    c = TestClient(create_app(cfg, st, price_fn=ex.price, ex=ex, engines={"spot": eng}))
    r = c.delete("/api/reserved?market=spot").json()
    assert st.get("reserved") == 0.0 and r["withdraw_until"] > time.time()
    eng.step()
    ex.bal["USDT"] -= 3000.0                           # Arno moves the money out
    eng.step()
    assert st.get("enabled") and st.get("paused_reason") is None
    assert st.get("peak_equity") == st.get("last_equity")
    st.set("withdraw_until", time.time() - 1)          # window over: trading as usual
    eng.step()
    assert st.get("enabled")
