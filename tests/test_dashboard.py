from fastapi.testclient import TestClient

from bot.config import Settings
from bot.engine import Engine
from bot.store import Store
from dashboard.app import create_app
from tests.fake_exchange import FakeBinance, synthetic_candles


def client(tmp_path, token="tok"):
    cfg = Settings(mode="demo", api_key="x", api_secret="y", symbols=["BTCUSDT"],
                   db_path=str(tmp_path / "d.db"), dashboard_token=token)
    st = Store(cfg.db_path)
    ex = FakeBinance(synthetic_candles(900))
    return TestClient(create_app(cfg, st, price_fn=ex.price, ex=ex)), st, cfg, ex


def test_auth_and_cookie_login(tmp_path):
    c, *_ = client(tmp_path)
    assert c.get("/api/status").status_code == 401
    assert c.post("/api/login", json={"token": "nope"}).status_code == 401
    assert c.post("/api/login", json={"token": "tok"}).status_code == 200
    assert c.get("/api/status").status_code == 200      # cookie remembered


def test_icons_served(tmp_path):
    c, *_ = client(tmp_path)
    for path in ("/favicon.svg", "/apple-touch-icon.png", "/manifest.webmanifest"):
        assert c.get(path).status_code == 200


def test_coin_selection(tmp_path):
    c, st, cfg, ex = client(tmp_path)
    h = {"X-Token": "tok"}
    assert c.post("/api/symbols", json={"symbols": ["DOGEUSDT"]}, headers=h).status_code == 400
    assert c.post("/api/symbols", json={"symbols": []}, headers=h).status_code == 400
    r = c.post("/api/symbols", json={"symbols": ["btcusdt", "SHIBUSDT"]}, headers=h)
    assert r.status_code == 200 and st.get("symbols") == ["BTCUSDT", "SHIBUSDT"]
    assert c.get("/api/status", headers=h).json()["markets"]["spot"]["symbols"] == ["BTCUSDT", "SHIBUSDT"]


def test_removed_coin_position_still_managed(tmp_path):
    c, st, cfg, ex = client(tmp_path)
    eng = Engine(cfg, st, ex)
    eng.step()
    for _ in range(590):
        ex.advance(); eng.step()
        if st.positions():
            break
    assert st.positions()
    st.set("symbols", ["ETHUSDT"])       # user removes BTC while a BTC position is open
    for _ in range(200):
        ex.advance(); eng.step()
        if not st.positions():
            break
    assert not st.positions(), "BTC position should still be closed by stop or signal"


def test_candles_with_lines_and_trades(tmp_path):
    c, st, cfg, ex = client(tmp_path)
    eng = Engine(cfg, st, ex)
    eng.step()
    while not st.positions():
        ex.advance(); eng.step()
    r = c.get("/api/candles?symbol=btcusdt&limit=100", headers={"X-Token": "tok"}).json()
    assert len(r["candles"]) == 100 and {"o", "h", "l", "c", "f", "s", "tr", "sig"} <= set(r["candles"][-1])
    assert r["position"]["stop"] > 0 and r["trades"] and r["labels"]["trend"] == "EMA200"
