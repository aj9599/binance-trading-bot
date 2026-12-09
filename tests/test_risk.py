from bot.risk import RiskParams, daily_loss_hit, drawdown_hit, position_size


def test_size_limited_by_risk():
    r = RiskParams(risk_per_trade=0.01, max_position_pct=1.0)
    qty = position_size(10_000, 100, 95, 10_000, r)
    assert abs(qty * 5 - 100) < 1e-9          # losing 5/unit at stop = 1% of 10k


def test_size_capped_by_position_pct_and_cash():
    r = RiskParams(risk_per_trade=0.5, max_position_pct=0.3)
    assert position_size(10_000, 100, 99, 10_000, r) * 100 <= 3000 + 1e-6
    assert position_size(10_000, 100, 99, 500, r) * 100 <= 500


def test_invalid_stop_gives_zero():
    assert position_size(10_000, 100, 101, 10_000, RiskParams()) == 0


def test_limits():
    r = RiskParams(max_daily_loss_pct=0.03, max_drawdown_pct=0.15)
    assert daily_loss_hit(10_000, 9_690, r) and not daily_loss_hit(10_000, 9_800, r)
    assert drawdown_hit(12_000, 10_100, r) and not drawdown_hit(12_000, 11_000, r)
