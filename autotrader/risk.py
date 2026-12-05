"""Risk controls applied before every order in live/paper trading."""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path


@dataclass
class Decision:
    allowed: bool
    qty: int = 0
    reason: str = ""


class RiskManager:
    def __init__(self, risk_cfg: dict, state_dir: str | Path, kill_switch_file: str | Path):
        self.cfg = risk_cfg
        self.kill_file = Path(kill_switch_file)
        self.state_path = Path(state_dir) / "risk_day.json"
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.day = self._load()

    # ---- daily state -------------------------------------------------
    def _load(self) -> dict:
        if self.state_path.exists():
            d = json.loads(self.state_path.read_text())
            if d.get("date") == date.today().isoformat():
                return d
        return {"date": date.today().isoformat(), "start_equity": None, "trades": 0, "halted": False}

    def _save(self) -> None:
        self.state_path.write_text(json.dumps(self.day, indent=2))

    def start_cycle(self, equity: float) -> None:
        if self.day.get("date") != date.today().isoformat():
            self.day = {"date": date.today().isoformat(), "start_equity": None, "trades": 0, "halted": False}
        if self.day["start_equity"] is None:
            self.day["start_equity"] = equity
        loss = 1 - equity / self.day["start_equity"] if self.day["start_equity"] else 0.0
        if loss >= float(self.cfg["max_daily_loss_pct"]):
            self.day["halted"] = True
        self._save()

    def record_trade(self) -> None:
        self.day["trades"] += 1
        self._save()

    # ---- checks ------------------------------------------------------
    def kill_switch_on(self) -> bool:
        return self.kill_file.exists()

    def check_sell(self) -> Decision:
        """Sells reduce risk, so they are only blocked by the kill switch."""
        if self.kill_switch_on():
            return Decision(False, reason="kill switch active")
        return Decision(True)

    def check_buy(self, price: float, equity: float, cash: float,
                  current_position_value: float, total_invested: float) -> Decision:
        if self.kill_switch_on():
            return Decision(False, reason="kill switch active")
        if self.day["halted"]:
            return Decision(False, reason=f"daily loss limit ({self.cfg['max_daily_loss_pct']:.0%}) hit")
        if self.day["trades"] >= int(self.cfg["max_trades_per_day"]):
            return Decision(False, reason="max trades per day reached")
        if price <= 0:
            return Decision(False, reason="bad price")
        room_symbol = equity * float(self.cfg["max_position_pct"]) - current_position_value
        room_total = equity * float(self.cfg["max_total_exposure_pct"]) - total_invested
        room_cash = cash - float(self.cfg["min_cash_reserve"])
        budget = min(room_symbol, room_total, room_cash)
        qty = int(budget // price)
        if qty <= 0:
            return Decision(False, reason="no room under position/exposure/cash limits")
        return Decision(True, qty=qty)

    def stop_loss_hit(self, price: float, avg_cost: float) -> bool:
        return avg_cost > 0 and price <= avg_cost * (1 - float(self.cfg["stop_loss_pct"]))
