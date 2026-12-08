from autotrader.strategies.base import Param, Strategy
from autotrader.strategies.breakout import Breakout
from autotrader.strategies.guard import DecayGuard
from autotrader.strategies.ibs_dip import IbsDip
from autotrader.strategies.ma_ladder import MaLadder
from autotrader.strategies.rsi_reversion import RsiReversion
from autotrader.strategies.sma_crossover import SmaCrossover
from autotrader.strategies.trend_filter import TrendFilter

REGISTRY: dict[str, type[Strategy]] = {
    cls.name: cls for cls in (SmaCrossover, TrendFilter, MaLadder, RsiReversion, IbsDip, Breakout)
}


def strategy_class(name: str) -> type[Strategy]:
    try:
        return REGISTRY[name]
    except KeyError:
        raise ValueError(f"Unknown strategy '{name}'. Available: {', '.join(REGISTRY)}") from None


def build_strategy(cfg: dict) -> Strategy:
    """Build from a config dict like {"name": "rsi_reversion", "period": 2, ...}.

    Keys that belong to other strategies are ignored, so one saved dict can hold
    the settings of every strategy; missing ones fall back to defaults.
    `decay_guard_days` > 0 wraps the strategy in a DecayGuard (see guard.py).
    """
    cls = strategy_class(cfg["name"])
    params = {p.key: cfg[p.key] for p in cls.PARAMS if cfg.get(p.key) is not None}
    strat = cls(**params)
    guard = int(cfg.get("decay_guard_days") or 0)
    return DecayGuard(strat, guard) if guard else strat


def catalog() -> list[dict]:
    return [cls.catalog() for cls in REGISTRY.values()]


def all_param_keys() -> set[str]:
    return {p.key for cls in REGISTRY.values() for p in cls.PARAMS} | {"decay_guard_days"}


def history_days(strategy: Strategy) -> int:
    """Calendar days of daily bars the live bot should load for this strategy."""
    bars = strategy.warmup + (getattr(strategy, "days", 0) or 0) + 30
    return int(bars * 1.5) + 10


__all__ = ["Param", "Strategy", "REGISTRY", "build_strategy", "catalog", "strategy_class", "all_param_keys", "history_days", "DecayGuard"]
