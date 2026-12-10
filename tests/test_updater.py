from bot.version import __version__
import base64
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


VERSION_SRC = '__version__ = "9.0.0"\n'
CHANGELOG = "# Änderungen\n\n## 9.0.0 – 11.12.2026\n- Neue Sache\n- Noch eine\n\n## 1.3.0 – 10.12.2026\n- Alt\n"


def make_tarball(root: Path, marker: str) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name in ("bot", "dashboard", "run.py", "requirements.txt", "start.sh"):
            tar.add(root / name, arcname=f"aj9599-binance-trading-bot-abc1234/{name}",
                    filter=lambda t: None if t.name.endswith("version.py") else t)
        for path, text in (("bot/MARKER", marker), ("bot/version.py", VERSION_SRC), ("CHANGELOG.md", CHANGELOG)):
            data = text.encode()
            info = tarfile.TarInfo(f"aj9599-binance-trading-bot-abc1234/{path}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def fake_get(tarball):
    def _get(self, path, **kw):
        if "/commits/" in path:
            return Resp({"sha": "abc1234" + "0" * 33, "commit": {"message": "New feature\n\nbody",
                                                                 "committer": {"date": "2026-12-10T09:00:00Z"}}})
        if "/contents/bot/version.py" in path:
            return Resp({"content": base64.b64encode(VERSION_SRC.encode()).decode()})
        if "/contents/CHANGELOG.md" in path:
            return Resp({"content": base64.b64encode(CHANGELOG.encode()).decode()})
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
    assert info["update_available"] and info["installed"]["version"] == __version__
    assert info["latest"]["version"] == "9.0.0" and [c["version"] for c in info["changes"]] == ["9.0.0"]
    assert info["changes"][0]["items"] == ["Neue Sache", "Noch eine"]
    up.install()
    assert (app / "bot" / "MARKER").read_text() == "v2"
    assert up.installed()["version"] == "9.0.0"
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


def test_version_parsing():
    from bot.updater import changelog_entries, parse_version
    assert parse_version("1.10.0") > parse_version("1.9.3") > parse_version(None)
    assert changelog_entries(CHANGELOG)[1] == {"version": "1.3.0", "date": "10.12.2026", "items": ["Alt"]}


def test_not_configured(tmp_path):
    up = Updater(Store(str(tmp_path / "s.db")), "r/r", "")
    assert up.check() == {"configured": False, "installed": {"sha": None}} or up.check()["configured"] is False


def test_install_when_folders_cannot_be_deleted(tmp_path, monkeypatch):
    """Synology: removing /app/dashboard failed and copytree then hit 'File exists'."""
    app = app_copy(tmp_path)
    (app / "dashboard" / "old_file.txt").write_text("stale")
    monkeypatch.setattr(Updater, "_get", fake_get(make_tarball(REPO, "v3")))
    real_rmtree = shutil.rmtree

    def stubborn_rmtree(path, ignore_errors=False, **kw):   # deletes nothing inside the app's code folders
        if Path(path).name in ("bot", "dashboard") and ".previous" not in str(path):
            if ignore_errors:
                return
            raise OSError(16, "Device or resource busy")
        return real_rmtree(path, ignore_errors=ignore_errors, **kw)

    monkeypatch.setattr(shutil, "rmtree", stubborn_rmtree)
    st = Store(str(tmp_path / "s.db"))
    exited = []
    up = Updater(st, "r/r", "tok", app_dir=app, exit_fn=lambda: exited.append(1))
    up.install()
    assert (app / "bot" / "MARKER").read_text() == "v3" and exited == [1]
    assert not (app / "dashboard" / "old_file.txt").exists()
    assert (app / ".previous" / "dashboard" / "old_file.txt").exists()
