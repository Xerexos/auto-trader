import numpy as np
import pandas as pd
import pytest

from autotrader.strategies import REGISTRY, build_strategy, catalog
from autotrader.strategies.rsi_reversion import rsi
from tests.conftest import make_bars


def test_registry_and_catalog():
    assert list(REGISTRY) == ["sma_crossover", "trend_filter", "ma_ladder", "rsi_reversion", "ibs_dip", "breakout"]
    keys = [p["key"] for c in catalog() for p in c["params"]]
    assert len(keys) == len(set(keys)), "parameter keys must be unique across strategies"


def test_build_ignores_other_strategies_settings():
    shared = {"name": "breakout", "fast": 20, "slow": 50, "rsi_buy": 10, "breakout_high": 30}
    s = build_strategy(shared)
    assert s.params() == {"breakout_high": 30, "breakout_low": 20}


@pytest.mark.parametrize("cfg", [
    {"name": "trend_filter", "trend_ma": 5},          # below min
    {"name": "rsi_reversion", "rsi_buy": 80, "rsi_sell": 70},
    {"name": "breakout", "breakout_high": 20, "breakout_low": 30},
    {"name": "sma_crossover", "fast": 10.5},
])
def test_invalid_params(cfg):
    with pytest.raises(ValueError):
        build_strategy(cfg)


def test_trend_filter():
    closes = np.concatenate([np.linspace(100, 150, 120), np.linspace(150, 90, 80)])
    t = build_strategy({"name": "trend_filter", "trend_ma": 50}).target(make_bars(closes))
    assert t.iloc[:49].sum() == 0 and t.iloc[110] == 1 and t.iloc[-1] == 0


def test_rsi_values():
    up = pd.Series(np.linspace(1, 50, 50))
    assert rsi(up, 14).iloc[-1] == 100            # only gains
    down = pd.Series(np.linspace(50, 1, 50))
    assert rsi(down, 14).iloc[-1] < 1             # only losses
    flat_noise = pd.Series(100 + np.tile([1.0, -1.0], 50))
    assert 40 < rsi(flat_noise, 14).iloc[-1] < 60


def test_rsi_reversion_buys_dip_in_uptrend_only():
    rng = np.random.default_rng(0)
    up = 100 + np.arange(300) * 0.3 + rng.normal(0, 0.5, 300)
    up[250:253] -= 8                                     # sharp dip in an uptrend
    t = build_strategy({"name": "rsi_reversion", "rsi_trend": 100}).target(make_bars(up))
    assert t.iloc[250:256].max() == 1
    down = 200 - np.arange(300) * 0.3
    down[250:253] -= 8                                   # dip in a downtrend: no buy
    t2 = build_strategy({"name": "rsi_reversion", "rsi_trend": 100}).target(make_bars(down))
    assert t2.sum() == 0


def test_breakout_enters_on_new_high_exits_on_new_low():
    closes = np.concatenate([np.full(60, 100.0), np.linspace(100, 130, 30), np.linspace(130, 100, 30)])
    bars = make_bars(closes)
    bars["High"], bars["Low"] = bars["Close"], bars["Close"]
    t = build_strategy({"name": "breakout", "breakout_high": 20, "breakout_low": 10}).target(bars)
    assert t.iloc[:61].sum() == 0
    assert t.iloc[62] == 1 and t.iloc[85] == 1
    assert t.iloc[-1] == 0


def test_signals_never_use_future_data():
    """Changing future bars must not change past signals (no lookahead)."""
    rng = np.random.default_rng(3)
    base = 100 * np.exp(np.cumsum(rng.normal(0, 0.02, 400)))
    alt = base.copy()
    alt[300:] *= 1.5
    for name in REGISTRY:
        s = build_strategy({"name": name})
        a, b = s.target(make_bars(base)), s.target(make_bars(alt))
        assert (a.iloc[:300] == b.iloc[:300]).all(), name
