import time

import pytest
from fastapi.testclient import TestClient

from bot import areas, settings
from bot.config import Settings
from bot.engine import Engine
from bot.store import Store
from dashboard.app import create_app
from tests.fake_exchange import FakeBinance, FakeFutures, downtrend_candles, synthetic_candles


def setup(tmp_path, market="spot", symbols=("BTCUSDT",)):
    cfg = Settings(mode="demo", api_key="x", api_secret="y", symbols=list(symbols), db_path=str(tmp_path / "s.db"),
                   dashboard_token="tok", market=market)
    stores = areas.open_stores(cfg)
    exs = {"spot": FakeBinance(synthetic_candles()), "futures": FakeFutures(downtrend_candles())}
    engines = {m: Engine(areas.area_cfg(cfg, m), stores[m], exs[m]) for m in areas.MARKETS}
    c = TestClient(create_app(cfg, stores, engines=engines))
    c.headers["X-Token"] = "tok"
    return cfg, stores, engines, c, exs


def test_validate_bounds():
    assert settings.validate({"leverage": "3", "max_capital": "50"}) == {"leverage": 3, "max_capital": 50.0}
    for bad in ({"leverage": 6}, {"risk_per_trade": 0.2}, {"market": "futures"}, {"api_key": "x"},
                {"max_drawdown_pct": "abc"}, {"max_capital": -1}):
        with pytest.raises(ValueError):
            settings.validate(bad)


def test_two_areas_with_own_settings_and_coins(tmp_path):
    cfg, stores, engines, c, exs = setup(tmp_path)
    assert stores["futures"].get("active") is False and stores["futures"].get("symbols") == []
    for e in engines.values():
        e.step()
    assert stores["futures"].get("account") is None      # area off: no Binance calls at all
    s = c.get("/api/status").json()
    assert s["markets"]["spot"]["active"] and not s["markets"]["futures"]["active"]
    # a coin can only be in one area
    r = c.post("/api/symbols", json={"market": "futures", "symbols": ["BTCUSDT"]})
    assert r.status_code == 400 and "Spot" in r.json()["detail"]
    assert c.post("/api/markets", json={"market": "futures", "active": True}).status_code == 400   # no coins yet
    assert c.post("/api/symbols", json={"market": "futures", "symbols": ["ETHUSDT"]}).status_code == 200
    r = c.post("/api/settings?market=futures", json={"leverage": 3, "max_capital": 50, "risk_per_trade": 0.02})
    assert r.status_code == 200
    assert c.post("/api/markets", json={"market": "futures", "active": True}).status_code == 200
    for e in engines.values():
        e.step()
    s = c.get("/api/status").json()
    f, sp = s["markets"]["futures"], s["markets"]["spot"]
    assert f["active"] and f["leverage"] == 3 and f["max_capital"] == 50 and f["limits"]["risk_per_trade"] == 0.02
    assert f["equity"] <= 50 and f["symbols"] == ["ETHUSDT"]
    assert sp["leverage"] == 1 and sp["limits"]["risk_per_trade"] == 0.01 and sp["max_capital"] == 0
    assert s["equity"] == pytest.approx(f["equity"] + sp["equity"])
    # spot cannot take ETH now
    assert c.post("/api/symbols", json={"market": "spot", "symbols": ["ETHUSDT"]}).status_code == 400
    # back to the .env values for futures only
    assert c.delete("/api/settings?market=futures").status_code == 200
    engines["futures"].step()
    assert engines["futures"].cfg.leverage == 1 and engines["futures"].cfg.max_capital == 0


def test_area_off_manages_open_position_only(tmp_path):
    cfg, stores, engines, c, exs = setup(tmp_path)
    spot, ex, st = engines["spot"], exs["spot"], stores["spot"]
    spot.step()
    while not st.positions():
        ex.advance(); spot.step()
    assert c.post("/api/markets", json={"market": "spot", "active": False}).status_code == 200
    n_trades = len(st.q("SELECT * FROM trades"))
    while st.positions() and ex.i < len(ex.df):
        ex.advance(); spot.step()
    assert not st.positions(), "the open position is still closed by stop or signal"
    while ex.i < len(ex.df):
        ex.advance(); spot.step()
    buys = st.q("SELECT * FROM trades WHERE side='BUY'")
    assert len(st.q("SELECT * FROM trades")) == n_trades + 1 and len(buys) == 1   # only the exit, no new entry


