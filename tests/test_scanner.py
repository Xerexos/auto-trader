import json
from datetime import datetime

import numpy as np
import pandas as pd
import pytest

from autotrader import scanner as S
from autotrader.strategies import build_strategy


def bars(path, start="2020-01-01"):
    idx = pd.bdate_range(start, periods=len(path))
    p = np.asarray(path, float)
    return pd.DataFrame({"Open": p, "High": p * 1.01, "Low": p * 0.99, "Close": p, "Volume": 1e6}, index=idx)


class Always:
    warmup = 0
    fill = "next_open"

    def target(self, b):
        return pd.Series(1.0, index=b.index)


def hist(n=400):
    return {"UP": bars(np.linspace(50, 150, n)), "FLAT": bars(np.full(n, 100.0)),
            "DOWN": bars(np.linspace(150, 50, n)), "SLOW": bars(np.linspace(100, 120, n))}


def test_scan_ranks_held_signals_by_momentum():
    r = S.scan(hist(), build_strategy({"name": "trend_filter", "trend_ma": 50}), lookback=126,
               equity=1000, max_position_pct=0.9)
    order = [x["symbol"] for x in r]
    assert order[:2] == ["UP", "SLOW"]
    assert {x["symbol"]: x["signal"] for x in r}["DOWN"] == 0
    assert all("affordable" in x for x in r)
    assert S.pick(r, 5) == ["UP", "SLOW"]  # only symbols the strategy holds


def test_pick_affordable_only():
    r = S.scan({"BIG": bars(np.linspace(500, 900, 300)), "SMALL": bars(np.linspace(20, 30, 300))},
               Always(), lookback=126, equity=1000, max_position_pct=0.5)
    assert S.pick(r, 2) == ["BIG", "SMALL"]
    assert S.pick(r, 2, affordable_only=True) == ["SMALL"]


def test_short_history_reported():
    r = S.scan({"NEW": bars(np.linspace(10, 20, 50))}, Always(), lookback=126)
    assert "error" in r[0]


def test_rotation_backtest_holds_the_leader():
    res = S.backtest_rotation(hist(), Always(), top_n=1, lookback=60, initial=10_000)
    m = res["metrics"]
    assert m["total_return_pct"] > 0
    assert {tuple(p["picks"]) for p in res["picks"]} == {(), ("UP",)}  # empty until momentum has data
    assert {t.symbol for t in res["trades"] if t.side == "BUY"} == {"UP"}


def test_rotation_uses_only_past_data():
    h = hist()
    full = S.backtest_rotation(h, Always(), top_n=2, lookback=60)["equity"]
    cut = {s: b.iloc[:300] for s, b in h.items()}
    part = S.backtest_rotation(cut, Always(), top_n=2, lookback=60)["equity"]
    pd.testing.assert_series_equal(full.iloc[:299], part.iloc[:299], check_names=False)


def test_universes():
    assert len(S.ETFS) == len(set(S.ETFS)) and len(S.LARGE_CAPS) == len(set(S.LARGE_CAPS))
    with pytest.raises(ValueError):
        S.universe_symbols({"scanner": {"universe": "custom", "custom": []}})
    assert S.universe_symbols({"scanner": {"universe": "custom", "custom": ["aapl"]}}) == ["AAPL"]


