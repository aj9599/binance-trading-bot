"""Error paths around orders: lost answers, stops that fill while being replaced, partial stop fills."""
import pytest

from bot.exchange import BinanceError

from bot.config import Settings
from bot.engine import Engine
from bot.store import Store
from tests.fake_exchange import FakeBinance, FakeFutures, synthetic_candles


def spot(tmp_path):
    cfg = Settings(mode="demo", api_key="x", api_secret="y", symbols=["BTCUSDT"], db_path=str(tmp_path / "s.db"))
    ex = FakeBinance(synthetic_candles())
    st = Store(cfg.db_path)
    return cfg, ex, st, Engine(cfg, st, ex)


def futures(tmp_path):
    cfg = Settings(mode="demo", api_key="x", api_secret="y", symbols=["BTCUSDT"], market="futures",
                   leverage=2, db_path=str(tmp_path / "f.db"))
    ex = FakeFutures(synthetic_candles())
    st = Store(cfg.db_path)
    return cfg, ex, st, Engine(cfg, st, ex)


def until_position(ex, eng, st):
    eng.step()
    while not st.positions() and ex.i < len(ex.df):
        ex.advance(); eng.step()
    assert st.positions()
    return st.positions()["BTCUSDT"]


def first_signal_index(tmp_path):
    """Candle index of the first spot buy in a clean run (same data in every test)."""
    cfg, ex, st, eng = spot(tmp_path / "probe")
    until_position(ex, eng, st)
    return ex.i


def coins(ex):
    return ex.bal.get("BTC", 0.0)


# --- 1. spot buy whose answer is lost ---------------------------------------------
def test_lost_spot_buy_is_taken_over_with_stop(tmp_path):
    i = first_signal_index(tmp_path)
    cfg, ex, st, eng = spot(tmp_path)
    eng.step()
    while ex.i < i - 1:
        ex.advance(); eng.step()
    ex.fail.add("buy_lost")              # coins are bought, the answer times out
    ex.advance(); eng.step()
    p = st.positions()["BTCUSDT"]
    assert ex.orders[p["stop_order_id"]]["status"] == "NEW"
    assert abs(p["qty"] - coins(ex)) < 1e-4            # tracks exactly what was bought (after fee)
    assert ex.orders[p["stop_order_id"]]["qty"] <= coins(ex) + 1e-12
    assert len(st.q("SELECT * FROM trades WHERE side='BUY'")) == 1
    assert not eng.pending_buys()


def test_lost_spot_buy_while_binance_unreachable_is_settled_next_loop(tmp_path):
    i = first_signal_index(tmp_path)
    cfg, ex, st, eng = spot(tmp_path)
    eng.step()
    while ex.i < i - 1:
        ex.advance(); eng.step()
    ex.fail |= {"buy_lost", "lookup_error"}   # answer lost AND the immediate lookup fails
    ex.advance(); eng.step()
    assert not st.positions() and eng.pending_buys()
    eng.step()                                # next loop (same candle): lookup works again
    p = st.positions()["BTCUSDT"]
    assert ex.orders[p["stop_order_id"]]["status"] == "NEW"
    assert not eng.pending_buys()


def test_lost_spot_buy_that_never_reached_binance(tmp_path, monkeypatch):
    i = first_signal_index(tmp_path)
    cfg, ex, st, eng = spot(tmp_path)
    eng.step()
    while ex.i < i - 1:
        ex.advance(); eng.step()
    ex.fail.add("buy_lost_unfilled")
    ex.advance(); eng.step()
    assert not st.positions() and eng.pending_buys()   # unknown yet: wait, don't guess
    import bot.engine as be
    monkeypatch.setattr(be, "PENDING_GRACE", 0)
    eng.step()
    assert not st.positions() and not eng.pending_buys()
    assert coins(ex) == 0


def test_refused_spot_buy_does_not_leave_pending(tmp_path):
    i = first_signal_index(tmp_path)
    cfg, ex, st, eng = spot(tmp_path)
    eng.step()
    while ex.i < i - 1:
        ex.advance(); eng.step()
    ex.fail.add("buy_refused")
    ex.advance()
    with pytest.raises(BinanceError):
        eng.step()
    assert not eng.pending_buys() and not st.positions()


