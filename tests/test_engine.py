import os

from autotrader.brokers.paper import PaperBroker
from autotrader.config import live_orders_enabled, orders_allowed
from autotrader.engine import Engine
from autotrader.risk import RiskManager
from autotrader.strategies import build_strategy
from tests.conftest import make_bars


def build(cfg, bars, send=True):
    price = {"v": float(bars["Close"].iloc[-1])}
    broker = PaperBroker(f"{cfg['state_dir']}/paper.json", price_fn=lambda s: price["v"], starting_cash=100_000)
    risk = RiskManager(cfg["risk"], cfg["state_dir"], cfg["kill_switch_file"])
    eng = Engine(cfg, broker, build_strategy(cfg["strategy"]), risk, lambda s: bars, send_orders=send)
    return eng, broker, price


def test_buys_on_signal_and_respects_position_cap(cfg, trend_bars):
    eng, broker, _ = build(cfg, trend_bars.iloc[:150])  # uptrend -> long
    eng.run_cycle()
    pos = broker.get_positions()["AAA"]
    assert pos.qty * pos.avg_cost <= 100_000 * cfg["risk"]["max_position_pct"] + 1
    assert (eng.journal).exists()


def test_sells_on_exit_signal(cfg, trend_bars):
    eng, broker, price = build(cfg, trend_bars.iloc[:150])
    eng.run_cycle()
    eng.history_fn = lambda s: trend_bars           # now in downtrend
    price["v"] = float(trend_bars["Close"].iloc[-1])
    cfg["risk"]["stop_loss_pct"] = 0.99             # isolate signal exit
    broker.clear_price_cache()
    eng.run_cycle()
    assert "AAA" not in broker.get_positions()


def test_dry_run_sends_nothing(cfg, trend_bars):
    eng, broker, _ = build(cfg, trend_bars.iloc[:150], send=False)
    eng.run_cycle()
    assert broker.get_positions() == {}
    assert "DRY-RUN" in eng.journal.read_text()


def test_kill_switch_blocks(cfg, trend_bars):
    open(cfg["kill_switch_file"], "w").close()
    eng, broker, _ = build(cfg, trend_bars.iloc[:150])
    eng.run_cycle()
    assert broker.get_positions() == {}


def test_live_gates(cfg, monkeypatch):
    monkeypatch.delenv("AUTOTRADER_LIVE", raising=False)
    cfg["broker"] = "robinhood"
    cfg["live_trading"] = True
    assert not orders_allowed(cfg)                  # env var missing
    monkeypatch.setenv("AUTOTRADER_LIVE", "yes")
    assert orders_allowed(cfg) and live_orders_enabled(cfg)
    cfg["live_trading"] = False
    assert not orders_allowed(cfg)
    cfg["broker"] = "webull"; cfg["webull"]["paper"] = True
    assert orders_allowed(cfg) and not live_orders_enabled(cfg)
