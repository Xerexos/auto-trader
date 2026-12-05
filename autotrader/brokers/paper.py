"""Built-in paper broker: simulated fills against latest market prices.

State persists to a JSON file so positions survive restarts.
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Callable

from autotrader.brokers.base import Broker, OrderResult, Position


class PaperBroker(Broker):
    name = "paper"

    def __init__(self, state_file: str | Path, price_fn: Callable[[str], float],
                 starting_cash: float = 100_000, commission: float = 0.0, slippage_pct: float = 0.0):
        self.state_file = Path(state_file)
        self.price_fn = price_fn
        self.commission = commission
        self.slippage_pct = slippage_pct
        self._prices: dict[str, float] = {}
        if self.state_file.exists():
            self.state = json.loads(self.state_file.read_text())
        else:
            self.state = {"cash": float(starting_cash), "positions": {}, "orders": []}
            self._save()

    def _save(self) -> None:
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        self.state_file.write_text(json.dumps(self.state, indent=2))

    def get_cash(self) -> float:
        return float(self.state["cash"])

    def get_positions(self) -> dict[str, Position]:
        return {s: Position(s, p["qty"], p["avg_cost"]) for s, p in self.state["positions"].items()}

    def get_price(self, symbol: str) -> float:
        if symbol not in self._prices:
            self._prices[symbol] = float(self.price_fn(symbol))
        return self._prices[symbol]

    def clear_price_cache(self) -> None:
        self._prices.clear()

    def market_order(self, symbol: str, side: str, qty: int) -> OrderResult:
        side = side.upper()
        px = self.get_price(symbol)
        positions = self.state["positions"]
        if side == "BUY":
            fill = px * (1 + self.slippage_pct)
            cost = fill * qty + self.commission
            if cost > self.state["cash"]:
                return OrderResult(symbol, side, qty, "rejected", raw={"reason": "insufficient cash"})
            pos = positions.get(symbol, {"qty": 0, "avg_cost": 0.0})
            new_qty = pos["qty"] + qty
            pos["avg_cost"] = (pos["qty"] * pos["avg_cost"] + qty * fill) / new_qty
            pos["qty"] = new_qty
            positions[symbol] = pos
            self.state["cash"] -= cost
        elif side == "SELL":
            pos = positions.get(symbol)
            if not pos or pos["qty"] < qty:
                return OrderResult(symbol, side, qty, "rejected", raw={"reason": "not enough shares"})
            fill = px * (1 - self.slippage_pct)
            self.state["cash"] += fill * qty - self.commission
            pos["qty"] -= qty
            if pos["qty"] == 0:
                del positions[symbol]
        else:
            raise ValueError(f"bad side {side}")
        order_id = f"paper-{len(self.state['orders']) + 1}"
        self.state["orders"].append({"id": order_id, "time": datetime.now().isoformat(timespec="seconds"),
                                     "symbol": symbol, "side": side, "qty": qty, "price": round(fill, 4)})
        self._save()
        return OrderResult(symbol, side, qty, "filled", price=fill, broker_id=order_id)