# --- 2. an error must not swallow the candle's signal -----------------------------
def test_failed_entry_is_retried_on_the_same_candle(tmp_path):
    i = first_signal_index(tmp_path)
    cfg, ex, st, eng = spot(tmp_path)
    eng.step()
    while ex.i < i - 1:
        ex.advance(); eng.step()
    ex.fail.add("buy_refused")           # e.g. a temporary Binance error on the buy
    ex.advance()
    with pytest.raises(BinanceError):    # reported like any Binance error (log + connection status)
        eng.step()
    assert not st.positions()
    eng.step()                           # same candle, next loop
    assert st.positions(), "signal was lost after one failed attempt"


def test_error_on_one_coin_does_not_block_the_other(tmp_path):
    cfg = Settings(mode="demo", api_key="x", api_secret="y", symbols=["ETHUSDT", "BTCUSDT"],
                   db_path=str(tmp_path / "m.db"))
    ex = FakeBinance(synthetic_candles())
    real = ex.klines

    def klines(symbol, *a, **k):
        if symbol == "ETHUSDT":
            raise ConnectionError("ETH data down")
        return real(symbol, *a, **k)
    ex.klines = klines
    st = Store(cfg.db_path)
    eng = Engine(cfg, st, ex)
    try:
        eng.step()
    except ConnectionError:
        pass
    assert st.get("last_candle:BTCUSDT")


# --- 3. stop fills while it is being moved up --------------------------------------
def test_spot_stop_filled_during_trail_is_booked(tmp_path):
    cfg, ex, st, eng = spot(tmp_path)
    p = until_position(ex, eng, st)
    real_cancel = ex.cancel

    def cancel(symbol, oid):             # the stop fills just before the bot cancels it
        o = ex.orders[oid]
        if o["status"] == "NEW":
            ex.bal["BTC"] -= o["qty"]
            ex.bal["USDT"] += o["qty"] * o["stop"] * 0.999
            o.update(status="FILLED", filled=o["qty"], quote=o["qty"] * o["stop"] * 0.999)
        return real_cancel(symbol, oid)
    ex.cancel = cancel
    p["stop"] = p["stop"] * 0.5          # force a big trail on the next candle
    st.save_position(p)
    st.set("last_candle:BTCUSDT", None)
    eng.step()
    assert not st.positions()
    exits = st.q("SELECT * FROM trades WHERE reason='stop'")
    assert len(exits) == 1 and exits[0]["pnl"] is not None
    assert not [o for o in ex.orders.values() if o["status"] == "NEW"], "a new stop for coins already sold"


def test_futures_stop_filled_during_trail_is_booked(tmp_path):
    cfg, ex, st, eng = futures(tmp_path)
    p = until_position(ex, eng, st)
    real_cancel = ex.cancel

    def cancel(symbol, aid):
        a = ex.algos.get(aid)
        if a and a["status"] == "NEW":   # triggers just before the cancel arrives
            amt = ex.position_amt(symbol)
            ex._trade(symbol, "SELL" if amt > 0 else "BUY", abs(amt), ex.price(symbol))
            a["status"] = "FINISHED"
        return real_cancel(symbol, aid)
    ex.cancel = cancel
    p["stop"] = p["stop"] * (0.5 if p["side"] == "long" else 1.5)
    st.save_position(p)
    st.set("last_candle:BTCUSDT", None)
    eng.step()
    assert not st.positions()
    assert st.q("SELECT * FROM trades WHERE reason='stop'")
    assert not [a for a in ex.algos.values() if a["status"] == "NEW"]


# --- 4. spot stop only partly filled --------------------------------------------------
def test_partially_filled_spot_stop_sells_the_rest(tmp_path):
    cfg, ex, st, eng = spot(tmp_path)
    p = until_position(ex, eng, st)
    held = coins(ex)
    ex.partial_stop_fill(p["stop_order_id"], share=0.4)
    eng.step()
    assert not st.positions()
    exits = st.q("SELECT * FROM trades WHERE reason='stop' ORDER BY id")
    assert len(exits) == 2                               # the stop's part and the market sale of the rest
    assert abs(sum(t["qty"] for t in exits) - p["qty"]) < 1e-4
    assert coins(ex) < held * 0.01
    # the booked results add up to what the whole position made
    assert abs(sum(t["quote"] for t in exits) - sum(t["pnl"] for t in exits) - p["cost"]) < 1e-6


def test_cancelled_after_partial_fill_reprotects_the_rest(tmp_path):
    cfg, ex, st, eng = spot(tmp_path)
    p = until_position(ex, eng, st)
    ex.partial_stop_fill(p["stop_order_id"], share=0.3)
    ex.orders[p["stop_order_id"]]["status"] = "CANCELED"  # e.g. cancelled by hand in the app
    eng.step()
    p2 = st.positions()["BTCUSDT"]
    assert abs(p2["qty"] - p["qty"] * 0.7) < 1e-4
    o = ex.orders[p2["stop_order_id"]]
    assert o["status"] == "NEW" and o["qty"] <= coins(ex) + 1e-12
    assert len(st.q("SELECT * FROM trades WHERE reason='stop'")) == 1


