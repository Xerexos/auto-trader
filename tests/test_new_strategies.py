"""MA ladder (partial positions), IBS dip (fill at the close) and the decay guard."""
from datetime import datetime

import numpy as np
import pandas as pd
import pytest

from autotrader.backtest import run_backtest, run_sleeve
from autotrader.engine import NY, in_close_window
from autotrader.strategies import DecayGuard, build_strategy, history_days
from autotrader.strategies.ibs_dip import IbsDip, ibs
from autotrader.strategies.ma_ladder import MaLadder
from tests.conftest import make_bars
from tests.test_engine import build


def test_ladder_targets_are_thirds(trend_bars):
    t = MaLadder(10, 20, 30).target(trend_bars)
    assert set(np.round(t.unique(), 4)) <= {0.0, 0.3333, 0.6667, 1.0}
    assert (t.iloc[:30] < 1).all()            # slowest average not ready yet
    assert t.iloc[150] == 1.0                 # deep in the uptrend: all three parts in
    assert t.iloc[-1] == 0.0                  # end of the downtrend: all out
    with pytest.raises(ValueError):
        MaLadder(50, 40, 200)


def test_backtest_holds_partial_positions(trend_bars):
    res = run_sleeve("AAA", trend_bars, MaLadder(10, 20, 30), 30_000)
    buys = [t for t in res.trades if t.side == "BUY"]
    sells = [t for t in res.trades if t.side == "SELL"]
    assert len(buys) >= 3 and len(sells) >= 3             # steps in and out a third at a time
    assert buys[0].qty < 30_000 / trend_bars["Open"].iloc[0] / 2
    closed = [t for t in res.trades if t.rt_pnl is not None]
    assert closed and sells[-1].rt_pnl is not None         # ends flat: the round trip is recorded
    assert res.equity.iloc[-1] > 0


def test_ibs_and_dip_rules():
    bars = make_bars([100] * 6)
    bars["High"] = [101, 101, 101, 101, 101, 101]
    bars["Low"] = [99, 99, 99, 99, 99, 99]
    bars["Close"] = [100.0, 99.2, 99.5, 100.8, 99.1, 99.3]  # weak, middling, strong, weak, weak
    x = ibs(bars).round(2).tolist()
    assert x == [0.5, 0.1, 0.25, 0.9, 0.05, 0.15]
    t = IbsDip(0.2, 0.5, 2).target(bars).tolist()
    # buy at close of day 1; day 2 not strong enough (held 1); day 3 strong -> sell
    # day 4 weak -> buy; day 5 still weak and time's not up -> hold
    assert t == [0, 1, 1, 0, 1, 1]


def test_close_fill_trades_on_the_signal_bar():
    bars = make_bars([100, 100, 100, 100])
    bars["Close"] = [100, 99.2, 100.8, 100]
    bars["Low"] = [99, 99, 99, 99]
    bars["High"] = [101, 101, 101, 101]
    res = run_sleeve("AAA", bars, IbsDip(), 10_000)
    assert [(t.side, t.date, round(t.price, 1)) for t in res.trades] == [
        ("BUY", bars.index[1], 99.2), ("SELL", bars.index[2], 100.8)]


def test_decay_guard_pauses_a_losing_strategy():
    # a strategy that is always long in a market that falls for 2 years, then rises
    path = np.concatenate([np.linspace(100, 50, 300), np.linspace(50, 120, 300)])
    bars = make_bars(path)
    always = build_strategy({"name": "trend_filter", "trend_ma": 20})
    guarded = build_strategy({"name": "trend_filter", "trend_ma": 20, "decay_guard_days": 100})
    assert isinstance(guarded, DecayGuard) and guarded.trend_ma == 20 and guarded.warmup == 20
    raw, g = always.target(bars), guarded.target(bars)
    assert (g <= raw).all()
    # no paused bars before the look-back is filled
    assert (g.iloc[:100] == raw.iloc[:100]).all()
    st = guarded.status(bars)
    assert st["paused"] is False and st["shadow_return_pct"] > 0  # recovered by the end
    with pytest.raises(ValueError):
        build_strategy({"name": "trend_filter", "decay_guard_days": 5})
    assert history_days(guarded) > history_days(always)


def test_guard_only_uses_past_data():
    rng = np.random.default_rng(1)
    bars = make_bars(100 * np.exp(np.cumsum(rng.normal(0, 0.01, 800))))
    g = build_strategy({"name": "sma_crossover", "fast": 5, "slow": 20, "decay_guard_days": 120})
    full = g.target(bars)
    for cut in (300, 500, 700):
        assert full.iloc[cut - 1] == g.target(bars.iloc[:cut]).iloc[-1]


def test_calmar_in_metrics(cfg, trend_bars):
    res = run_backtest({"AAA": trend_bars}, MaLadder(10, 20, 30), cfg)
    m = res["portfolio"]
    assert m["calmar"] == pytest.approx(m["cagr_pct"] / abs(m["max_drawdown_pct"]), rel=0.01)


def test_close_window():
    assert in_close_window(20, datetime(2026, 12, 8, 15, 45, tzinfo=NY))
    assert not in_close_window(20, datetime(2026, 12, 8, 15, 30, tzinfo=NY))
    assert not in_close_window(20, datetime(2026, 12, 6, 15, 50, tzinfo=NY))  # Sunday


def test_engine_partial_positions(cfg, trend_bars):
    cfg["strategy"] = {"name": "ma_ladder", "ladder_fast": 10, "ladder_mid": 20, "ladder_slow": 30}
    cfg["risk"]["stop_loss_pct"] = 0.99
    eng, broker, price = build(cfg, trend_bars.iloc[:150])
    eng.run_cycle()
    full = broker.get_positions()["AAA"].qty
    # price dips below the fast average only -> target 2/3 -> sells about a third
    bars = trend_bars.iloc[:150].copy()
    bars.iloc[-1, bars.columns.get_loc("Close")] = bars["Close"].iloc[-12:-1].mean() * 0.995
    eng.history_fn = lambda s: bars
    price["v"] = float(bars["Close"].iloc[-1])
    broker.clear_price_cache()
    assert round(eng.strategy.target(bars).iloc[-1], 3) == 0.667
    eng.run_cycle()
    left = broker.get_positions()["AAA"].qty
    assert 0.55 * full < left < 0.8 * full
    eng.run_cycle()  # same target again: no churn
    assert broker.get_positions()["AAA"].qty == left


def test_engine_close_strategy_waits_for_close(cfg):
    cfg["strategy"] = {"name": "ibs_dip"}
    bars = make_bars([100.0] * 30, start="2026-11-01")
    bars.iloc[-1, bars.columns.get_loc("Close")] = 99.2  # weak close today -> buy signal
    eng, broker, _ = build(cfg, bars)
    today = bars.index[-1]
    eng.now_fn = lambda: datetime(today.year, today.month, today.day, 11, 0, tzinfo=NY)
    eng.run_cycle()
    assert "AAA" not in broker.get_positions()          # morning: waits
    eng.now_fn = lambda: datetime(today.year, today.month, today.day, 15, 50, tzinfo=NY)
    eng.run_cycle()
    assert "AAA" in broker.get_positions()              # last minutes: buys
