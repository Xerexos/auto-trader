from autotrader.strategies.base import Strategy
from autotrader.strategies.sma_crossover import SmaCrossover

REGISTRY: dict[str, type[Strategy]] = {
    "sma_crossover": SmaCrossover,
}


def build_strategy(cfg: dict) -> Strategy:
    params = dict(cfg)
    name = params.pop("name")
    try:
        cls = REGISTRY[name]
    except KeyError:
        raise ValueError(f"Unknown strategy '{name}'. Available: {', '.join(REGISTRY)}") from None
    return cls(**params)
