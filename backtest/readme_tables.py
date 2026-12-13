"""Recompute the README backtest tables:  python -m backtest.readme_tables

Every number comes from backtest.engine with the settings printed above each table,
including fees, slippage, the -3% daily pause and the -15% drawdown stop (back on
after 7 days, like Arno switching it on again). Periods are separate runs that start
with the start equity. Past results do not predict the future.
"""
import pandas as pd

from backtest.data import load
from backtest.engine import Backtest, BTConfig, stats
from bot.risk import RiskParams

PERIODS = {"2020-01 – 2026-11": ("2020-01", "2026-11"), "2022–23": ("2022-01", "2023-12"),
           "2024-01 – 2026-11": ("2024-01", "2026-11"), "last 12 months": ("2025-12", "2026-11")}
_cache: dict = {}


def data(symbols, start, end):
    out = {}
    for s in symbols:
        if s not in _cache:
            _cache[s] = load(s, "4h", "2020-01", "2026-11")
        d = _cache[s]
        a, b = pd.Timestamp(start, tz="UTC"), pd.Timestamp(end, tz="UTC") + pd.offsets.MonthEnd(1) + pd.Timedelta(days=1)
        d = d[(d.time >= a) & (d.time < b)]
        if len(d) > 250:
            out[s] = d
    return out


def run(symbols, start, end, equity, risk, futures=False, leverage=1.0, max_dd=0.15):
    rp = RiskParams(risk_per_trade=risk[0], max_position_pct=risk[1], max_open_positions=risk[2], max_drawdown_pct=max_dd)
    cfg = BTConfig(start_equity=equity, risk=rp, fee=0.0005 if futures else 0.001, allow_short=futures,
                   leverage=leverage if futures else 1.0, funding_per_bar=0.00005 if futures else 0.0,
                   min_notional=20.0 if futures else 5.0)
    bt = Backtest(data(symbols, start, end), cfg)
    tr, eq = bt.run()
    st = stats(tr, eq, equity)
    st["dd_stops"] = len(bt.dd_events)
    return st


def bh(symbols, start, end):
    d = data(symbols, start, end)
    eq = pd.concat([x.set_index("time")["close"] / x["close"].iloc[0] for x in d.values()], axis=1).mean(axis=1)
    return (eq.iloc[-1] - 1) * 100, (eq / eq.cummax() - 1).min() * 100


def pct(x):
    return f"{x:+.0f}%".replace("-", "−")


def table(rows, symbols_bh=None):
    print("| Setup | " + " | ".join(PERIODS) + " | Worst drawdown | Drawdown stops |")
    print("|---|" + "---|" * (len(PERIODS) + 2))
    for name, kw in rows:
        res = {p: run(start=a, end=b, **kw) for p, (a, b) in PERIODS.items()}
        full = res["2020-01 – 2026-11"]
        print(f"| {name} | " + " | ".join(pct(r["total_return_pct"]) for r in res.values())
              + f" | {pct(full['max_drawdown_pct'])} | {full['dd_stops']} |", flush=True)
    if symbols_bh:
        r = {p: bh(symbols_bh, a, b) for p, (a, b) in PERIODS.items()}
        print("| Buy & hold | " + " | ".join(pct(x[0]) for x in r.values())
              + f" | {pct(r['2020-01 – 2026-11'][1])} | – |")


def main():
    btc_eth = ["BTCUSDT", "ETHUSDT"]
    print("\nSpot, BTC + ETH, 10,000 USDT, default limits (1% risk, 30% per coin, 2 positions)\n")
    table([("Bot", dict(symbols=btc_eth, equity=10_000, risk=(0.01, 0.30, 2)))], btc_eth)
    print("\nSpot, small account 25 USDT (2.5% risk, 45% per coin, 2 positions), more coins?\n")
    five = btc_eth + ["SOLUSDT", "BNBUSDT", "XRPUSDT"]
    eight = five + ["ADAUSDT", "DOGEUSDT", "LINKUSDT"]
    table([("BTC only, 1 position", dict(symbols=["BTCUSDT"], equity=25, risk=(0.025, 0.9, 1))),
           ("**BTC + ETH, 2 positions**", dict(symbols=btc_eth, equity=25, risk=(0.025, 0.45, 2))),
           ("5 coins, 2 positions", dict(symbols=five, equity=25, risk=(0.025, 0.45, 2))),
           ("8 coins, 2 positions", dict(symbols=eight, equity=25, risk=(0.025, 0.45, 2)))], btc_eth)
    print("\nETH, 17 USDT: spot long only vs futures long + short 3x\n")
    table([("Spot long only, 2.5% risk", dict(symbols=["ETHUSDT"], equity=17, risk=(0.025, 0.9, 1))),
           ("Futures L+S 3x, 6% risk", dict(symbols=["ETHUSDT"], equity=17, risk=(0.06, 1.5, 1), futures=True, leverage=3)),
           ("Futures L+S 3x, 6% risk, no drawdown stop",
            dict(symbols=["ETHUSDT"], equity=17, risk=(0.06, 1.5, 1), futures=True, leverage=3, max_dd=1.0))],
          ["ETHUSDT"])


if __name__ == "__main__":
    main()