def test_bad_values_rejected(tmp_path):
    cfg, stores, engines, c, exs = setup(tmp_path)
    r = c.post("/api/settings?market=spot", json={"risk_per_trade": 0.5})
    assert r.status_code == 400 and "Risiko pro Trade" in r.json()["detail"]
    assert c.post("/api/settings", json={"api_secret": "x"}).status_code == 400
    assert c.post("/api/settings?market=margin", json={"leverage": 2}).status_code == 400


def test_kill_and_pause_reach_both_areas(tmp_path):
    cfg, stores, engines, c, exs = setup(tmp_path)
    c.post("/api/symbols", json={"market": "futures", "symbols": ["ETHUSDT"]})
    c.post("/api/markets", json={"market": "futures", "active": True})
    assert c.post("/api/bot", json={"enabled": False}).status_code == 200
    assert not stores["spot"].get("enabled") and not stores["futures"].get("enabled")
    c.post("/api/kill")
    assert stores["spot"].get("kill_requested") and stores["futures"].get("kill_requested")


def test_migrates_pre_2_0_futures_database(tmp_path):
    """Before 2.0 one database held whatever market was switched on. Arno switched to futures in
    the dashboard and has an open ETH short: after the update it must be in the futures area."""
    cfg = Settings(mode="demo", api_key="x", api_secret="y", symbols=["BTCUSDT", "ETHUSDT"],
                   db_path=str(tmp_path / "bot.db"), market="spot")
    old = Store(cfg.db_path)
    old.add_trade(symbol="BTCUSDT", side="BUY", qty=1, price=10, quote=10, reason="entry", ts=time.time() - 1000)
    old.log("Bot 1.5.1 gestartet im Modus LIVE (Spot, nur Long) mit BTCUSDT auf 4h-Kerzen.")
    time.sleep(0.01)
    old.log("Markt umgestellt auf Futures 3x (Long+Short). Ab jetzt zählt das Futures-Wallet.")
    old.set("settings", {"market": "futures", "leverage": 3, "risk_per_trade": 0.06})
    old.set("symbols", ["ETHUSDT"])
    old.set("peak_equity", 17.0)
    old.save_position(dict(symbol="ETHUSDT", side="short", qty=0.01, entry=3000, stop=3100, high=3000,
                           cost=30.0, opened_at=time.time(), stop_order_id=7))
    old.add_trade(symbol="ETHUSDT", side="SELL", qty=0.01, price=3000, quote=30, reason="short")
    old.db.close()

    stores = areas.open_stores(cfg)
    sp, fu = stores["spot"], stores["futures"]
    assert not sp.positions() and fu.positions()["ETHUSDT"]["side"] == "short"
    assert fu.get("settings") == {"leverage": 3, "risk_per_trade": 0.06}
    assert fu.get("symbols") == ["ETHUSDT"] and fu.get("peak_equity") == 17.0 and fu.get("active")
    assert not sp.get("active") and sp.get("symbols") == [] and "market" not in (sp.get("settings") or {})
    assert [t["symbol"] for t in sp.q("SELECT * FROM trades")] == ["BTCUSDT"]      # spot history stays
    assert [t["symbol"] for t in fu.q("SELECT * FROM trades")] == ["ETHUSDT"]
    eng = Engine(areas.area_cfg(cfg, "futures"), fu, FakeFutures(downtrend_candles()))
    assert eng.cfg.futures and eng.cfg.leverage == 3 and eng.cfg.risk.risk_per_trade == 0.06
    # runs once only
    fu.drop_position("ETHUSDT")
    areas.open_stores(cfg)
    assert not Store(areas.db_path(cfg, "futures")).positions()


def test_fresh_install_env_futures(tmp_path):
    cfg = Settings(mode="demo", api_key="x", api_secret="y", symbols=["ETHUSDT"],
                   db_path=str(tmp_path / "bot.db"), market="futures")
    stores = areas.open_stores(cfg)
    assert stores["futures"].get("active") and stores["futures"].get("symbols") is None
    assert not stores["spot"].get("active") and stores["spot"].get("symbols") == []


def test_env_futures_but_dashboard_spot_keeps_futures_off(tmp_path):
    """.env says futures, but the dashboard (before 2.0) had switched back to spot: futures must stay off."""
    cfg = Settings(mode="demo", api_key="x", api_secret="y", symbols=["ETHUSDT"],
                   db_path=str(tmp_path / "bot.db"), market="futures")
    old = Store(cfg.db_path)
    old.set("settings", {"market": "spot"})
    old.db.close()
    stores = areas.open_stores(cfg)
    assert stores["spot"].get("active") and not stores["futures"].get("active")
    assert stores["futures"].get("symbols") == []
