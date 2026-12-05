from autotrader.risk import RiskManager


def rm(tmp_path, **over):
    cfg = {"max_position_pct": 0.10, "max_total_exposure_pct": 0.5, "stop_loss_pct": 0.05,
           "max_daily_loss_pct": 0.03, "max_trades_per_day": 2, "min_cash_reserve": 0}
    cfg.update(over)
    return RiskManager(cfg, tmp_path, tmp_path / "KILL")


def test_position_cap(tmp_path):
    d = rm(tmp_path).check_buy(price=100, equity=100_000, cash=100_000,
                               current_position_value=0, total_invested=0)
    assert d.allowed and d.qty == 100          # 10% of 100k / $100


def test_exposure_cap(tmp_path):
    d = rm(tmp_path).check_buy(100, 100_000, 100_000, 0, total_invested=49_950)
    assert not d.allowed


def test_daily_loss_halts_buys_but_not_sells(tmp_path):
    r = rm(tmp_path)
    r.start_cycle(100_000)
    r.start_cycle(96_000)
    assert r.day["halted"]
    assert not r.check_buy(10, 96_000, 96_000, 0, 0).allowed
    assert r.check_sell().allowed


def test_kill_switch(tmp_path):
    r = rm(tmp_path)
    (tmp_path / "KILL").write_text("x")
    assert not r.check_buy(10, 1e5, 1e5, 0, 0).allowed
    assert not r.check_sell().allowed


def test_trade_limit(tmp_path):
    r = rm(tmp_path)
    r.record_trade(); r.record_trade()
    assert not r.check_buy(10, 1e5, 1e5, 0, 0).allowed


def test_stop_loss(tmp_path):
    r = rm(tmp_path)
    assert r.stop_loss_hit(94.9, 100) and not r.stop_loss_hit(96, 100)
