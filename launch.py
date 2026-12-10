"""Container entrypoint (via start.sh): start the right code and roll back a bad update.

Picks the newest code (the image, or an update installed from the dashboard into
the state volume, see bot/releases.py). Right after an update, the new version is
watched for 60 s; if it does not stay up, the previous code is used again.
"""
import os
import signal
import subprocess
import sys
from pathlib import Path

from bot.releases import IMAGE, pick, read, releases_dir

WATCH_SECONDS = int(os.getenv("UPDATE_WATCH_SECONDS", "60"))


def main():
    rel = releases_dir()
    code = pick(rel)
    env = dict(os.environ, BOT_LAUNCHER="1", BOT_IMAGE_DIR=str(IMAGE))
    deps = code / ".deps"
    if deps.is_dir():   # Python packages added by an update
        env["PYTHONPATH"] = str(deps) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    cmd = [sys.executable, "run.py"] + sys.argv[1:]
    print(f"Starte Code aus {code}", flush=True)
    flag = rel / "just_updated"
    if not flag.exists() or code == IMAGE:
        flag.unlink(missing_ok=True)
        os.chdir(code)
        os.execve(sys.executable, cmd, env)
    flag.unlink()
    p = subprocess.Popen(cmd, cwd=code, env=env)
    stopping = []

    def forward(sig, frame):   # e.g. container stopped or restarted: not a failed start
        stopping.append(sig)
        p.send_signal(sig)
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, forward)
    try:
        rc = p.wait(timeout=WATCH_SECONDS)
    except subprocess.TimeoutExpired:
        sys.exit(p.wait())   # new version is up: from now on it is just the bot
    if stopping or rc == 0:  # stopped from outside, or exited on purpose (e.g. the next update)
        sys.exit(rc)
    print(f"Neue Version beendete sich nach dem Update (Code {rc}): zurück zur vorherigen.", file=sys.stderr, flush=True)
    (rel / "current").write_text(read(rel, "previous"))
    (rel / "rolled_back").write_text(code.name)
    sys.exit(1)   # Docker's restart policy starts the previous version


if __name__ == "__main__":
    main()
