import numpy as np
import pandas as pd
import pytest
import yaml

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from autotrader.web.server import create_app  # noqa: E402

TOKEN = "test-token-123"
H = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def client(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    idx = pd.bdate_range("2020-01-01", periods=300)
    path = np.concatenate([np.linspace(100, 80, 60), np.linspace(80, 160, 240)])
    for s in ["AAA", "BBB"]:
        pd.DataFrame({"Open": path, "High": path * 1.01, "Low": path * 0.99, "Close": path, "Volume": 1e6},
                     index=idx).rename_axis("Date").to_csv(data / f"{s}.csv")
    cfg = {"symbols": ["AAA", "BBB"], "data": {"source": "csv", "csv_dir": str(data), "lookback_days": 100000},
           "strategy": {"name": "sma_crossover", "fast": 5, "slow": 20},
           "loop": {"interval_minutes": 15, "market_hours_only": False},
           "backtest": {"start": "2019-01-01"},
           "state_dir": str(tmp_path / "state"), "log_dir": str(tmp_path / "logs"),
           "kill_switch_file": str(tmp_path / "KILL")}
    cpath = tmp_path / "config.yaml"
    cpath.write_text(yaml.safe_dump(cfg))
    app = create_app(str(cpath), token=TOKEN)
    with TestClient(app) as c:
        yield c
    app.state.bot.stop()


def test_auth_required(client):
    assert client.get("/api/health").status_code == 200
    assert client.get("/api/status").status_code == 401
    assert client.get("/api/status", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/api/status", headers=H).status_code == 200


def test_dashboard_served(client):
    r = client.get("/")
    assert r.status_code == 200 and "auto-trader" in r.text
    assert client.get("/manifest.webmanifest").status_code == 200


def test_status_run_once_and_trades(client):
    s = client.get("/api/status", headers=H).json()
    assert s["broker"] == "paper" and s["mode"] == "PAPER" and s["equity"] == 100000
    assert client.post("/api/bot/run-once", headers=H).status_code == 200
    s = client.get("/api/status?fresh=true", headers=H).json()
    assert {p["symbol"] for p in s["positions"]} == {"AAA", "BBB"}
    t = client.get("/api/trades", headers=H).json()["trades"]
    assert len(t) == 2 and t[0]["mode"] == "PAPER"
    assert any("BUY" in line for line in client.get("/api/logs", headers=H).json()["lines"])


def test_kill_switch_blocks_orders(client):
    client.post("/api/kill", headers=H)
    assert client.get("/api/status", headers=H).json()["kill_switch"] is True
    client.post("/api/bot/run-once", headers=H)
    assert client.get("/api/trades", headers=H).json()["trades"] == []
    client.post("/api/resume", headers=H)
    assert client.get("/api/status", headers=H).json()["kill_switch"] is False


def test_settings_update_and_validation(client):
    r = client.put("/api/settings", headers=H, json={"symbols": ["aaa"], "risk": {"stop_loss_pct": 0.1},
                                                     "broker": "robinhood", "live_trading": True})
    assert r.status_code == 200
    body = r.json()
    assert body["editable"]["symbols"] == ["AAA"]
    assert body["editable"]["risk"]["stop_loss_pct"] == 0.1
    assert body["readonly"]["broker"] == "paper"          # broker cannot be changed from the app
    assert body["readonly"]["live_trading"] is False      # nor live trading
    assert client.put("/api/settings", headers=H, json={"strategy": {"fast": 60}}).status_code == 400
    assert client.put("/api/settings", headers=H, json={"risk": {"stop_loss_pct": 5}}).status_code == 400
    assert client.put("/api/settings", headers=H, json={"symbols": ["<script>"]}).status_code == 400


def test_backtest(client):
    r = client.post("/api/backtest", headers=H, json={"fast": 5, "slow": 20})
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["portfolio"]["total_return_pct"] > 0
    assert len(b["equity"]) > 10 and "bh" in b["equity"][0]
    assert client.post("/api/backtest", headers=H, json={"fast": 30, "slow": 20}).status_code == 400


def test_bot_start_stop(client):
    assert client.post("/api/bot/start", headers=H).json()["bot_running"] is True
    assert client.post("/api/bot/stop", headers=H).json()["bot_running"] is False


def test_cors_for_android_app(client):
    r = client.options("/api/status", headers={"Origin": "https://localhost",
                                               "Access-Control-Request-Method": "GET",
                                               "Access-Control-Request-Headers": "authorization"})
    assert r.headers.get("access-control-allow-origin") == "https://localhost"
    r = client.options("/api/status", headers={"Origin": "https://evil.example",
                                               "Access-Control-Request-Method": "GET"})
    assert r.headers.get("access-control-allow-origin") is None


# ---------------------------------------------------------------- brokers page
def _ids(body):
    return [b["id"] for b in body["brokers"]]


def test_broker_list(client, monkeypatch):
    monkeypatch.delenv("PUBLIC_API_SECRET", raising=False)
    b = client.get("/api/brokers", headers=H).json()
    assert _ids(b) == ["paper", "alpaca", "public", "schwab", "robinhood", "webull"]
    by = {x["id"]: x for x in b["brokers"]}
    assert b["current"] == "paper" and by["paper"]["current"] and by["paper"]["ready"]
    assert by["paper"]["mode"] == "PAPER" and by["public"]["mode"] == "DRY-RUN"
    pub = {c["label"]: c for c in by["public"]["checks"]}
    assert not pub["Credentials in .env"]["ok"] and "PUBLIC_API_SECRET" in pub["Credentials in .env"]["hint"]
    assert client.get("/api/brokers").status_code == 401


def test_broker_list_never_leaks_secrets(client, monkeypatch):
    monkeypatch.setenv("PUBLIC_API_SECRET", "super-secret-value-123")
    assert "super-secret-value-123" not in client.get("/api/brokers", headers=H).text


def test_switch_refuses_unready_and_unknown(client, monkeypatch):
    monkeypatch.delenv("PUBLIC_API_SECRET", raising=False)
    r = client.post("/api/broker", headers=H, json={"broker": "public"})
    assert r.status_code == 400 and "PUBLIC_API_SECRET" in r.json()["detail"]
    assert client.post("/api/broker", headers=H, json={"broker": "etrade"}).status_code == 400
    assert client.get("/api/brokers", headers=H).json()["current"] == "paper"


def _make_public_ready(monkeypatch):
    pytest.importorskip("public_api_sdk")
    monkeypatch.setenv("PUBLIC_API_SECRET", "x")


def test_switch_requires_stopped_bot(client, monkeypatch):
    _make_public_ready(monkeypatch)
    client.post("/api/bot/start", headers=H)
    r = client.post("/api/broker", headers=H, json={"broker": "public"})
    assert r.status_code == 409
    client.post("/api/bot/stop", headers=H)


def test_switch_to_dry_run_broker_persists_and_resets_day(client, monkeypatch, tmp_path):
    _make_public_ready(monkeypatch)
    client.post("/api/bot/run-once", headers=H)            # creates risk_day.json for the paper account
    state = tmp_path / "state"
    assert (state / "risk_day.json").exists()
    r = client.post("/api/broker", headers=H, json={"broker": "public"})
    assert r.status_code == 200 and r.json()["current"] == "public"
    assert not (state / "risk_day.json").exists()
    s = client.get("/api/settings", headers=H).json()["readonly"]
    assert s["broker"] == "public" and s["mode"] == "DRY-RUN"
    # PUT /api/settings still cannot change the broker
    client.put("/api/settings", headers=H, json={"broker": "paper", "symbols": ["AAA"]})
    assert client.get("/api/brokers", headers=H).json()["current"] == "public"
    # and back to paper
    assert client.post("/api/broker", headers=H, json={"broker": "paper"}).json()["current"] == "paper"


def test_switch_to_live_broker_needs_typed_confirmation(client, monkeypatch, tmp_path):
    _make_public_ready(monkeypatch)
    import yaml as _y
    cpath = tmp_path / "config.yaml"
    cfg = _y.safe_load(cpath.read_text()); cfg["live_trading"] = True
    cpath.write_text(_y.safe_dump(cfg))
    monkeypatch.setenv("AUTOTRADER_LIVE", "yes")
    by = {x["id"]: x for x in client.get("/api/brokers", headers=H).json()["brokers"]}
    assert by["public"]["mode"] == "LIVE" and by["webull"]["mode"] == "PAPER"
    r = client.post("/api/broker", headers=H, json={"broker": "public"})
    assert r.status_code == 400 and "REAL money" in r.json()["detail"]
    r = client.post("/api/broker", headers=H, json={"broker": "public", "confirm": "yes"})
    assert r.status_code == 400
    r = client.post("/api/broker", headers=H, json={"broker": "public", "confirm": "Public"})
    assert r.status_code == 200 and r.json()["current"] == "public"


def test_connection_test_paper_and_unready(client, monkeypatch):
    r = client.post("/api/brokers/paper/test", headers=H)
    assert r.status_code == 200 and r.json()["cash"] == 100000
    monkeypatch.delenv("SCHWAB_APP_KEY", raising=False)
    r = client.post("/api/brokers/schwab/test", headers=H)
    assert r.status_code == 400
    assert client.post("/api/brokers/nope/test", headers=H).status_code == 404


# ---------------------------------------------------------------- strategies / compare / optimize
def test_strategies_catalog(client):
    r = client.get("/api/strategies", headers=H).json()
    assert [s["name"] for s in r["strategies"]] == ["sma_crossover", "trend_filter", "ma_ladder", "rsi_reversion", "ibs_dip", "breakout"]
    assert "sharpe" in r["objectives"]


def test_switch_strategy_in_settings(client):
    r = client.put("/api/settings", headers=H, json={"strategy": {"name": "rsi_reversion", "rsi_buy": 15}})
    assert r.status_code == 200
    st = r.json()["editable"]["strategy"]
    assert st["name"] == "rsi_reversion" and st["rsi_buy"] == 15
    bad = client.put("/api/settings", headers=H, json={"strategy": {"name": "rsi_reversion", "rsi_buy": 90}})
    assert bad.status_code == 400
    assert client.put("/api/settings", headers=H, json={"strategy": {"name": "evil"}}).json()["editable"]["strategy"]["name"] == "rsi_reversion"
    assert client.post("/api/bot/run-once", headers=H).status_code == 200


def test_backtest_with_strategy_and_compare(client):
    r = client.post("/api/backtest", headers=H, json={"strategy": "breakout", "params": {"breakout_high": 30}})
    assert r.status_code == 200 and r.json()["strategy"]["breakout_high"] == 30
    c = client.post("/api/backtest/compare", headers=H, json={}).json()
    assert len(c["results"]) == 6 and "buy_and_hold" in c["equity"][0]


def test_optimize_job(client):
    pytest.importorskip("optuna")
    import time
    r = client.post("/api/optimize", headers=H, json={"strategy": "sma_crossover", "trials": 10})
    assert r.status_code == 200
    jid = r.json()["job_id"]
    for _ in range(200):
        j = client.get(f"/api/optimize/{jid}", headers=H).json()
        if j["status"] != "running":
            break
        time.sleep(0.05)
    assert j["status"] == "done", j
    assert set(j["result"]["best_params"]) == {"fast", "slow"}
    assert client.get("/api/optimize/nope", headers=H).status_code == 404
    assert client.post("/api/optimize", headers=H, json={"strategy": "x"}).status_code == 400


def test_smart_money_endpoints(client, monkeypatch):
    monkeypatch.delenv("SEC_USER_AGENT", raising=False)
    st = client.get("/api/smart/institutions", headers=H).json()
    assert st["quarters"] == [] and st["user_agent_set"] is False and st["job"]["status"] == "idle"
    # the SEC needs a contact before bulk downloads
    assert client.post("/api/smart/institutions/refresh", headers=H).status_code == 400
    assert client.get("/api/smart/market", headers=H).json()["missing"] is True
    assert client.get("/api/smart/symbol/not a symbol!", headers=H).status_code == 400

    import autotrader.smartmoney.report as rep
    monkeypatch.setattr(rep, "symbol_report", lambda cfg, sym, top: {"symbol": sym, "top": top})
    r = client.get("/api/smart/symbol/aapl?top=50", headers=H)
    assert r.status_code == 200 and r.json() == {"symbol": "AAPL", "top": 50}
    assert client.get("/api/smart/symbol/AAPL", headers={}).status_code == 401
