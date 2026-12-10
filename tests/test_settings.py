import pytest
from fastapi.testclient import TestClient

from bot import settings
from bot.config import Settings
from bot.engine import Engine
from bot.store import Store
from dashboard.app import create_app
from tests.fake_exchange import FakeBinance, FakeFutures, downtrend_candles, synthetic_candles


def setup(tmp_path):
    cfg = Settings(mode="demo", api_key="x", api_secret="y", symbols=["BTCUSDT"], db_path=str(tmp_path / "s.db"),
                   dashboard_token="tok")
    st = Store(cfg.db_path)
    spot, fut = FakeBinance(synthetic_candles()), FakeFutures(downtrend_candles())
    eng = Engine(cfg, st, spot, client_factory=lambda c: fut if c.futures else spot)
    c = TestClient(create_app(cfg, st, engine=eng))
    c.headers["X-Token"] = "tok"
    return cfg, st, eng, c, spot, fut


def test_validate_bounds():
    assert settings.validate({"market": "FUTURES", "leverage": "3"}) == {"market": "futures", "leverage": 3}
    for bad in ({"leverage": 6}, {"risk_per_trade": 0.2}, {"market": "margin"}, {"api_key": "x"}, {"max_drawdown_pct": "abc"}):
        with pytest.raises(ValueError):
            settings.validate(bad)


def test_dashboard_switches_market_without_restart(tmp_path):
    cfg, st, eng, c, spot, fut = setup(tmp_path)
    eng.step()
    assert c.get("/api/status").json()["market_type"] == "spot"
    r = c.post("/api/settings", json={"market": "futures", "leverage": 3, "risk_per_trade": 0.06,
                                      "max_position_pct": 1.5, "max_open_positions": 1, "max_drawdown_pct": 0.4})
    assert r.status_code == 200
    assert cfg.market == "spot"                  # the engine applies it, not the web request
    eng.step()
    s = c.get("/api/status").json()
    assert s["market_type"] == "futures" and s["leverage"] == 3 and eng.ex is fut
    assert s["limits"]["risk_per_trade"] == 0.06 and s["limits"]["max_drawdown_pct"] == 0.4
    assert s["env_settings"]["market"] == "spot" and s["env_settings"]["risk_per_trade"] == 0.01
    assert st.q("SELECT * FROM events WHERE msg LIKE 'Markt umgestellt auf Futures 3x%'")
    # back to the .env values
    assert c.delete("/api/settings").status_code == 200
    eng.step()
    assert cfg.market == "spot" and eng.ex is spot and cfg.risk.risk_per_trade == 0.01


def test_no_market_switch_with_open_position(tmp_path):
    cfg, st, eng, c, spot, fut = setup(tmp_path)
    eng.step()
    while not st.positions():
        spot.advance(); eng.step()
    r = c.post("/api/settings", json={"market": "futures"})
    assert r.status_code == 409
    st.set("settings", {"market": "futures"})    # even if it got saved somehow, the engine holds off
    eng.step()
    assert eng.ex is spot and cfg.market == "spot"
    # risk settings may still change while a position is open
    assert c.post("/api/settings", json={"risk_per_trade": 0.02}).status_code == 200


def test_bad_values_rejected(tmp_path):
    cfg, st, eng, c, spot, fut = setup(tmp_path)
    r = c.post("/api/settings", json={"risk_per_trade": 0.5})
    assert r.status_code == 400 and "Risiko pro Trade" in r.json()["detail"]
    assert c.post("/api/settings", json={"api_secret": "x"}).status_code == 400
