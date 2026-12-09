"""Run a backtest:  python -m backtest.run --symbols BTCUSDT ETHUSDT --start 2020-01 --end 2026-11"""
import argparse
import json
from pathlib import Path

import pandas as pd

from backtest.data import load
from backtest.engine import Backtest, BTConfig, stats


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbols", nargs="+", default=["BTCUSDT", "ETHUSDT"])
    ap.add_argument("--interval", default="4h")
    ap.add_argument("--start", default="2020-01")
    ap.add_argument("--end", default="2026-11")
    ap.add_argument("--equity", type=float, default=10_000)
    ap.add_argument("--out", default="backtest/results")
    a = ap.parse_args()

    data = {s: load(s, a.interval, a.start, a.end) for s in a.symbols}
    cfg = BTConfig(start_equity=a.equity)
    trades, equity = Backtest(data, cfg).run()
    st = stats(trades, equity, a.equity)

    # buy-and-hold benchmark, equal weight
    bh = sum((d["close"].iloc[-1] / d["close"].iloc[0]) for d in data.values()) / len(data)
    bh_eq = pd.concat([d.set_index("time")["close"] / d["close"].iloc[0] for d in data.values()], axis=1).mean(axis=1)
    st["buy_hold_return_pct"] = round((bh - 1) * 100, 1)
    st["buy_hold_max_drawdown_pct"] = round((bh_eq / bh_eq.cummax() - 1).min() * 100, 1)

    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    trades.to_csv(out / "trades.csv", index=False)
    equity.rename("equity").to_csv(out / "equity.csv")
    (out / "stats.json").write_text(json.dumps(st, indent=2))
    print(json.dumps(st, indent=2))


if __name__ == "__main__":
    main()
