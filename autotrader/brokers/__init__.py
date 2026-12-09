from __future__ import annotations

from pathlib import Path

from autotrader.brokers.base import Broker, OrderResult, Position


def build_broker(cfg: dict) -> Broker:
    name = cfg["broker"]
    state_dir = Path(cfg["state_dir"])
    from autotrader.brokers.registry import PACKAGES, library_installed
    if name in PACKAGES and not library_installed(name):
        raise RuntimeError(f"The {name} broker's library isn't installed. "
                           f"Run `python -m autotrader install-broker {name}` or tap Install on the Brokers page.")
    if name == "paper":
        from autotrader.brokers.paper import PaperBroker
        from autotrader.data import get_latest_price

        p = cfg["paper"]
        return PaperBroker(state_dir / "paper_account.json",
                           price_fn=lambda s: get_latest_price(s, cfg["data"]),
                           starting_cash=p["starting_cash"], commission=p["commission"],
                           slippage_pct=p["slippage_pct"])
    if name == "robinhood":
        from autotrader.brokers.robinhood import RobinhoodBroker
        return RobinhoodBroker(state_dir)
    if name == "schwab":
        from autotrader.brokers.schwab import SchwabBroker
        return SchwabBroker(state_dir)
    if name == "public":
        from autotrader.brokers.public import PublicBroker
        return PublicBroker()
    if name == "alpaca":
        from autotrader.brokers.alpaca import AlpacaBroker
        return AlpacaBroker(paper=cfg["alpaca"].get("paper", True))
    if name == "webull":
        from autotrader.brokers.webull import WebullBroker
        return WebullBroker(state_dir, paper=cfg["webull"].get("paper", True))
    raise ValueError(f"Unknown broker '{name}'. Use paper, alpaca, public, schwab, robinhood or webull.")


__all__ = ["Broker", "OrderResult", "Position", "build_broker"]
