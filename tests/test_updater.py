from bot.version import __version__
import base64
import io
import json
import os
import shutil
import subprocess
import sys

import pytest
import tarfile
from pathlib import Path

from bot.store import Store
from bot.releases import pick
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
        for name in ("bot", "dashboard", "run.py", "launch.py", "requirements.txt", "start.sh"):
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
    """The image's code, made read-only like on the Synology (Permission denied on every file)."""
    app = tmp_path / "app"
    app.mkdir()
    for name in ("bot", "dashboard"):
        shutil.copytree(REPO / name, app / name, ignore=shutil.ignore_patterns("__pycache__"))
    for name in ("run.py", "launch.py", "requirements.txt", "start.sh"):
        shutil.copy2(REPO / name, app / name)
    lock(app)
    return app


def lock(path: Path, writable=False):
    for p in [path, *path.rglob("*")]:
        mode = p.stat().st_mode
        p.chmod(mode | 0o200 if writable else mode & ~0o222)


def updater(tmp_path, app, **kw):
    st = Store(str(tmp_path / "state" / "s.db"))
    return st, Updater(st, "aj9599/binance-trading-bot", "tok", app_dir=app, rel_dir=tmp_path / "state" / "releases",
                       launcher=True, **kw)


def test_check_and_install(tmp_path, monkeypatch):
    app = app_copy(tmp_path)
    monkeypatch.setattr(Updater, "_get", fake_get(make_tarball(REPO, "v2")))
    exited = []
    st, up = updater(tmp_path, app, exit_fn=lambda: exited.append(1))
    info = up.check()
    assert info["update_available"] and info["installed"]["version"] == __version__
    assert info["latest"]["version"] == "9.0.0" and [c["version"] for c in info["changes"]] == ["9.0.0"]
    assert info["changes"][0]["items"] == ["Neue Sache", "Noch eine"]
    up.install()
    rel = tmp_path / "state" / "releases"
    cur = rel / (rel / "current").read_text()
    assert cur.name == "9.0.0-abc1234" and (cur / "bot" / "MARKER").read_text() == "v2"
    assert not (app / "bot" / "MARKER").exists()                  # the image's files are never touched
    assert (rel / "previous").read_text() == "" and (rel / "just_updated").exists() and exited == [1]
    assert up.installed()["version"] == "9.0.0" and up.installed()["sha"].startswith("abc1234")
    assert up.check(force=True)["update_available"] is False
    lock(app, writable=True)


def test_broken_download_keeps_old_version(tmp_path, monkeypatch):
    app = app_copy(tmp_path)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        data = b"x"
        info = tarfile.TarInfo("wrap/README.md"); info.size = 1
        tar.addfile(info, io.BytesIO(data))
    monkeypatch.setattr(Updater, "_get", fake_get(buf.getvalue()))
    st, up = updater(tmp_path, app, exit_fn=lambda: None)
    up._lock.acquire()
    up._install_guarded()
    assert st.get("update_status")["state"] == "error"
    assert not (tmp_path / "state" / "releases" / "current").exists()
    assert up.installed()["version"] == __version__
    lock(app, writable=True)


def test_version_parsing():
    from bot.updater import changelog_entries, parse_version
    assert parse_version("1.10.0") > parse_version("1.9.3") > parse_version(None)
    assert changelog_entries(CHANGELOG)[1] == {"version": "1.3.0", "date": "10.12.2026", "items": ["Alt"]}


def test_not_configured(tmp_path):
    up = Updater(Store(str(tmp_path / "s.db")), "r/r", "")
    assert up.check()["configured"] is False


def test_refuses_without_launcher(tmp_path, monkeypatch):
    monkeypatch.setattr(Updater, "_get", fake_get(make_tarball(REPO, "v2")))
    st = Store(str(tmp_path / "s.db"))
    up = Updater(st, "r/r", "tok", rel_dir=tmp_path / "rel", launcher=False, exit_fn=lambda: None)
    with pytest.raises(RuntimeError, match="launch.py"):
        up.install()


def release(rel: Path, name: str, version: str, run_py: str):
    d = rel / name
    (d / "bot").mkdir(parents=True)
    (d / "bot" / "version.py").write_text(f'__version__ = "{version}"\n')
    (d / "run.py").write_text(run_py)
    return d


