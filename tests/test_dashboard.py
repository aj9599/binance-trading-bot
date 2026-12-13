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


def test_equity_ranges_cover_full_history(tmp_path):
    """Every 30 s for 3 days is ~8600 rows: each range must reach back as far as it asks (it was capped at ~1 day)."""
    import time
    c, st, *_ = client(tmp_path)
    h = {"X-Token": "tok"}
    now = time.time()
    for i in range(3 * 2880):
        st._x("INSERT INTO equity VALUES (?,?)", (now - 3 * 86400 + i * 30, 100 + i * 0.001))
    first = now - 3 * 86400
    for hours in (4, 8, 12, 24, 168):
        d = c.get(f"/api/equity?hours={hours}", headers=h).json()
        rows = d["rows"]
        assert abs(d["first_ts"] - first) < 1
        assert 50 < len(rows) <= 700
        oldest = max(now - hours * 3600, first)
        assert rows[0]["ts"] - oldest < hours * 3600 / 50 + 60     # starts at the range start (or the first value)
        assert now - rows[-1]["ts"] < 120                           # and ends now, with the latest value
    alles = c.get("/api/equity", headers=h).json()["rows"]
    assert alles[0]["ts"] - first < 3 * 86400 / 400
    assert alles[-1]["equity"] == max(r["equity"] for r in alles)


def test_cookie_holds_session_not_token(tmp_path):
    c, st, *_ = client(tmp_path)
    r = c.post("/api/login", json={"token": "tok"})
    sid = r.cookies.get("bot_session")
    assert sid and sid != "tok" and "tok" not in str(st.get("sessions"))
    assert c.get("/api/status").status_code == 200
    c.post("/api/logout")
    c.cookies.set("bot_session", sid)
    assert c.get("/api/status").status_code == 401      # logged out sessions stop working


def test_old_token_cookie_is_swapped_for_a_session(tmp_path):
    c, *_ = client(tmp_path)
    c.cookies.set("bot_session", "tok")                  # cookie from before 2.6.0
    r = c.get("/api/status")
    assert r.status_code == 200 and r.cookies.get("bot_session") not in (None, "tok")


def test_login_attempts_are_limited_per_ip(tmp_path, monkeypatch):
    import dashboard.app as da
    monkeypatch.setattr(da.time, "sleep", lambda s: None)
    c, *_ = client(tmp_path)
    for _ in range(da.LOGIN_TRIES):
        assert c.post("/api/login", json={"token": "nope"}).status_code == 401
    assert c.post("/api/login", json={"token": "tok"}).status_code == 429   # even the right one, for now


def test_sessions_end_when_the_token_changes(tmp_path):
    c, st, cfg, ex = client(tmp_path)
    c.post("/api/login", json={"token": "tok"})
    cfg.dashboard_token = "new"
    c2 = TestClient(create_app(cfg, st, price_fn=ex.price, ex=ex))
    c2.cookies = c.cookies
    assert c2.get("/api/status").status_code == 401


def test_status_has_change_markers(tmp_path):
    c, st, *_ = client(tmp_path)
    h = {"X-Token": "tok"}
    a = c.get("/api/status", headers=h).json()["latest"]
    st.log("neu")
    b = c.get("/api/status", headers=h).json()["latest"]
    assert a["events"] != b["events"] and a["trades"] == b["trades"]


def test_pwa_files(tmp_path):
    import json
    c, *_ = client(tmp_path)
    m = json.loads(c.get("/manifest.webmanifest").content)
    assert m["id"] and m["scope"] == "/" and m["lang"].startswith("de")
    assert any(i.get("purpose") == "maskable" for i in m["icons"])
    assert c.get("/icon-maskable-512.png").status_code == 200
    r = c.get("/sw.js")
    assert r.status_code == 200 and "no-cache" in r.headers["cache-control"]


def test_header_guessing_is_locked_too(tmp_path, monkeypatch):
    import dashboard.app as da
    c, *_ = client(tmp_path)
    for _ in range(da.LOGIN_TRIES):
        assert c.get("/api/status", headers={"X-Token": "nope"}).status_code == 401
    assert c.get("/api/status", headers={"X-Token": "tok"}).status_code == 429
