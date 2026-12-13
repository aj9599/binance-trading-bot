"""Self-update from GitHub, triggered from the dashboard.

How it works (no Docker socket needed):
1. Ask the GitHub API for the newest commit on the branch (read-only token).
2. Download that version as a tarball and unpack it into its own folder in the
   state volume (see bot/releases.py). The program files of the image are never
   touched: on the Synology they are not writable by the bot.
3. Check that the new code imports, point releases/current at it and exit.
   Docker's restart policy starts the container again; launch.py starts the new
   code and goes back to the previous one if it does not stay up for 60 s.

Updates live in the state volume, so they survive restarts and rebuilds. A rebuilt
image with a newer version wins over an older update.
"""
import base64
import io
import json
import re
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from pathlib import Path

import requests

from .releases import code_version, parse_version, pick, read, releases_dir, version_from_source

APP = Path(__file__).resolve().parent.parent
KEEP = 2   # release folders kept: the current one and the one before


def changelog_entries(text):
    """[{'version': '1.3.0', 'date': '10.12.2026', 'items': [...]}, ...] from CHANGELOG.md."""
    out, cur = [], None
    for line in (text or "").splitlines():
        m = re.match(r"^##\s+v?(\d+\.\d+\.\d+)\s*(?:[–-]\s*(.+))?$", line.strip())
        if m:
            cur = {"version": m.group(1), "date": (m.group(2) or "").strip(), "items": []}
            out.append(cur)
        elif cur and line.strip().startswith(("- ", "* ")):
            cur["items"].append(line.strip()[2:].strip())
    return out
API = "https://api.github.com"


