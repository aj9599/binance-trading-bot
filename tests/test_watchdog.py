from bot import watchdog
from bot.store import Store


class E:
    def __init__(self, alive): self.alive = alive


def test_hung_loop_restarts_and_ping_only_when_binance_ok(tmp_path, monkeypatch):
    st = Store(str(tmp_path / "w.db"))
    st.set("heartbeat", 1000.0)
    exits, pings = [], []
    monkeypatch.setattr(watchdog.requests, "get", lambda url, timeout: pings.append(url))
    w = watchdog.Watchdog({"spot": E(1000.0)}, {"spot": st}, url="https://hc.example/abc", exit_fn=lambda: exits.append(1))
    w.check(now=1100.0)
    assert not exits and pings == ["https://hc.example/abc"]
    w.check(now=1200.0)                       # too soon for the next ping
    assert len(pings) == 1
    st.set("heartbeat", 0.0)                  # Binance unreachable for long: no ping, so the phone gets an alarm
    w.engines["spot"].alive = 1500.0
    w.check(now=1500.0 + watchdog.PING_EVERY)
    assert len(pings) == 1 and not exits
    w.check(now=1500.0 + watchdog.STALE + 1)  # trading loop hung
    assert exits


def test_healthz(tmp_path):
    from tests.test_dashboard import client
    c, *_ = client(tmp_path)
    r = c.get("/healthz")
    assert r.status_code == 200 and r.json()["ok"]


def test_slow_loop_setting_is_not_called_hung():
    class C: loop_seconds = 900
    e = E(0.0); e.cfg = C()
    assert watchdog.stale_after({"spot": e}) >= 3 * 900
