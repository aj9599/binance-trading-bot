"""Start the bot and the dashboard:  python run.py
Dashboard only (no trading):          python run.py --dashboard-only
"""
import argparse
import threading
from pathlib import Path

import uvicorn

from bot.config import Settings
from bot.engine import Engine
from bot.exchange import Binance
from bot.futures import BinanceFutures
from bot import areas, releases, settings
from bot.store import Store
from bot.updater import Updater
from bot.version import __version__
from dashboard.app import create_app


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dashboard-only", action="store_true")
    a = ap.parse_args()
    cfg = Settings()
    stores = areas.open_stores(cfg)          # spot -> bot.db, futures -> bot-futures.db
    store = stores["spot"]                   # update status and global state live here
    rolled = releases.releases_dir() / "rolled_back"     # written by launch.py
    if rolled.exists():
        store.log("Das letzte Update ist nicht sauber gestartet und wurde automatisch rückgängig gemacht.", "error")
        store.set("update_status", {"state": "error", "text": "Update rückgängig gemacht: die neue Version startete nicht."})
        rolled.unlink()
    elif (store.get("update_status") or {}).get("state") == "restarting":
        store.set("update_status", {"state": "done", "text": f"Version {__version__} erfolgreich installiert."})
    cfgs = {m: areas.area_cfg(cfg, m) for m in areas.MARKETS}
    engines = {}
    if not a.dashboard_only:
        cfg.validate()
        for m in areas.MARKETS:
            c = cfgs[m]
            ex = (BinanceFutures if c.futures else Binance)(c.base_url, c.api_key, c.api_secret)
            engines[m] = Engine(c, stores[m], ex)          # applies the dashboard settings of its area
            threading.Thread(target=engines[m].run_forever, daemon=True).start()
    else:
        for m in areas.MARKETS:
            settings.apply(cfgs[m], stores[m])
    updater = Updater(store, cfg.github_repo, cfg.github_token, cfg.github_branch,
                      trading_lock=areas.AllLocks(e.busy for e in engines.values()) if engines else None)
    app = create_app(cfg, stores, updater=updater, engines=engines, cfgs=cfgs)
    print(f"Dashboard: http://{cfg.dashboard_host}:{cfg.dashboard_port}")
    uvicorn.run(app, host=cfg.dashboard_host, port=cfg.dashboard_port, log_level="warning")


if __name__ == "__main__":
    main()