class Updater:
    def __init__(self, store, repo: str, token: str, branch: str = "main", app_dir: Path = APP, exit_fn=None,
                 trading_lock=None, rel_dir: Path = None, image_dir: Path = None, launcher: bool = None):
        self.store, self.repo, self.token, self.branch = store, repo, token, branch
        self.trading_lock = trading_lock   # held while the engine is mid-step (e.g. placing an order)
        self.app = Path(app_dir)            # the code that is running now
        self.rel = Path(rel_dir) if rel_dir else releases_dir()
        self.image = Path(image_dir or os.getenv("BOT_IMAGE_DIR") or self.app)
        # updates only take effect when the bot was started by launch.py (Docker: start.sh)
        self.launcher = os.getenv("BOT_LAUNCHER") == "1" if launcher is None else launcher
        self.exit_fn = exit_fn or (lambda: os._exit(0))
        self._cache = None
        self._lock = threading.Lock()

    # --- info -----------------------------------------------------------------
    @property
    def configured(self) -> bool:
        return bool(self.token and self.repo)

    def installed(self) -> dict:
        """The version that runs, or that will run after the restart an update triggers."""
        code = pick(self.rel, self.image) if self.launcher else self.app
        info = {"version": code_version(code), "dir": str(code)}
        f = code / "VERSION"
        if f.exists():
            try:
                info = json.loads(f.read_text()) | info
            except ValueError:
                pass
        return info

    def _file(self, path, ref):
        r = self._get(f"/repos/{self.repo}/contents/{path}", params={"ref": ref})
        return base64.b64decode(r.json()["content"]).decode()

    def _get(self, path, **kw):
        r = requests.get(API + path, headers={"Authorization": f"Bearer {self.token}",
                                              "Accept": "application/vnd.github+json",
                                              "X-GitHub-Api-Version": "2022-11-28"}, timeout=20, **kw)
        if r.status_code == 401:
            raise RuntimeError("GitHub-Token ungültig oder abgelaufen.")
        if r.status_code == 404:
            raise RuntimeError("Repository nicht gefunden – hat der Token Lesezugriff darauf?")
        r.raise_for_status()
        return r

    def check(self, force=False) -> dict:
        if not self.configured:
            return {"configured": False, "installed": self.installed()}
        if self._cache and not force and time.time() - self._cache[0] < 600:
            return self._cache[1]
        head = self._get(f"/repos/{self.repo}/commits/{self.branch}").json()
        sha = head["sha"]
        try:
            remote_version = version_from_source(self._file("bot/version.py", sha))
        except RuntimeError:
            remote_version = None   # older release without a version file
        try:
            log = changelog_entries(self._file("CHANGELOG.md", sha))
        except Exception:
            log = []
        cur = self.installed()
        newer = parse_version(remote_version) > parse_version(cur.get("version"))
        latest = {"sha": sha, "version": remote_version, "date": head["commit"]["committer"]["date"]}
        changes = [e for e in log if parse_version(e["version"]) > parse_version(cur.get("version"))]
        current_entry = next((e for e in log if e["version"] == cur.get("version")), None)
        out = {"configured": True, "installed": cur | ({"date_label": current_entry["date"]} if current_entry else {}),
               "latest": latest | ({"date_label": log[0]["date"]} if log and log[0]["version"] == remote_version else {}),
               "update_available": newer, "changes": changes[:10], "checked": time.time()}
        self._cache = (time.time(), out)
        return out

    # --- install --------------------------------------------------------------
    def status(self, text, state="running", step=None):
        """step (download, check, install, restart) drives the progress window in the dashboard."""
        self.store.set("update_status", {"state": state, "text": text, "time": time.time(), "step": step,
                                         "from": code_version(self.app)})

    def install_async(self):
        if not self._lock.acquire(blocking=False):
            raise RuntimeError("Update läuft bereits.")
        self.status("Update gestartet…", step="download")
        threading.Thread(target=self._install_guarded, daemon=True).start()

    def _install_guarded(self):
        try:
            self.install()
        except Exception as e:
            self.status(f"Update fehlgeschlagen: {e}. Die bisherige Version läuft weiter.", "error")
            self.store.log(f"Update fehlgeschlagen: {e}", "error")
        finally:
            self._lock.release()

    def install(self):
        if not self.launcher:
            raise RuntimeError("der Bot wurde nicht über launch.py gestartet (Docker: start.sh). "
                               "Bitte einmal manuell aktualisieren")
        info = self.check(force=True)
        if not info.get("update_available"):
            raise RuntimeError("keine neuere Version vorhanden")
        sha, version = info["latest"]["sha"], info["latest"]["version"]
        self.rel.mkdir(parents=True, exist_ok=True)
        target = self.rel / f"{version}-{sha[:7]}"
        self.status("Lade neue Version von GitHub…", step="download")
        blob = self._get(f"/repos/{self.repo}/tarball/{sha}", allow_redirects=True).content
        with tempfile.TemporaryDirectory(dir=self.rel, prefix=".download-") as tmp:
            with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as tar:
                tar.extractall(tmp, filter="data")
            src = next(Path(tmp).iterdir())          # GitHub wraps everything in one folder
            missing = [m for m in ("bot", "dashboard", "run.py") if not (src / m).exists()]
            if missing:
                raise RuntimeError(f"Download unvollständig ({', '.join(missing)} fehlt).")

            self.status("Prüfe die neue Version…", step="check")
            env = dict(os.environ)
            new_reqs = (src / "requirements.txt").read_text() if (src / "requirements.txt").exists() else ""
            old_reqs = (self.app / "requirements.txt").read_text() if (self.app / "requirements.txt").exists() else ""
            if not _reqs(new_reqs) <= _reqs(old_reqs):   # only new or changed packages need a download
                self.status("Installiere neue Python-Pakete…", step="check")
                subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "--disable-pip-version-check",
                                "--target", str(src / ".deps"), "-r", str(src / "requirements.txt")],
                               check=True, timeout=900)
                env["PYTHONPATH"] = str(src / ".deps")
            test = subprocess.run([sys.executable, "-c", "import run, bot.engine, dashboard.app"],
                                  cwd=src, env=env, capture_output=True, text=True, timeout=120)
            if test.returncode != 0:
                raise RuntimeError("neue Version startet nicht: " + (test.stderr.strip().splitlines() or ["?"])[-1])

            self.status("Installiere…", step="install")
            (src / "VERSION").write_text(json.dumps({"sha": sha, "installed_at": time.time()}))
            shutil.rmtree(target, ignore_errors=True)
            if target.exists():
                target = self.rel / f"{version}-{sha[:7]}-{int(time.time())}"
            src.rename(target)
        running = "" if self.app.resolve() == self.image.resolve() else self.app.name
        (self.rel / "previous").write_text(running)
        (self.rel / "current").write_text(target.name)
        (self.rel / "just_updated").write_text(sha)
        self._prune({target.name, running})
        self.store.log(f"Update auf Version {version} installiert. Neustart…")
        self.status(f"Version {version} installiert. Der Bot startet neu…", "restarting", step="restart")
        if self.trading_lock is not None:
            self.trading_lock.acquire(timeout=120)   # never restart in the middle of an order
        time.sleep(2)
        self.exit_fn()

    def _prune(self, keep):
        """Delete old release folders (best effort; a leftover folder is harmless)."""
        for d in self.rel.iterdir():
            if d.is_dir() and d.name not in keep:
                shutil.rmtree(d, ignore_errors=True)


def _reqs(text: str) -> set:
    """Requirement lines without comments and blanks, e.g. {"pandas>=2.1", ...}."""
    return {line.split("#")[0].strip().replace(" ", "") for line in text.splitlines()} - {""}
