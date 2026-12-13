"""Out-of-sample check: pick strategy parameters on one period, test them on a later one.

    python -m backtest.oos --train 2020-01 2023-12 --test 2024-01 2026-11

If the parameters that looked best in training do not beat the defaults in the test
period, the "optimisation" was mostly fitting noise. Settings are the small-account
spot defaults (BTC+ETH, 2 positions); fees, slippage and the drawdown stop are included.
"""
import argparse
import itertools
import json

import pandas as pd

from backtest.data import load
from backtest.engine import Backtest, BTConfig, stats
from bot.risk import RiskParams
from bot.strategy import StrategyParams

GRID = dict(fast=[10, 20, 30], slow=[50, 100], trend=[100, 200], stop_atr=[2.0, 2.5, 3.0], trail_atr=[2.0, 3.0, 4.0])


def run(data, sp, a, start, end):
    part = {s: d[(d.time >= pd.Timestamp(start, tz="UTC")) & (d.time < pd.Timestamp(end, tz="UTC") + pd.offsets.MonthEnd(1))]
            for s, d in data.items()}
    risk = RiskParams(risk_per_trade=a.risk, max_position_pct=a.max_position, max_open_positions=a.max_open)
    cfg = BTConfig(start_equity=1000, strategy=sp, risk=risk, min_notional=0)
    trades, eq = Backtest(part, cfg).run()
    st = stats(trades, eq, 1000)
    st["score"] = st["total_return_pct"] / max(5.0, -st["max_drawdown_pct"])   # return per unit of drawdown
    return st


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbols", nargs="+", default=["BTCUSDT", "ETHUSDT"])
    ap.add_argument("--train", nargs=2, default=["2020-01", "2023-12"])
    ap.add_argument("--test", nargs=2, default=["2024-01", "2026-11"])
    ap.add_argument("--risk", type=float, default=0.025)
    ap.add_argument("--max-position", type=float, default=0.45)
    ap.add_argument("--max-open", type=int, default=2)
    a = ap.parse_args()
    # warm-up: load a year before training so EMA200 is ready (signals before the start are not traded)
    data = {s: load(s, "4h", a.train[0], a.test[1]) for s in a.symbols}
    rows = []
    for vals in itertools.product(*GRID.values()):
        p = dict(zip(GRID, vals))
        if p["fast"] >= p["slow"]:
            continue
        sp = StrategyParams(**p)
        tr, te = run(data, sp, a, *a.train), run(data, sp, a, *a.test)
        rows.append(p | {"train_ret": tr["total_return_pct"], "train_dd": tr["max_drawdown_pct"], "train_score": tr["score"],
                         "test_ret": te["total_return_pct"], "test_dd": te["max_drawdown_pct"], "test_score": te["score"]})
    df = pd.DataFrame(rows).sort_values("train_score", ascending=False).reset_index(drop=True)
    default = df[(df.fast == 20) & (df.slow == 50) & (df.trend == 200) & (df.stop_atr == 2.5) & (df.trail_atr == 3.0)].iloc[0]
    top = df.head(5)
    out = {
        "settings": vars(a),
        "combinations": len(df),
        "default": default.to_dict(),
        "default_train_rank": int(default.name) + 1,
        "best_in_training": top.to_dict("records"),
        "top5_avg_test_ret": round(top.test_ret.mean(), 1),
        "all_avg_test_ret": round(df.test_ret.mean(), 1),
        "rank_correlation_train_vs_test": round(df.train_score.rank().corr(df.test_score.rank()), 2),
    }
    print(json.dumps(out, indent=2, default=float))


if __name__ == "__main__":
    main()
