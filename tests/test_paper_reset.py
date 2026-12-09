import json

import pytest

from autotrader.brokers.paper import PaperBroker, reset_paper_account
from autotrader.cli import main
from autotrader.config import load_config


def _cfg(tmp_path):
    p = tmp_path / "config.yaml"
    p.write_text(f"state_dir: {tmp_path}/state\nlog_dir: {tmp_path}/logs\n")
    return p


def test_existing_account_ignores_new_starting_cash_until_reset(tmp_path):
    f = tmp_path / "acct.json"
    b = PaperBroker(f, price_fn=lambda s: 100.0, starting_cash=100_000)
    b.market_order("SPY", "BUY", 10)
    assert PaperBroker(f, price_fn=lambda s: 100.0, starting_cash=1000).get_cash() < 100_000 - 900
    b.reset(1000)
    b2 = PaperBroker(f, price_fn=lambda s: 100.0)
    assert b2.get_cash() == 1000 and b2.get_positions() == {}


def test_reset_saves_starting_cash_and_clears_old_state(tmp_path):
    cfg = load_config(_cfg(tmp_path))
    state = tmp_path / "state"
    state.mkdir()
    for f in ("risk_day.json", "stopped.json", "targets.json"):
        (state / f).write_text("{}")
    (state / "settings.json").write_text(json.dumps({"symbols": ["QQQ"]}))
    assert reset_paper_account(cfg, 1000) == 1000
    assert not any((state / f).exists() for f in ("risk_day.json", "stopped.json", "targets.json"))
    cfg2 = load_config(_cfg(tmp_path))
    assert cfg2["paper"]["starting_cash"] == 1000 and cfg2["symbols"] == ["QQQ"]
    assert json.loads((state / "paper_account.json").read_text())["cash"] == 1000
    with pytest.raises(ValueError):
        reset_paper_account(cfg, 5)


def test_cli_reset_paper(tmp_path, capsys):
    c = _cfg(tmp_path)
    assert main(["-c", str(c), "reset-paper", "--cash", "2500"]) == 0
    assert "$2,500.00" in capsys.readouterr().out
    assert main(["-c", str(c), "reset-paper", "--cash", "1"]) == 2


def test_web_reset(tmp_path):
    pytest.importorskip("fastapi")
    from tests.test_web import H, client as _client
    gen = _client.__wrapped__(tmp_path)
    c = next(gen)
    try:
        assert c.get("/api/status", headers=H).json()["equity"] == 100000
        assert c.post("/api/paper/reset", json={"starting_cash": 1000}).status_code == 401
        assert c.post("/api/paper/reset", json={"starting_cash": 50}, headers=H).status_code == 400
        r = c.post("/api/paper/reset", json={"starting_cash": 1000}, headers=H)
        assert r.status_code == 200, r.text
        assert c.get("/api/status?fresh=true", headers=H).json()["equity"] == 1000
        assert c.get("/api/settings", headers=H).json()["readonly"]["paper_starting_cash"] == 1000
        # the normal settings save can't change it without a reset
        c.put("/api/settings", json={"paper": {"starting_cash": 5}}, headers=H)
        assert c.get("/api/settings", headers=H).json()["readonly"]["paper_starting_cash"] == 1000
        assert c.post("/api/bot/start", headers=H).status_code == 200
        assert c.post("/api/paper/reset", json={"starting_cash": 2000}, headers=H).status_code == 409
    finally:
        next(gen, None)
