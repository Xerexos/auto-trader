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
