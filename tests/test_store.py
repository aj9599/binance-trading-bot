from bot.store import Store


def test_wal_and_equity_pruning(tmp_path):
    st = Store(str(tmp_path / "s.db"))
    assert st.q("PRAGMA journal_mode")[0]["journal_mode"] == "wal"
    now = 10 * 86400 * 1000.0
    rows = [(now - 9 * 86400 + i * 30, 100 + i) for i in range(2 * 120)]      # 2 hours of 30 s values, 9 days ago
    rows += [(now - 3600 + i * 30, 200 + i) for i in range(120)]             # last hour
    for ts, e in rows:
        st._x("INSERT INTO equity VALUES (?,?)", (ts, e))
    st.prune_equity(now=now)
    old = st.q("SELECT * FROM equity WHERE ts < ?", (now - 7 * 86400,))
    assert 2 <= len(old) <= 3                       # one value per hour left
    assert old[-1]["equity"] == 100 + 2 * 120 - 1   # the last value of the hour is kept
    assert len(st.q("SELECT * FROM equity WHERE ts >= ?", (now - 7 * 86400,))) == 120
