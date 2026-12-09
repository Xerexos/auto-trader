"""Tailscale helpers for `python -m autotrader serve --tailscale`.

Tailscale puts your computer and your phone on a private, encrypted network (a
"tailnet"). With `--tailscale` the dashboard stays bound to this computer only
(127.0.0.1) and Tailscale publishes it to your own devices over HTTPS:

    https://<computer-name>.<your-tailnet>.ts.net

using `tailscale serve`. Nothing is opened to the public internet. If HTTPS isn't
enabled for your tailnet, it falls back to listening on this computer's Tailscale
IP address (http://100.x.y.z:8000), which only devices on your tailnet can reach.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys

CANDIDATES = [
    "/Applications/Tailscale.app/Contents/MacOS/Tailscale",  # macOS app store / standalone app
    r"C:\Program Files\Tailscale\tailscale.exe",
    r"C:\Program Files (x86)\Tailscale\tailscale.exe",
]


class TailscaleError(RuntimeError):
    pass


def find_cli() -> str | None:
    p = os.environ.get("TAILSCALE_CLI") or shutil.which("tailscale")
    if p:
        return p
    return next((c for c in CANDIDATES if os.path.exists(c)), None)


def _run(cli: str, *args: str, timeout: float = 20) -> subprocess.CompletedProcess:
    try:
        return subprocess.run([cli, *args], capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as e:
        raise TailscaleError(f"`tailscale {' '.join(args)}` timed out. It may be waiting for you to "
                             f"approve something in a browser; run it yourself once to see.") from e
    except OSError as e:
        raise TailscaleError(f"Couldn't run Tailscale: {e}") from e


def status(cli: str) -> dict:
    r = _run(cli, "status", "--json")
    try:
        st = json.loads(r.stdout or "{}")
    except ValueError:
        st = {}
    if r.returncode != 0 and not st:
        raise TailscaleError((r.stderr or r.stdout).strip() or "`tailscale status` failed.")
    state = st.get("BackendState")
    if state and state != "Running":
        raise TailscaleError(f"Tailscale isn't connected (state: {state}). Open Tailscale and log in, "
                             f"or run `tailscale up`.")
    me = st.get("Self") or {}
    return {
        "dns_name": (me.get("DNSName") or "").rstrip("."),
        "ips": me.get("TailscaleIPs") or [],
        "magic_dns": bool((st.get("CurrentTailnet") or {}).get("MagicDNSEnabled", True)),
        # Tailscale lists the names it can get HTTPS certificates for; empty when
        # "HTTPS Certificates" is off for the tailnet (then https:// can't work).
        "cert_domains": [d.rstrip(".") for d in (st.get("CertDomains") or [])],
    }


def ipv4(info: dict) -> str | None:
    return next((ip for ip in info["ips"] if "." in ip), None)


def serve_https(cli: str, port: int) -> tuple[bool, str]:
    """Publish http://127.0.0.1:<port> on this tailnet as HTTPS. Returns (ok, message)."""
    r = _run(cli, "serve", "--bg", "--https=443", f"http://127.0.0.1:{port}", timeout=30)
    out = ((r.stdout or "") + (r.stderr or "")).strip()
    if r.returncode == 0:
        return True, out
    return False, out or "tailscale serve failed"


def stop_https(cli: str) -> None:
    try:
        _run(cli, "serve", "--https=443", "off", timeout=15)
    except TailscaleError:
        pass


def setup(port: int) -> dict:
    """Work out how to publish the dashboard. Returns {host, url, mode, cli, note}."""
    cli = find_cli()
    if not cli:
        raise TailscaleError("Tailscale isn't installed (or isn't on PATH). Install it from "
                             "https://tailscale.com/download on this computer and on your phone, "
                             "log in to both with the same account, then try again. "
                             "If it's installed somewhere unusual, set TAILSCALE_CLI to its path.")
    info = status(cli)
    if not info["dns_name"]:
        ok, msg = False, "MagicDNS is off"
    elif info["dns_name"] not in info["cert_domains"]:
        ok, msg = False, "HTTPS Certificates are off for this tailnet"
    else:
        ok, msg = serve_https(cli, port)
    if ok:
        return {"host": "127.0.0.1", "url": f"https://{info['dns_name']}", "mode": "https", "cli": cli,
                "note": None}
    ip = ipv4(info)
    if not ip:
        raise TailscaleError("Couldn't find this computer's Tailscale address.")
    hint = (f"Using http:// because {msg}. To get an https:// address instead, turn on MagicDNS and "
            "HTTPS Certificates at https://login.tailscale.com/admin/dns, then restart this command. "
            "If Windows Firewall asks about Python, allow it on private networks.")
    if "serve" in msg.lower() and ("not enabled" in msg.lower() or "access" in msg.lower()):
        hint = "Tailscale said: " + msg.splitlines()[0] + "\n  " + hint
    return {"host": ip, "url": f"http://{ip}:{port}", "mode": "ip", "cli": cli, "note": hint}


if __name__ == "__main__":  # pragma: no cover - manual check
    print(json.dumps(setup(int(sys.argv[1]) if len(sys.argv) > 1 else 8000), indent=2))
