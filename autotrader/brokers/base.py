from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass


@dataclass
class Position:
    symbol: str
    qty: float
    avg_cost: float


@dataclass
class OrderResult:
    symbol: str
    side: str
    qty: float
    status: str          # submitted | filled | rejected
    price: float | None = None
    broker_id: str | None = None
    raw: dict | None = None


class Broker(ABC):
    name = "base"

    @abstractmethod
    def get_cash(self) -> float:
        """Cash available to buy with."""

    @abstractmethod
    def get_positions(self) -> dict[str, Position]: ...

    @abstractmethod
    def get_price(self, symbol: str) -> float: ...

    @abstractmethod
    def market_order(self, symbol: str, side: str, qty: int) -> OrderResult: ...

    def get_equity(self) -> float:
        total = self.get_cash()
        for p in self.get_positions().values():
            total += p.qty * self.get_price(p.symbol)
        return total
