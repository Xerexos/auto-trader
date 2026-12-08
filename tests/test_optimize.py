import numpy as np
import pandas as pd
import pytest

pytest.importorskip("optuna")

from autotrader.backtest import run_backtest  # noqa: E402
from autotrader.optimize import compare, optimize, split_date  # noqa: E402
from autotrader.strategies import build_strategy  # noqa: E402
from tests.conftest import make_bars  # noqa: E402


@pytest.fixture
def histories():
    rng = np.random.default_rng(7)
    out = {}
    for i, s in enumerate(["AAA", "BBB"]):
        c = 100 * np.exp(np.cumsum(rng.normal(0.0004, 0.015, 1500)))
        out[s] = make_bars(c, start="2018-01-01")
    return out


def test_eval_start_only_trades_after_cutoff(histories, cfg):
    cutoff = pd.Timestamp("2022-01-03")
    res = run_backtest(histories, build_strategy({"name": "sma_crossover"}), cfg, eval_start=cutoff)
    assert res["equity"].index[0] >= cutoff
    assert all(t.date > cutoff for t in res["trades"])


def test_compare_runs_every_strategy(histories, cfg):
    c = compare(histories, cfg)
    assert [r["name"] for r in c["results"]] == ["sma_crossover", "trend_filter", "ma_ladder", "rsi_reversion", "ibs_dip", "breakout"]
    assert c["buy_and_hold"]["total_return_pct"] is not None


def test_optimizer_never_sees_test_period(histories, cfg, monkeypatch):
    import autotrader.optimize as opt
    cutoff = split_date(histories, 0.7)
    seen_max = []
    real = opt.run_backtest

    def spy(h, strat, c, eval_start=None):
        if eval_start is None:                      # search/training calls
            seen_max.append(max(b.index[-1] for b in h.values()))
        return real(h, strat, c, eval_start=eval_start)

    monkeypatch.setattr(opt, "run_backtest", spy)
    r = optimize(histories, cfg, "sma_crossover", trials=12)
    assert seen_max and max(seen_max) < cutoff
    assert r["test_period"][0] == cutoff.date().isoformat()
    assert set(r["best_params"]) == {"fast", "slow"}
    assert r["best_params"]["fast"] < r["best_params"]["slow"]
    # defaults are always tried, so training score can't be below the default's
    assert r["optimized"]["train_score"] >= (r["default"]["train_score"] or -1e9)


def test_optimizer_flags_overfitting(histories, cfg):
    r = optimize(histories, cfg, "breakout", trials=15)
    assert isinstance(r["warnings"], list) and isinstance(r["holds_up"], bool)
    if r["optimized"]["test_score"] is not None and r["default"]["test_score"] is not None \
            and r["optimized"]["test_score"] < r["default"]["test_score"]:
        assert not r["holds_up"]


def test_optimizer_rejects_bad_input(histories, cfg):
    with pytest.raises(ValueError):
        optimize(histories, cfg, "nope", trials=5)
    with pytest.raises(ValueError):
        optimize(histories, cfg, "breakout", trials=5, objective="luck")