def test_pick_newest_code(tmp_path):
    rel = tmp_path / "releases"
    assert pick(rel, REPO) == REPO                                  # no update installed
    release(rel, "0.1.0-old", "0.1.0", "")
    (rel / "current").write_text("0.1.0-old")
    assert pick(rel, REPO) == REPO                                  # a newer image wins over an old update
    release(rel, "99.0.0-new", "99.0.0", "")
    (rel / "current").write_text("99.0.0-new")
    assert pick(rel, REPO) == rel / "99.0.0-new"


def run_launch(tmp_path):
    env = dict(os.environ, DB_PATH=str(tmp_path / "state" / "bot.db"), UPDATE_WATCH_SECONDS="3")
    return subprocess.run([sys.executable, str(REPO / "launch.py")], env=env, capture_output=True, text=True, timeout=60)


def test_launch_rolls_back_a_broken_update(tmp_path):
    rel = tmp_path / "state" / "releases"
    release(rel, "99.0.0-bad", "99.0.0", "import sys; sys.exit(3)\n")
    (rel / "current").write_text("99.0.0-bad")
    (rel / "previous").write_text("")
    (rel / "just_updated").write_text("x")
    r = run_launch(tmp_path)
    assert r.returncode == 1 and (rel / "current").read_text() == "" and (rel / "rolled_back").exists()
    assert pick(rel, REPO) == REPO                                  # next start: the image's code again


def test_launch_runs_a_good_update(tmp_path):
    rel = tmp_path / "state" / "releases"
    d = release(rel, "99.0.0-good", "99.0.0", "import os, time; open('ran', 'w').write(os.environ['BOT_LAUNCHER']); time.sleep(5)\n")
    (rel / "current").write_text("99.0.0-good")
    (rel / "just_updated").write_text("x")
    r = run_launch(tmp_path)
    assert r.returncode == 0 and (d / "ran").read_text() == "1"
    assert (rel / "current").read_text() == "99.0.0-good" and not (rel / "just_updated").exists()


def test_launch_stop_during_watch_is_not_a_failure(tmp_path):
    rel = tmp_path / "state" / "releases"
    release(rel, "99.0.0-good", "99.0.0", "import time; time.sleep(30)\n")
    (rel / "current").write_text("99.0.0-good")
    (rel / "previous").write_text("")
    (rel / "just_updated").write_text("x")
    env = dict(os.environ, DB_PATH=str(tmp_path / "state" / "bot.db"), UPDATE_WATCH_SECONDS="20")
    p = subprocess.Popen([sys.executable, str(REPO / "launch.py")], env=env)
    import time
    time.sleep(2)
    p.terminate()                                                   # docker stop / restart
    p.wait(timeout=20)
    assert (rel / "current").read_text() == "99.0.0-good" and not (rel / "rolled_back").exists()


def test_stale_update_error_is_cleared_on_start(tmp_path):
    from run import update_status_on_start
    st = Store(str(tmp_path / "s.db"))
    st.set("update_status", {"state": "error", "text": "Permission denied …"})          # from 1.5.1
    update_status_on_start(st, tmp_path / "rolled_back")
    assert st.get("update_status") is None
    st.set("update_status", {"state": "error", "text": "x", "from": __version__})       # this version's own error
    update_status_on_start(st, tmp_path / "rolled_back")
    assert st.get("update_status")["text"] == "x"
    (tmp_path / "rolled_back").write_text("9.9.9")
    update_status_on_start(st, tmp_path / "rolled_back")
    assert st.get("update_status")["state"] == "error" and not (tmp_path / "rolled_back").exists()


def test_update_message_can_be_dismissed(tmp_path):
    from fastapi.testclient import TestClient
    from bot.config import Settings
    from dashboard.app import create_app
    cfg = Settings(mode="demo", api_key="x", api_secret="y", db_path=str(tmp_path / "d.db"), dashboard_token="")
    st = Store(cfg.db_path)
    st.set("update_status", {"state": "error", "text": "alt"})
    c = TestClient(create_app(cfg, st))
    assert c.delete("/api/update/status").status_code == 200 and st.get("update_status") is None


def test_only_new_packages_trigger_a_download():
    from bot.updater import _reqs
    old = "requests>=2.31\npandas>=2.1\npytest>=8.0\n"
    assert _reqs("# runtime\nrequests>=2.31\npandas >= 2.1\n") <= _reqs(old)      # removal only: no pip
    assert not _reqs("requests>=2.31\npandas>=3.0\n") <= _reqs(old)              # changed: install
