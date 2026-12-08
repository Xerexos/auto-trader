"""Strategy comparison and machine-learning parameter optimization.

Optimization uses Optuna's TPE sampler (a Bayesian / machine-learning search
that learns which parameter regions score well and samples there more). To
avoid fooling you with curve-fitting, the data is split in time:

  |------------- training (default 70%) -------------|---- test (30%) ----|
   parameters are searched ONLY here                   never seen during the
                                                       search; used to check
                                                       whether the result holds

The result reports both periods for the optimized AND the default settings,
plus buy-and-hold, and warns when the improvement doesn't survive the test.
"""
from __future__ import annotations

import math
from typing import Callable

import pandas as pd

from autotrader.backtest import buy_and_hold, metrics, run_backtest
from autotrader.strategies import REGISTRY, build_strategy, strategy_class

OBJECTIVES = {
    "calmar": "Calmar ratio (annual return ÷ worst drawdown)",
    "sharpe": "Sharpe ratio (return per unit of risk)",
    "return": "Annual return (CAGR)",
}
MIN_ROUND_TRIPS = 3


def compare(histories: dict[str, pd.DataFrame], cfg: dict, eval_start=None) -> dict:
    """Backtest every strategy (with its saved settings, else defaults) on the same data."""
    results, curves = [], {}
    for name, cls in REGISTRY.items():
        strat = build_strategy({**cfg["strategy"], "name": name})
        res = run_backtest(histories, strat, cfg, eval_start=eval_start)
        results.append({"name": name, "label": cls.label, "params": strat.params(), "metrics": res["portfolio"]})
        curves[name] = res["equity"]
    bh = buy_and_hold(histories, cfg, eval_start)
    return {"results": results, "buy_and_hold": metrics(bh), "curves": curves, "bh_curve": bh}


def score(m: dict, objective: str) -> float:
    if not m or m.get("round_trips", 0) < MIN_ROUND_TRIPS:
        return -1e6  # don't reward settings that (almost) never trade
    if objective == "sharpe":
        return float(m["sharpe"])
    if objective == "return":
        return float(m["cagr_pct"])
    if objective == "calmar":
        dd = abs(float(m["max_drawdown_pct"])) or 1.0
        return float(m["cagr_pct"]) / dd
    raise ValueError(f"Unknown objective {objective}")


def split_date(histories: dict[str, pd.DataFrame], train_frac: float) -> pd.Timestamp:
    start = min(b.index[0] for b in histories.values())
    end = max(b.index[-1] for b in histories.values())
    return (start + (end - start) * train_frac).normalize()


def _evaluate(histories, cfg, params: dict, name: str, cutoff: pd.Timestamp) -> tuple[dict, dict]:
    strat = build_strategy({"name": name, **params})
    train = {s: b[b.index < cutoff] for s, b in histories.items()}   # no peeking at the test period
    train = {s: b for s, b in train.items() if len(b) > strat.warmup + 20}
    m_train = run_backtest(train, strat, cfg)["portfolio"] if train else {}
    m_test = run_backtest(histories, strat, cfg, eval_start=cutoff)["portfolio"]
    return m_train, m_test