# ---------------------------------------------------------------- engine rotation
def test_engine_rotation(tmp_path):
    from autotrader.brokers.paper import PaperBroker
    from autotrader.config import DEFAULTS, _merge
    from autotrader.engine import Engine
    from autotrader.risk import RiskManager

    h = hist()
    cfg = _merge(DEFAULTS, {"state_dir": str(tmp_path / "s"), "log_dir": str(tmp_path / "l"),
                            "kill_switch_file": str(tmp_path / "KILL"), "symbols": ["SPY"],
                            "scanner": {"auto_rotate": True, "top_n": 2},
                            "risk": {"max_position_pct": 0.9, "stop_loss_pct": 0.5}})
    prices = {s: float(b["Close"].iloc[-1]) for s, b in h.items()}
    prices["SPY"] = 400.0
    broker = PaperBroker(tmp_path / "acct.json", price_fn=lambda s: prices[s], starting_cash=10_000)
    broker.state["positions"]["SPY"] = {"qty": 5, "avg_cost": 400.0}  # user's own holding
    eng = Engine(cfg, broker, Always(), RiskManager(cfg["risk"], cfg["state_dir"], cfg["kill_switch_file"]),
                 history_fn=lambda s: h[s], send_orders=True)
    picks = {"m": ["UP", "SLOW"]}
    eng.picks_fn = lambda equity: picks["m"]
    eng.now_fn = lambda: datetime(2026, 12, 9, 11, 0)
    eng.run_cycle()
    pos = broker.get_positions()
    assert set(pos) == {"SPY", "UP", "SLOW"}
    # size capped at exposure / top_n (0.9 / 2 = 45% each)
    eq = broker.get_cash() + sum(p.qty * prices[s] for s, p in pos.items())
    assert pos["UP"].qty * prices["UP"] <= 0.45 * eq + prices["UP"]
    rot = json.loads((tmp_path / "s" / "rotation.json").read_text())
    assert rot["month"] == "2026-12" and sorted(rot["held"]) == ["SLOW", "UP"]

    # same month: picks are not recomputed
    picks["m"] = ["FLAT"]
    eng.run_cycle()
    assert set(broker.get_positions()) == {"SPY", "UP", "SLOW"}

    # next month: SLOW rotates out, FLAT comes in, the user's SPY is never touched
    picks["m"] = ["UP", "FLAT"]
    eng.now_fn = lambda: datetime(2027, 1, 4, 11, 0)
    eng.run_cycle()
    pos = broker.get_positions()
    assert set(pos) == {"SPY", "UP", "FLAT"} and pos["SPY"].qty == 5
    rows = (tmp_path / "l" / "trades.csv").read_text()
    assert "rotated_out" in rows


def test_scanner_api(tmp_path):
    pytest.importorskip("fastapi")
    from tests.test_web import H, client as _client
    gen = _client.__wrapped__(tmp_path)
    c = next(gen)
    try:
        state = tmp_path / "state"
        state.mkdir(exist_ok=True)
        (state / "settings.json").write_text(json.dumps({"scanner": {"custom": ["AAA", "BBB"]}}))
        info = c.get("/api/scanner", headers=H).json()
        assert info["settings"]["auto_rotate"] is False and {u["id"] for u in info["universes"]} >= {"etfs", "custom"}
        r = c.post("/api/scanner/scan", json={"universe": "custom", "lookback_days": 63}, headers=H)
        assert r.status_code == 200, r.text
        rows = r.json()["rows"]
        assert {x["symbol"] for x in rows} == {"AAA", "BBB"} and all(x["in_list"] for x in rows)
        assert c.post("/api/scanner/scan", json={"universe": "nope"}, headers=H).status_code == 400
        b = c.post("/api/scanner/backtest", json={"universe": "custom", "top_n": 1, "lookback_days": 63,
                                                   "start": "2020-06-01"}, headers=H)
        assert b.status_code == 200, b.text
        assert b.json()["metrics"]["trades"] >= 1 and b.json()["survivorship_warning"]
        s = c.put("/api/scanner/settings", json={"auto_rotate": True, "universe": "custom", "top_n": 2}, headers=H)
        assert s.status_code == 200 and s.json()["settings"]["auto_rotate"] is True
        assert c.post("/api/bot/run-once", headers=H).status_code == 200
        rot = c.get("/api/scanner", headers=H).json()["rotation"]
        assert rot and set(rot["picks"]) <= {"AAA", "BBB"}
        assert c.put("/api/scanner/settings", json={"universe": "bogus"}, headers=H).status_code == 400
    finally:
        next(gen, None)
