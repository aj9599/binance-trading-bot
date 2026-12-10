"""Self-update from GitHub, triggered from the dashboard.

How it works (no Docker socket needed):
1. Ask the GitHub API for the newest commit on the branch (read-only token).
2. Download that version as a tarball, unpack it into a staging folder and check
   that it imports.
3. Back up the running code to .previous, copy the new code over it, install
   changed requirements, write VERSION and exit. Docker's restart policy starts
   the container again with the new code. start.sh restores .previous if the new
   version does not stay up.

The container's own filesystem survives a restart, so the update stays. If the
image is rebuilt later, the dashboard simply offers the update again.
"""
import io
import json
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

APP = Path(__file__).resolve().parent.parent
MANAGED = ["bot", "dashboard", "run.py", "requirements.txt", "start.sh"]
API = "https://api.github.com"


class Updater:
    def __init__(self, store, repo: str, token: str, branch: str = "main", app_dir: Path = APP, exit_fn=None,
                 trading_lock=None):
        self.store, self.repo, self.token, self.branch = store, repo, token, branch
        self.trading_lock = trading_lock   # held while the engine is mid-step (e.g. placing an order)
        self.app = Path(app_dir)
        self.exit_fn = exit_fn or (lambda: os._exit(0))
        self._cache = None
        self._lock = threading.Lock()

    # --- info -----------------------------------------------------------------
    @property
    def configured(self) -> bool:
        return bool(self.token and self.repo)

    def installed(self) -> dict:
        f = self.app / "VERSION"
        if f.exists():
            try:
                return json.loads(f.read_text())
            except ValueError:
                pass
        return {"sha": None}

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
        latest = {"sha": head["sha"], "date": head["commit"]["committer"]["date"],
                  "message": head["commit"]["message"].splitlines()[0]}
        cur = self.installed()
        changes = []
        if cur.get("sha") and cur["sha"] != latest["sha"]:
            try:
                cmp = self._get(f"/repos/{self.repo}/compare/{cur['sha']}...{latest['sha']}").json()
                changes = [{"sha": c["sha"][:7], "message": c["commit"]["message"].splitlines()[0],
                            "date": c["commit"]["committer"]["date"]} for c in cmp.get("commits", [])][::-1]
            except Exception:
                changes = []
        elif not cur.get("sha"):
            changes = [{"sha": latest["sha"][:7], "message": latest["message"], "date": latest["date"]}]
        out = {"configured": True, "installed": cur, "latest": latest,
               "update_available": cur.get("sha") != latest["sha"], "changes": changes[:20],
               "checked": time.time()}
        self._cache = (time.time(), out)
        return out

    # --- install --------------------------------------------------------------
    def status(self, text, state="running"):
        self.store.set("update_status", {"state": state, "text": text, "time": time.time()})

    def install_async(self):
        if not self._lock.acquire(blocking=False):
            raise RuntimeError("Update läuft bereits.")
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
        info = self.check(force=True)
        sha = info["latest"]["sha"]
        self.status("Lade neue Version von GitHub…")
        blob = self._get(f"/repos/{self.repo}/tarball/{sha}", allow_redirects=True).content
        with tempfile.TemporaryDirectory(dir=self.app) as tmp:
            with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as tar:
                tar.extractall(tmp, filter="data")
            src = next(Path(tmp).iterdir())          # GitHub wraps everything in one folder
            missing = [m for m in ("bot", "dashboard", "run.py") if not (src / m).exists()]
            if missing:
                raise RuntimeError(f"Download unvollständig ({', '.join(missing)} fehlt).")

            self.status("Prüfe die neue Version…")
            new_reqs = (src / "requirements.txt").read_text() if (src / "requirements.txt").exists() else ""
            old_reqs = (self.app / "requirements.txt").read_text() if (self.app / "requirements.txt").exists() else ""
            if new_reqs != old_reqs:
                self.status("Installiere neue Python-Pakete…")
                subprocess.run([sys.executable, "-m", "pip", "install", "--user", "--quiet",
                                "--disable-pip-version-check", "-r", str(src / "requirements.txt")],
                               check=True, timeout=900)
            test = subprocess.run([sys.executable, "-c", "import run, bot.engine, dashboard.app"],
                                  cwd=src, capture_output=True, text=True, timeout=120)
            if test.returncode != 0:
                raise RuntimeError("neue Version startet nicht: " + (test.stderr.strip().splitlines() or ["?"])[-1])

            self.status("Installiere…")
            prev = self.app / ".previous"
            shutil.rmtree(prev, ignore_errors=True)
            prev.mkdir()
            for name in MANAGED + ["VERSION"]:
                p = self.app / name
                if p.is_dir():
                    shutil.copytree(p, prev / name)
                elif p.exists():
                    shutil.copy2(p, prev / name)
            for name in MANAGED:
                s, d = src / name, self.app / name
                if not s.exists():
                    continue
                if s.is_dir():
                    shutil.rmtree(d, ignore_errors=True)
                    shutil.copytree(s, d)
                else:
                    shutil.copy2(s, d)
        (self.app / "VERSION").write_text(json.dumps(
            {"sha": sha, "date": info["latest"]["date"], "message": info["latest"]["message"],
             "installed_at": time.time()}))
        (self.app / ".just_updated").write_text(sha)
        self.store.log(f"Update installiert ({sha[:7]}: {info['latest']['message']}). Neustart…")
        self.status("Update installiert. Der Bot startet neu…", "restarting")
        if self.trading_lock is not None:
            self.trading_lock.acquire(timeout=120)   # never restart in the middle of an order
        time.sleep(2)
        self.exit_fn()