def optimize(histories: dict[str, pd.DataFrame], cfg: dict, strategy: str, trials: int = 100,
             objective: str = "calmar", train_frac: float = 0.7, seed: int = 42,
             progress: Callable[[int, int, float | None], None] | None = None) -> dict:
    if objective not in OBJECTIVES:
        raise ValueError(f"objective must be one of {', '.join(OBJECTIVES)}")
    if not 0.3 <= train_frac <= 0.9:
        raise ValueError("train_frac must be between 0.3 and 0.9")
    cls = strategy_class(strategy)
    trials = max(5, min(int(trials), 500))
    cutoff = split_date(histories, train_frac)
    train = {s: b[b.index < cutoff] for s, b in histories.items()}

    try:
        import optuna
        optuna.logging.set_verbosity(optuna.logging.WARNING)
    except ImportError as e:
        raise RuntimeError("Optimization needs: pip install optuna") from e

    def suggest(trial) -> dict:
        out = {}
        for p in cls.PARAMS:
            if p.integer:
                out[p.key] = trial.suggest_int(p.key, int(p.low), int(p.high))
            else:
                out[p.key] = trial.suggest_float(p.key, p.low, p.high)
        return out

    best_so_far = [None]

    def objective_fn(trial) -> float:
        params = suggest(trial)
        try:
            strat = cls(**params)
        except ValueError:
            return -1e9  # invalid combination (e.g. fast >= slow)
        usable = {s: b for s, b in train.items() if len(b) > strat.warmup + 20}
        if not usable:
            return -1e9
        val = score(run_backtest(usable, strat, cfg)["portfolio"], objective)
        if best_so_far[0] is None or val > best_so_far[0]:
            best_so_far[0] = val
        return val

    study = optuna.create_study(direction="maximize", sampler=optuna.samplers.TPESampler(seed=seed))
    # always try the defaults first so "optimized" can never be worse than default on training data
    study.enqueue_trial({p.key: p.default for p in cls.PARAMS})

    def cb(study_, trial):
        if progress:
            b = best_so_far[0]
            progress(trial.number + 1, trials, None if b is None or b <= -1e5 else round(b, 3))

    study.optimize(objective_fn, n_trials=trials, callbacks=[cb])

    best = {k: (round(v, 2) if isinstance(v, float) else v) for k, v in study.best_params.items()}
    defaults = {p.key: p.default for p in cls.PARAMS}
    opt_train, opt_test = _evaluate(histories, cfg, best, strategy, cutoff)
    def_train, def_test = _evaluate(histories, cfg, defaults, strategy, cutoff)
    bh_test = metrics(buy_and_hold(histories, cfg, eval_start=cutoff))

    s_opt_tr, s_opt_te = score(opt_train, objective), score(opt_test, objective)
    s_def_te = score(def_test, objective)
    warnings = []
    worse_than_default = s_opt_te < s_def_te
    collapsed = s_opt_tr > 0 and s_opt_te < 0.5 * s_opt_tr
    too_few = opt_test.get("round_trips", 0) < MIN_ROUND_TRIPS
    if worse_than_default:
        warnings.append("On the unseen test period the optimized settings did WORSE than the defaults. "
                        "The improvement was probably curve-fitting to the past; keep the defaults.")
    elif collapsed:
        warnings.append("The optimized settings did much worse on the unseen test period than in training. "
                        "Expect real results closer to the test numbers, or lower.")
    if too_few:
        warnings.append("Very few trades in the test period, so these numbers are not statistically meaningful.")
    if bh_test and opt_test and opt_test.get("total_return_pct", 0) < bh_test.get("total_return_pct", 0):
        warnings.append("Simply buying and holding beat the optimized strategy on the test period.")

    return {
        "strategy": strategy, "label": cls.label, "objective": objective, "objective_label": OBJECTIVES[objective],
        "trials": len(study.trials),
        "train_period": [min(b.index[0] for b in histories.values()).date().isoformat(),
                         (cutoff - pd.Timedelta(days=1)).date().isoformat()],
        "test_period": [cutoff.date().isoformat(), max(b.index[-1] for b in histories.values()).date().isoformat()],
        "best_params": best, "default_params": defaults,
        "optimized": {"train": opt_train, "test": opt_test,
                      "train_score": _finite(s_opt_tr), "test_score": _finite(s_opt_te)},
        "default": {"train": def_train, "test": def_test,
                    "train_score": _finite(score(def_train, objective)), "test_score": _finite(s_def_te)},
        "buy_and_hold_test": bh_test,
        "warnings": warnings,
        "holds_up": not (worse_than_default or collapsed or too_few),
    }


def _finite(x: float) -> float | None:
    return None if x is None or x <= -1e5 or math.isnan(x) else round(x, 3)
