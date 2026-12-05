import pytest

from autotrader.strategies import build_strategy


def test_sma_long_in_uptrend_flat_in_downtrend(trend_bars):
    s = build_strategy({"name": "sma_crossover", "fast": 5, "slow": 20})
    t = s.target(trend_bars)
    assert t.iloc[:20].sum() == 0          # warmup -> flat
    assert t.iloc[150] == 1                # mid uptrend -> long
    assert t.iloc[-1] == 0                 # downtrend -> flat


def test_bad_params():
    with pytest.raises(ValueError):
        build_strategy({"name": "sma_crossover", "fast": 50, "slow": 20})
    with pytest.raises(ValueError):
        build_strategy({"name": "nope"})
