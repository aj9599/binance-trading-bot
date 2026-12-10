"""Where dashboard updates are installed, and which code starts.

Updates are never written over the program files of the Docker image: on the
Synology those files turned out not to be writable by the bot (Permission denied,
1.5.0 and 2.0.0 updates). Instead each update is unpacked into the state volume,
next to the database, which the bot can always write:

    /app/state/releases/<version>-<sha>/   one folder per installed update
    /app/state/releases/current            name of the folder to start
    /app/state/releases/previous           what ran before (empty = the image)
    /app/state/releases/just_updated       set by the updater, read by launch.py
    /app/state/releases/rolled_back        set by launch.py after a failed start

launch.py starts the newest of: the image's own code, or the current release.
So rebuilding the image with a newer version simply wins over an old update.
"""
import os
import re
from pathlib import Path

IMAGE = Path(__file__).resolve().parent.parent


def releases_dir() -> Path:
    db = Path(os.getenv("DB_PATH", "bot.db")).resolve()
    return db.parent / "releases"


def parse_version(v):
    """'1.2.10' -> (1, 2, 10); anything unparsable sorts lowest."""
    m = re.match(r"^\s*v?(\d+)\.(\d+)\.(\d+)", v or "")
    return tuple(int(x) for x in m.groups()) if m else (0, 0, 0)


def version_from_source(text):
    m = re.search(r'__version__\s*=\s*["\']([^"\']+)["\']', text or "")
    return m.group(1) if m else None


def code_version(d: Path):
    f = Path(d) / "bot" / "version.py"
    try:
        return version_from_source(f.read_text())
    except OSError:
        return None


def read(rel: Path, name: str) -> str:
    try:
        return (rel / name).read_text().strip()
    except OSError:
        return ""


def pick(rel: Path = None, image: Path = IMAGE) -> Path:
    """The code folder to start: the current release if it is newer than the image."""
    rel = rel or releases_dir()
    cur = read(rel, "current")
    d = rel / cur if cur else None
    if d and (d / "run.py").exists() and parse_version(code_version(d)) > parse_version(code_version(image)):
        return d
    return image
