import subprocess
import sys
import time

import pytest

from autotrader.brokers import registry
from autotrader.cli import main


class FakeRun:
    def __init__(self, code=0, out="Successfully installed x"):
        self.code, self.out, self.calls = code, out, []

    def __call__(self, cmd, **kw):
        self.calls.append(cmd)
        return subprocess.CompletedProcess(cmd, self.code, self.out, "")


def test_pip_command_uses_fixed_packages_and_this_python():
    cmd = registry.pip_command(["robinhood", "alpaca"])
    assert cmd[:4] == [sys.executable, "-m", "pip", "install"]
    assert cmd[-3:] == ["robin_stocks>=3.0", "pyotp>=2.8", "alpaca-py>=0.30"]
    assert "--upgrade" in registry.pip_command(["webull"], upgrade=True)
    with pytest.raises(ValueError):
        registry.pip_command(["paper"])
    with pytest.raises(ValueError):
        registry.pip_command(["evil; rm -rf /"])


def test_every_real_broker_has_packages():
    assert set(registry.PACKAGES) == set(registry.BROKERS) - {"paper"}
    assert set(registry.MODULES) == set(registry.PACKAGES)


def test_install_libraries_reports_failure_and_pep668_hint():
    ok, out = registry.install_libraries(["alpaca"], runner=FakeRun())
    assert ok and "Successfully" in out
    ok, out = registry.install_libraries(["alpaca"], runner=FakeRun(1, "error: externally-managed-environment"))
    assert not ok and "virtual environment" in out

    def boom(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, 1)
    assert registry.install_libraries(["alpaca"], runner=boom, timeout=60)[0] is False


def test_library_installed(monkeypatch):
    monkeypatch.setitem(registry.MODULES, "alpaca", ["json"])
    assert registry.library_installed("alpaca")
    monkeypatch.setitem(registry.MODULES, "alpaca", ["no_such_module_xyz"])
    assert not registry.library_installed("alpaca")
    assert registry.readiness("alpaca", {"state_dir": ".", "alpaca": {}})[0]["hint"].count("install-broker alpaca")


def test_cli_install_broker(monkeypatch, capsys, tmp_path):
    calls = []
    monkeypatch.setattr(registry, "install_libraries",
                        lambda names, upgrade=False, stream=False, **k: (calls.append((names, upgrade)) or (True, "")))
    monkeypatch.setattr(registry, "library_installed", lambda b: b == "public")
    cfgp = tmp_path / "c.yaml"
    cfgp.write_text(f"state_dir: {tmp_path}/s\nlog_dir: {tmp_path}/l\n")
    assert main(["-c", str(cfgp), "install-broker"]) == 0
    out = capsys.readouterr().out
    assert "alpaca" in out and "not installed" in out and calls == []
    assert main(["-c", str(cfgp), "install-broker", "alpaca", "public"]) == 0
    assert calls == [(["alpaca"], False)]
    assert "already installed" in capsys.readouterr().out
    assert main(["-c", str(cfgp), "install-broker", "--all", "--upgrade"]) == 0
    assert calls[-1] == (list(registry.PACKAGES), True)
    assert main(["-c", str(cfgp), "install-broker", "paper"]) == 2


def test_build_broker_explains_missing_library(monkeypatch, tmp_path):
    from autotrader.brokers import build_broker
    monkeypatch.setitem(registry.MODULES, "webull", ["no_such_module_xyz"])
    with pytest.raises(RuntimeError, match="install-broker webull"):
        build_broker({"broker": "webull", "state_dir": str(tmp_path), "webull": {}})


def test_web_install_endpoint(monkeypatch, tmp_path):
    pytest.importorskip("fastapi")
    from tests.test_web import H, client as _client  # noqa: F401
    fixture = _client.__wrapped__(tmp_path)
    c = next(fixture)
    try:
        state = {"installed": False}
        monkeypatch.setattr(registry, "library_installed", lambda b: b == "alpaca" and state["installed"])

        def fake_install(names, **k):
            time.sleep(0.2)
            state["installed"] = True
            return True, "Successfully installed alpaca-py"
        monkeypatch.setattr(registry, "install_libraries", fake_install)

        b = {x["id"]: x for x in c.get("/api/brokers", headers=H).json()["brokers"]}
        assert b["alpaca"]["installable"] and not b["paper"]["installable"]
        assert c.post("/api/brokers/alpaca/install").status_code == 401
        assert c.post("/api/brokers/paper/install", headers=H).status_code == 400
        assert c.post("/api/brokers/nope/install", headers=H).status_code == 404
        r = c.post("/api/brokers/alpaca/install", headers=H).json()
        assert {x["id"]: x for x in r["brokers"]}["alpaca"]["install"]["state"] == "running"
        assert c.post("/api/brokers/webull/install", headers=H).status_code == 409
        for _ in range(50):
            a = {x["id"]: x for x in c.get("/api/brokers", headers=H).json()["brokers"]}["alpaca"]
            if a["install"]["state"] != "running":
                break
            time.sleep(0.05)
        assert a["install"]["state"] == "done" and not a["installable"]

        monkeypatch.setenv("AUTOTRADER_ALLOW_INSTALL", "no")
        assert c.post("/api/brokers/webull/install", headers=H).status_code == 403
    finally:
        next(fixture, None)
