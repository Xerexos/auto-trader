from autotrader.strategies.base import Param, Strategy
from autotrader.strategies.breakout import Breakout
from autotrader.strategies.rsi_reversion import RsiReversion
from autotrader.strategies.sma_crossover import SmaCrossover
from autotrader.strategies.trend_filter import TrendFilter

REGISTRY: dict[str, type[Strategy]] = {
    cls.name: cls for cls in (SmaCrossover, TrendFilter, RsiReversion, Breakout)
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
    """
    cls = strategy_class(cfg["name"])
    params = {p.key: cfg[p.key] for p in cls.PARAMS if cfg.get(p.key) is not None}
    return cls(**params)


def catalog() -> list[dict]:
    return [cls.catalog() for cls in REGISTRY.values()]


def all_param_keys() -> set[str]:
    return {p.key for cls in REGISTRY.values() for p in cls.PARAMS}


__all__ = ["Param", "Strategy", "REGISTRY", "build_strategy", "catalog", "strategy_class", "all_param_keys"]
