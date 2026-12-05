from autotrader.backtest import run_backtest, run_sleeve
from autotrader.strategies import build_strategy
from tests.conftest import make_bars


def test_backtest_profits_on_trend_and_no_lookahead(trend_bars, cfg):
    strat = build_strategy(cfg["strategy"])
    res = run_backtest({"AAA": trend_bars}, strat, cfg)
    assert res["portfolio"]["total_return_pct"] > 0
    first_buy = next(t for t in res["trades"] if t.side == "BUY")
    signal = strat.target(trend_bars)
    first_signal_day = signal[signal == 1].index[0]
    assert first_buy.date > first_signal_day   # executed on the NEXT bar


def test_stop_loss_triggers():
    import numpy as np
    closes = np.concatenate([np.linspace(100, 105, 30), [90.0] * 10])
    bars = make_bars(closes)
    strat = build_strategy({"name": "sma_crossover", "fast": 3, "slow": 10})
    r = run_sleeve("X", bars, strat, 10_000, stop_loss_pct=0.05)
    assert any(t.reason == "stop_loss" for t in r.trades)
    # no re-entry after stop while signal never reset
    stop_i = next(i for i, t in enumerate(r.trades) if t.reason == "stop_loss")
    assert all(t.side != "BUY" for t in r.trades[stop_i + 1:])
