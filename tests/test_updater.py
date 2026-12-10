import io
import json
import shutil
import tarfile
from pathlib import Path

from bot.store import Store
from bot.updater import Updater

REPO = Path(__file__).resolve().parent.parent


class Resp:
    def __init__(self, data=None, content=b""):
        self._d, self.content = data, content

    def json(self):
        return self._d


def make_tarball(root: Path, marker: str) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name in ("bot", "dashboard", "run.py", "requirements.txt", "start.sh"):
            tar.add(root / name, arcname=f"aj9599-binance-trading-bot-abc1234/{name}")
        data = marker.encode()
        info = tarfile.TarInfo("aj9599-binance-trading-bot-abc1234/bot/MARKER")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def fake_get(tarball):
    def _get(self, path, **kw):
        if "/commits/" in path:
            return Resp({"sha": "abc1234" + "0" * 33, "commit": {"message": "New feature\n\nbody",
                                                                 "committer": {"date": "2026-12-10T09:00:00Z"}}})
        if "/compare/" in path:
            return Resp({"commits": []})
        if "/tarball/" in path:
            return Resp(content=tarball)
        raise AssertionError(path)
    return _get


def app_copy(tmp_path):
    app = tmp_path / "app"
    app.mkdir()
    for name in ("bot", "dashboard"):
        shutil.copytree(REPO / name, app / name, ignore=shutil.ignore_patterns("__pycache__"))
    for name in ("run.py", "requirements.txt", "start.sh"):
        shutil.copy2(REPO / name, app / name)
    return app


def test_check_and_install(tmp_path, monkeypatch):
    app = app_copy(tmp_path)
    monkeypatch.setattr(Updater, "_get", fake_get(make_tarball(REPO, "v2")))
    exited = []
    st = Store(str(tmp_path / "s.db"))
    up = Updater(st, "aj9599/binance-trading-bot", "tok", app_dir=app, exit_fn=lambda: exited.append(1))
    info = up.check()
    assert info["update_available"] and info["installed"]["sha"] is None
    up.install()
    assert (app / "bot" / "MARKER").read_text() == "v2"
    assert json.loads((app / "VERSION").read_text())["sha"].startswith("abc1234")
    assert (app / ".previous" / "bot" / "engine.py").exists()
    assert (app / ".just_updated").exists() and exited == [1]
    assert up.check(force=True)["update_available"] is False


def test_broken_download_keeps_old_version(tmp_path, monkeypatch):
    app = app_copy(tmp_path)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        data = b"x"
        info = tarfile.TarInfo("wrap/README.md"); info.size = 1
        tar.addfile(info, io.BytesIO(data))
    monkeypatch.setattr(Updater, "_get", fake_get(buf.getvalue()))
    st = Store(str(tmp_path / "s.db"))
    up = Updater(st, "r/r", "tok", app_dir=app, exit_fn=lambda: None)
    up._lock.acquire()
    up._install_guarded()
    assert st.get("update_status")["state"] == "error"
    assert (app / "bot" / "engine.py").exists() and not (app / "VERSION").exists()


def test_not_configured(tmp_path):
    up = Updater(Store(str(tmp_path / "s.db")), "r/r", "")
    assert up.check() == {"configured": False, "installed": {"sha": None}} or up.check()["configured"] is False
