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

APP = Path(__file__).resolve().parent.parent
MANAGED = ["bot", "dashboard", "run.py", "requirements.txt", "start.sh", "CHANGELOG.md"]


def parse_version(v):
    """'1.2.10' -> (1, 2, 10); anything unparsable sorts lowest."""
    m = re.match(r"^\s*v?(\d+)\.(\d+)\.(\d+)", v or "")
    return tuple(int(x) for x in m.groups()) if m else (0, 0, 0)


def version_from_source(text):
    m = re.search(r'__version__\s*=\s*["\']([^"\']+)["\']', text or "")
    return m.group(1) if m else None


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


def sync_dir(src: Path, dst: Path):
    """Make dst a copy of src by overwriting files in place.

    Deleting a whole folder can fail inside some container storage drivers
    (Synology), so folders are never removed and recreated. Files that no
    longer exist in src are removed where possible; a leftover file is harmless.
    """
    shutil.copytree(src, dst, dirs_exist_ok=True)
    for root, dirs, files in os.walk(dst, topdown=False):
        rel = Path(root).relative_to(dst)
        for f in files:
            if not (src / rel / f).exists():
                try:
                    (Path(root) / f).unlink()
                except OSError:
                    pass
        for d in dirs:
            if not (src / rel / d).exists():
                shutil.rmtree(Path(root) / d, ignore_errors=True)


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
        info = {}
        f = self.app / "VERSION"
        if f.exists():
            try:
                info = json.loads(f.read_text())
            except ValueError:
                pass
        vf = self.app / "bot" / "version.py"
        info["version"] = version_from_source(vf.read_text()) if vf.exists() else None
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
        if not info.get("update_available"):
            raise RuntimeError("keine neuere Version vorhanden")
        sha, version = info["latest"]["sha"], info["latest"]["version"]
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
            prev.mkdir(exist_ok=True)
            for name in MANAGED + ["VERSION"]:
                p = self.app / name
                if p.is_dir():
                    sync_dir(p, prev / name)
                elif p.exists():
                    shutil.copy2(p, prev / name)
            try:
                for name in MANAGED:
                    s, d = src / name, self.app / name
                    if not s.exists():
                        continue
                    if s.is_dir():
                        sync_dir(s, d)
                    else:
                        shutil.copy2(s, d)
            except Exception:
                # half-installed code must never be started: put the old files back
                for name in MANAGED:
                    b = prev / name
                    if b.is_dir():
                        sync_dir(b, self.app / name)
                    elif b.exists():
                        shutil.copy2(b, self.app / name)
                raise
        (self.app / "VERSION").write_text(json.dumps({"sha": sha, "installed_at": time.time()}))
        (self.app / ".just_updated").write_text(sha)
        self.store.log(f"Update auf Version {version} installiert. Neustart…")
        self.status(f"Version {version} installiert. Der Bot startet neu…", "restarting")
        if self.trading_lock is not None:
            self.trading_lock.acquire(timeout=120)   # never restart in the middle of an order
        time.sleep(2)
        self.exit_fn()
