"""The trading loop: signals -> risk checks -> orders -> journal."""
from __future__ import annotations

import csv
import json
import logging
import time
from datetime import datetime, time as dtime
from pathlib import Path
from typing import Callable
from zoneinfo import ZoneInfo

import pandas as pd

from autotrader.brokers.base import Broker
from autotrader.risk import RiskManager
from autotrader.strategies.base import Strategy

log = logging.getLogger("autotrader")
NY = ZoneInfo("America/New_York")


def market_open(now: datetime | None = None) -> bool:
    """Regular US session, Mon-Fri 9:30-16:00 ET. (Exchange holidays are not checked.)"""
    now = (now or datetime.now(NY)).astimezone(NY)
    return now.weekday() < 5 and dtime(9, 30) <= now.time() < dtime(16, 0)


class Engine:
    def __init__(self, cfg: dict, broker: Broker, strategy: Strategy, risk: RiskManager,
                 history_fn: Callable[[str], pd.DataFrame], send_orders: bool, live: bool = False):
        self.cfg, self.broker, self.strategy, self.risk = cfg, broker, strategy, risk
        self.history_fn = history_fn
        self.send_orders = send_orders
        self.live = live
        self.state_dir = Path(cfg["state_dir"])
        self.stopped_path = self.state_dir / "stopped.json"
        self.journal = Path(cfg["log_dir"]) / "trades.csv"
        self.journal.parent.mkdir(parents=True, exist_ok=True)
        self.state_dir.mkdir(parents=True, exist_ok=True)

    # symbols that were stopped out and must wait for the signal to reset
    def _stopped(self) -> set[str]:
        return set(json.loads(self.stopped_path.read_text())) if self.stopped_path.exists() else set()

    def _save_stopped(self, s: set[str]) -> None:
        self.stopped_path.write_text(json.dumps(sorted(s)))

    def _journal(self, row: dict) -> None:
        new = not self.journal.exists()
        with self.journal.open("a", newline="") as f:
            w = csv.DictWriter(f, fieldnames=["time", "broker", "mode", "symbol", "side", "qty",
                                              "price", "reason", "status", "broker_id"])
            if new:
                w.writeheader()
            w.writerow(row)

    def _execute(self, symbol: str, side: str, qty: int, price: float, reason: str) -> None:
        mode = ("LIVE" if self.live else "PAPER") if self.send_orders else "DRY-RUN"
        status, oid, fill = "not_sent", None, price
        if self.send_orders:
            res = self.broker.market_order(symbol, side, qty)
            status, oid = res.status, res.broker_id
            fill = res.price or price
            if res.status != "rejected":
                self.risk.record_trade()
            else:
                log.warning("Order rejected: %s %s %s -> %s", side, qty, symbol, res.raw)
        log.info("[%s] %s %d %s @ ~%.2f (%s) -> %s", mode, side, qty, symbol, fill, reason, status)
        self._journal({"time": datetime.now().isoformat(timespec="seconds"), "broker": self.broker.name,
                       "mode": mode, "symbol": symbol, "side": side, "qty": qty, "price": round(fill, 4),
                       "reason": reason, "status": status, "broker_id": oid or ""})

    def run_cycle(self) -> None:
        if hasattr(self.broker, "clear_price_cache"):
            self.broker.clear_price_cache()
        if self.risk.kill_switch_on():
            log.warning("Kill switch file '%s' present: no orders this cycle.", self.risk.kill_file)
            return
        positions = self.broker.get_positions()
        cash = self.broker.get_cash()
        values = {s: p.qty * self.broker.get_price(s) for s, p in positions.items()}
        equity = cash + sum(values.values())
        self.risk.start_cycle(equity)
        log.info("Equity $%.2f | cash $%.2f | positions %s", equity, cash,
                 {s: p.qty for s, p in positions.items()} or "none")
        if self.risk.day["halted"]:
            log.warning("Daily loss limit hit: buys are halted until tomorrow (sells still allowed).")

        stopped = self._stopped()
        for sym in self.cfg["symbols"]:
            try:
                bars = self.history_fn(sym)
                if len(bars) <= self.strategy.warmup:
                    log.warning("%s: only %d bars, need > %d; skipping", sym, len(bars), self.strategy.warmup)
                    continue
                want = float(self.strategy.target(bars).iloc[-1])
                price = self.broker.get_price(sym)
            except Exception as e:  # one bad symbol shouldn't stop the others
                log.error("%s: data error: %s", sym, e)
                continue

            if want == 0:
                stopped.discard(sym)
            pos = positions.get(sym)

            if pos and self.risk.stop_loss_hit(price, pos.avg_cost):
                if self.risk.check_sell().allowed:
                    self._execute(sym, "SELL", int(pos.qty), price, "stop_loss")
                    stopped.add(sym)
            elif pos and want == 0:
                if self.risk.check_sell().allowed:
                    self._execute(sym, "SELL", int(pos.qty), price, "signal_exit")
            elif not pos and want == 1 and sym not in stopped:
                d = self.risk.check_buy(price, equity, cash, 0.0, sum(values.values()))
                if d.allowed:
                    self._execute(sym, "BUY", d.qty, price, "signal_entry")
                    cash -= d.qty * price
                    values[sym] = d.qty * price
                else:
                    log.info("%s: buy signal skipped (%s)", sym, d.reason)
            else:
                log.info("%s: hold (signal=%s, position=%s, price=%.2f)", sym, int(want),
                         pos.qty if pos else 0, price)
        self._save_stopped(stopped)

    def run_forever(self) -> None:
        interval = float(self.cfg["loop"]["interval_minutes"]) * 60
        hours_only = self.cfg["loop"].get("market_hours_only", True)
        log.info("Starting loop: every %.0f min, market hours only=%s. Ctrl+C to stop.", interval / 60, hours_only)
        while True:
            try:
                if not hours_only or market_open():
                    self.run_cycle()
                else:
                    log.info("Market closed; waiting.")
            except Exception:
                log.exception("Cycle failed")
            time.sleep(interval)
