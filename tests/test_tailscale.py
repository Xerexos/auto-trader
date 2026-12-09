import json
import subprocess

import pytest

from autotrader.web import tailscale


def fake_run(responses, calls):
    def run(cmd, capture_output=True, text=True, timeout=None):
        calls.append(cmd[1:])
        key = " ".join(cmd[1:3])
        rc, out, err = responses.get(key, (0, "", ""))
        return subprocess.CompletedProcess(cmd, rc, out, err)
    return run


STATUS = json.dumps({"BackendState": "Running", "CertDomains": ["my-pc.tail1234.ts.net"],
                     "Self": {"DNSName": "my-pc.tail1234.ts.net.", "TailscaleIPs": ["100.101.102.103", "fd7a::1"]}})


def test_https_mode(monkeypatch):
    calls = []
    monkeypatch.setattr(tailscale, "find_cli", lambda: "tailscale")
    monkeypatch.setattr(subprocess, "run", fake_run({"status --json": (0, STATUS, "")}, calls))
    ts = tailscale.setup(8000)
    assert ts == {"host": "127.0.0.1", "url": "https://my-pc.tail1234.ts.net", "mode": "https",
                  "cli": "tailscale", "note": None}
    assert ["serve", "--bg", "--https=443", "http://127.0.0.1:8000"] in calls


def test_falls_back_to_tailscale_ip(monkeypatch):
    calls = []
    monkeypatch.setattr(tailscale, "find_cli", lambda: "tailscale")
    monkeypatch.setattr(subprocess, "run", fake_run({
        "status --json": (0, STATUS, ""),
        "serve --bg": (1, "", "Serve is not enabled on your tailnet."),
    }, calls))
    ts = tailscale.setup(8123)
    assert ts["mode"] == "ip" and ts["host"] == "100.101.102.103"
    assert ts["url"] == "http://100.101.102.103:8123"
    assert "HTTPS" in ts["note"]


def test_falls_back_when_https_certificates_are_off(monkeypatch):
    calls = []
    no_certs = json.dumps({**json.loads(STATUS), "CertDomains": None})
    monkeypatch.setattr(tailscale, "find_cli", lambda: "tailscale")
    monkeypatch.setattr(subprocess, "run", fake_run({"status --json": (0, no_certs, "")}, calls))
    ts = tailscale.setup(8000)
    assert ts["mode"] == "ip" and ts["url"] == "http://100.101.102.103:8000"
    assert "HTTPS Certificates are off" in ts["note"]
    assert not any(c[0] == "serve" for c in calls)  # never publishes an https address that can't work


def test_not_logged_in(monkeypatch):
    monkeypatch.setattr(tailscale, "find_cli", lambda: "tailscale")
    monkeypatch.setattr(subprocess, "run", fake_run(
        {"status --json": (1, json.dumps({"BackendState": "NeedsLogin"}), "")}, []))
    with pytest.raises(tailscale.TailscaleError, match="isn't connected"):
        tailscale.setup(8000)


def test_not_installed(monkeypatch):
    monkeypatch.setattr(tailscale, "find_cli", lambda: None)
    with pytest.raises(tailscale.TailscaleError, match="isn't installed"):
        tailscale.setup(8000)
