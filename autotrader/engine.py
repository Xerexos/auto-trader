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


def in_close_window(minutes: float, now: datetime | None = None) -> bool:
    """True during the last `minutes` of the regular session (for strategies that trade at the close)."""
    now = (now or datetime.now(NY)).astimezone(NY)
    if not market_open(now):
        return False
    return (16 * 60) - (now.hour * 60 + now.minute + now.second / 60) <= minutes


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
        self.targets_path = self.state_dir / "targets.json"   # target each position was last sized for
        self.now_fn = lambda: datetime.now(NY)
        self.journal = Path(cfg["log_dir"]) / "trades.csv"
        self.journal.parent.mkdir(parents=True, exist_ok=True)
        self.state_dir.mkdir(parents=True, exist_ok=True)

    # symbols that were stopped out and must wait for the signal to reset
    def _stopped(self) -> set[str]:
        return set(json.loads(self.stopped_path.read_text())) if self.stopped_path.exists() else set()

    def _save_stopped(self, s: set[str]) -> None:
        self.stopped_path.write_text(json.dumps(sorted(s)))

    def _targets(self) -> dict[str, float]:
        return json.loads(self.targets_path.read_text()) if self.targets_path.exists() else {}

    def _save_targets(self, t: dict[str, float]) -> None:
        self.targets_path.write_text(json.dumps(t))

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
        targets = self._targets()
        at_close = getattr(self.strategy, "fill", "next_open") == "close"
        window = float(self.cfg["loop"].get("close_window_minutes", 20))
        now = self.now_fn()
        acting = not at_close or window <= 0 or in_close_window(window, now)
        if at_close and not acting:
            log.info("This strategy trades at the close: entries and exits wait for the last %.0f minutes "
                     "before 4 pm ET (stop-losses still apply).", window)
        max_pos = float(self.cfg["risk"]["max_position_pct"])
        for sym in self.cfg["symbols"]:
            try:
                bars = self.history_fn(sym)
                if len(bars) <= self.strategy.warmup:
                    log.warning("%s: only %d bars, need > %d; skipping", sym, len(bars), self.strategy.warmup)
                    continue
                if at_close and acting and bars.index[-1].date() < now.astimezone(NY).date():
                    log.warning("%s: today's price bar isn't in the data yet; skipping this cycle.", sym)
                    continue
                want = min(max(float(self.strategy.target(bars).iloc[-1]), 0.0), 1.0)
                price = self.broker.get_price(sym)
                guard = self.strategy.status(bars) if hasattr(self.strategy, "status") else None
            except Exception as e:  # one bad symbol shouldn't stop the others
                log.error("%s: data error: %s", sym, e)
                continue

            if guard and guard["paused"]:
                log.info("%s: paused by the decay guard: following the strategy would have returned %.1f%% "
                         "over the look-back period.", sym, guard["shadow_return_pct"])
            if want == 0:
                stopped.discard(sym)
            pos = positions.get(sym)
            cur_val = pos.qty * price if pos else 0.0
            held = float(targets.get(sym, 1.0 if pos else 0.0))

            if pos and self.risk.stop_loss_hit(price, pos.avg_cost):
                if self.risk.check_sell().allowed:
                    self._execute(sym, "SELL", int(pos.qty), price, "stop_loss")
                    stopped.add(sym)
                    targets[sym] = 0.0
            elif not acting:
                continue
            elif pos and want == 0:
                if self.risk.check_sell().allowed:
                    self._execute(sym, "SELL", int(pos.qty), price, "signal_exit")
                    targets[sym] = 0.0
                    values.pop(sym, None)
            elif want > 0 and sym not in stopped and (want != held or not pos):
                delta = want * equity * max_pos - cur_val
                if delta >= price:  # buy up to the target
                    d = self.risk.check_buy(price, equity, cash, cur_val, sum(values.values()))
                    qty = min(d.qty, int(delta // price)) if d.allowed else 0
                    if qty > 0:
                        self._execute(sym, "BUY", qty, price, "signal_entry" if not pos else "signal_add")
                        cash -= qty * price
                        values[sym] = cur_val + qty * price
                        targets[sym] = want
                    else:
                        log.info("%s: buy signal skipped (%s)", sym, d.reason or "position already at target")
                elif pos and -delta >= price:  # target lowered: sell part
                    if self.risk.check_sell().allowed:
                        qty = min(int(pos.qty), int(-delta // price))
                        self._execute(sym, "SELL", qty, price, "signal_reduce")
                        values[sym] = cur_val - qty * price
                        targets[sym] = want
                else:
                    targets[sym] = want
            else:
                log.info("%s: hold (target=%.0f%%, position=%s, price=%.2f)", sym, want * 100,
                         pos.qty if pos else 0, price)
        self._save_stopped(stopped)
        self._save_targets(targets)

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