def test_kill_books_partial_stop_fill(tmp_path):
    cfg, ex, st, eng = spot(tmp_path)
    p = until_position(ex, eng, st)
    ex.partial_stop_fill(p["stop_order_id"], share=0.5)
    eng.kill()
    assert not st.positions()
    rows = st.q("SELECT * FROM trades WHERE side='SELL'")
    assert abs(sum(t["qty"] for t in rows) - p["qty"]) < 1e-4


# --- findings of the risk review --------------------------------------------------
def _lost_and_unclear(tmp_path):
    i = first_signal_index(tmp_path)
    cfg, ex, st, eng = spot(tmp_path)
    eng.step()
    while ex.i < i - 1:
        ex.advance(); eng.step()
    ex.fail |= {"buy_lost", "lookup_error"}
    ex.advance(); eng.step()
    assert eng.pending_buys() and not st.positions()
    return cfg, ex, st, eng


def test_pending_buy_is_settled_even_when_area_is_switched_off(tmp_path):
    cfg, ex, st, eng = _lost_and_unclear(tmp_path)
    st.set("active", False)
    eng.step()
    p = st.positions()["BTCUSDT"]
    assert ex.orders[p["stop_order_id"]]["status"] == "NEW"


def test_kill_switch_closes_a_buy_that_turns_up_later(tmp_path):
    cfg, ex, st, eng = _lost_and_unclear(tmp_path)
    ex.fail.add("lookup_error")          # still unclear while the kill runs
    st.set("kill_requested", True)
    eng.step()
    assert st.get("enabled") is False
    eng.step()                           # now the lookup finds the filled buy
    assert not st.positions() and not eng.pending_buys()
    assert coins(ex) < 1e-4                # only rounding dust left
    assert st.q("SELECT * FROM trades WHERE reason='kill'")


def test_partial_stop_fill_is_never_booked_twice(tmp_path):
    cfg, ex, st, eng = spot(tmp_path)
    p = until_position(ex, eng, st)
    ex.partial_stop_fill(p["stop_order_id"], share=0.3)
    ex.orders[p["stop_order_id"]]["status"] = "CANCELED"
    real = eng.book_result

    def broken(pnl):                     # e.g. "database is locked" right after the partial booking
        raise RuntimeError("database is locked")
    eng.book_result = broken
    with pytest.raises(RuntimeError):
        eng.step()
    eng.book_result = real
    eng.step()
    eng.step()
    p2 = st.positions()["BTCUSDT"]
    assert abs(p2["qty"] - coins(ex)) < 1e-4 and abs(p2["qty"] - p["qty"] * 0.7) < 1e-4
    assert len(st.q("SELECT * FROM trades WHERE reason='stop'")) == 1
    assert ex.orders[p2["stop_order_id"]]["status"] == "NEW"


def test_failing_candle_action_is_given_up_after_a_few_tries(tmp_path):
    i = first_signal_index(tmp_path)
    cfg, ex, st, eng = spot(tmp_path)
    eng.step()
    while ex.i < i - 1:
        ex.advance(); eng.step()
    ex.advance()
    from bot.engine import MAX_CANDLE_TRIES
    for _ in range(MAX_CANDLE_TRIES):
        ex.fail.add("buy_refused")
        with pytest.raises(BinanceError):
            eng.step()
    eng.step()                           # given up: no new attempt on this candle
    assert not st.positions()
    assert len(st.q("SELECT * FROM events WHERE msg LIKE '%Fehler bei der Prüfung%'")) == 1


def test_lost_sell_answer_is_not_sold_twice(tmp_path):
    cfg, ex, st, eng = spot(tmp_path)
    p = until_position(ex, eng, st)
    ex.bal["BTC"] += 1.0                 # Arno's own coins of the same asset
    ex.fail.add("sell_lost")
    with pytest.raises(TimeoutError):
        eng.close_position("BTCUSDT", "signal")
    assert st.positions()                # unclear: still tracked
    eng.close_position("BTCUSDT", "signal")
    assert not st.positions()
    assert abs(coins(ex) - 1.0) < 1e-4, "own coins were sold"
    sells = st.q("SELECT * FROM trades WHERE side='SELL'")
    assert len(sells) == 1 and abs(sells[0]["qty"] - p["qty"]) < 1e-6
