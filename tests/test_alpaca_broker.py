from types import SimpleNamespace as NS

import pytest

pytest.importorskip("alpaca")

from autotrader.brokers.alpaca import AlpacaBroker  # noqa: E402
from autotrader.config import DEFAULTS, _merge, live_orders_enabled, orders_allowed  # noqa: E402


class FakeTrading:
    def __init__(self):
        self.orders = []

    def get_account(self):
        return NS(cash="5000", non_marginable_buying_power="4200.50", buying_power="16800")

    def get_all_positions(self):
        return [
            NS(symbol="SPY", qty="10", side="long", asset_class="us_equity", avg_entry_price="500.0",
               current_price="510.25"),
            NS(symbol="TSLA", qty="3", side="short", asset_class="us_equity", avg_entry_price="200", current_price="190"),
            NS(symbol="BTCUSD", qty="1", side="long", asset_class="crypto", avg_entry_price="1", current_price="1"),
        ]

    def submit_order(self, req):
        self.orders.append(req)
        if req.symbol == "BAD":
            raise RuntimeError("insufficient buying power")
        return NS(id="abc-123", status="accepted", filled_avg_price=None)


class FakeData:
    def __init__(self):
        self.calls = []

    def get_stock_latest_trade(self, req):
        self.calls.append(req)
        return {req.symbol_or_symbols: NS(price=123.45)}


def broker():
    return AlpacaBroker(trading=FakeTrading(), data=FakeData())


def test_account_and_positions():
    b = broker()
    assert b.get_cash() == 4200.50                       # cash without margin
    pos = b.get_positions()
    assert list(pos) == ["SPY"]                          # no shorts, no crypto
    assert pos["SPY"].qty == 10 and pos["SPY"].avg_cost == 500.0
    assert b.get_price("SPY") == 510.25                  # from the position, no extra request
    assert b.data.calls == []
    assert b.get_price("QQQ") == 123.45
    assert str(b.data.calls[0].feed.value).lower() == "iex"


def test_orders():
    b = broker()
    r = b.market_order("SPY", "BUY", 3)
    assert r.status == "submitted" and r.broker_id == "abc-123"
    req = b.trading.orders[0]
    assert req.qty == 3 and str(req.side.value) == "buy" and str(req.time_in_force.value) == "day"
    assert req.client_order_id.startswith("autotrader-")
    bad = b.market_order("BAD", "SELL", 1)
    assert bad.status == "rejected" and "buying power" in bad.raw["error"]


def test_missing_keys(monkeypatch):
    monkeypatch.delenv("ALPACA_API_KEY", raising=False)
    monkeypatch.delenv("ALPACA_SECRET_KEY", raising=False)
    with pytest.raises(RuntimeError, match="ALPACA_API_KEY"):
        AlpacaBroker()


def test_paper_vs_live_gates(monkeypatch):
    cfg = _merge(DEFAULTS, {"broker": "alpaca"})
    assert orders_allowed(cfg) and not live_orders_enabled(cfg)      # paper: may send, not live
    live = _merge(cfg, {"alpaca": {"paper": False}})
    assert not orders_allowed(live)                                   # live account, switches off: dry-run
    live["live_trading"] = True
    monkeypatch.setenv("AUTOTRADER_LIVE", "yes")
    assert orders_allowed(live) and live_orders_enabled(live)
