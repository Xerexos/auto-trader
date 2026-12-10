"""Web API + dashboard for auto-trader.

Run:  python -m autotrader serve            (http://127.0.0.1:8000, this computer only)
      python -m autotrader serve --host 0.0.0.0   (reachable from your phone on the same Wi-Fi)

Every /api route except /api/health needs the access token
(Authorization: Bearer <token>). The token comes from AUTOTRADER_WEB_TOKEN or is
generated on first start and saved to state/web_token.txt.
"""
from __future__ import annotations

import csv
import hmac
import json
import logging
import math
import os
import secrets
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from autotrader.config import filter_editable, live_orders_enabled, load_config, orders_allowed

log = logging.getLogger("autotrader")
STATIC = Path(__file__).parent / "static"

# Origins used by the Android (Capacitor) app's WebView.
APP_ORIGINS = ["https://localhost", "http://localhost", "capacitor://localhost"]


def get_token(state_dir: str | Path) -> str:
    env = os.getenv("AUTOTRADER_WEB_TOKEN")
    if env:
        return env
    path = Path(state_dir) / "web_token.txt"
    if path.exists():
        return path.read_text().strip()
    path.parent.mkdir(parents=True, exist_ok=True)
    tok = secrets.token_urlsafe(18)
    path.write_text(tok)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return tok


class MemoryLog(logging.Handler):
    """Keeps the last N log lines for the Logs screen."""

    def __init__(self, n: int = 500):
        super().__init__()
        self.lines: deque[str] = deque(maxlen=n)
        self.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S"))

    def emit(self, record):
        self.lines.append(self.format(record))


class Bot:
    """Runs the trading engine in a background thread."""

    def __init__(self, config_path: str):
        self.config_path = config_path
        self.lock = threading.RLock()
        self.thread: threading.Thread | None = None
        self.stop_event = threading.Event()
        self.engine = None
        self.last_cycle: str | None = None
        self.last_error: str | None = None
        self.next_cycle: float | None = None

    def cfg(self) -> dict:
        return load_config(self.config_path)

    def _engine(self):
        from autotrader.cli import _build_engine
        if self.engine is None:
            self.engine = _build_engine(self.cfg())
        return self.engine

    def reload(self) -> None:
        """Rebuild the engine so new settings take effect."""
        with self.lock:
            self.engine = None

    @property
    def running(self) -> bool:
        return self.thread is not None and self.thread.is_alive()

    def run_once(self) -> None:
        with self.lock:
            eng = self._engine()
            try:
                eng.run_cycle()
                self.last_error = None
            except Exception as e:
                self.last_error = str(e)
                log.exception("Cycle failed")
                raise
            finally:
                self.last_cycle = datetime.now().isoformat(timespec="seconds")

    def _loop(self) -> None:
        from autotrader.engine import market_open
        log.info("Bot started.")
        while not self.stop_event.is_set():
            cfg = self.cfg()
            if not cfg["loop"].get("market_hours_only", True) or market_open():
                try:
                    self.run_once()
                except Exception:
                    pass
            else:
                log.info("Market closed; waiting.")
            wait = float(cfg["loop"]["interval_minutes"]) * 60
            self.next_cycle = time.time() + wait
            self.stop_event.wait(wait)
        self.next_cycle = None
        log.info("Bot stopped.")

    def start(self) -> None:
        if self.running:
            return
        self.stop_event.clear()
        self.thread = threading.Thread(target=self._loop, name="autotrader-bot", daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=5)


class ScanRequest(BaseModel):
    universe: str = "etfs"
    lookback_days: int = Field(252, ge=21, le=504)
    fresh: bool = False


class RotationBacktestRequest(BaseModel):
    universe: str = "etfs"
    top_n: int = Field(5, ge=1, le=20)
    lookback_days: int = Field(252, ge=21, le=504)
    start: str = "2021-01-01"


class ScannerSettings(BaseModel):
    auto_rotate: bool | None = None
    universe: str | None = None
    top_n: int | None = Field(None, ge=1, le=20)
    lookback_days: int | None = Field(None, ge=21, le=504)


class PaperResetRequest(BaseModel):
    starting_cash: float = Field(gt=0)


class SwitchBrokerRequest(BaseModel):
    broker: str
    confirm: str | None = None


class BacktestRequest(BaseModel):
    symbols: list[str] | None = None
    start: str | None = None
    end: str | None = None
    strategy: str | None = None
    params: dict | None = None
    decay_guard_days: int | None = Field(None, ge=0, le=1260)  # override the saved decay guard (0 = off)
    fast: int | None = Field(None, ge=1)     # kept for older app versions
    slow: int | None = Field(None, ge=2)


class OptimizeRequest(BaseModel):
    strategy: str
    symbols: list[str] | None = None
    start: str | None = None
    end: str | None = None
    trials: int = Field(100, ge=5, le=500)
    objective: str = "calmar"
    train_frac: float = Field(0.7, ge=0.3, le=0.9)


def _num(x):
    return None if x is None or (isinstance(x, float) and (math.isnan(x) or math.isinf(x))) else x


def mode_of(cfg: dict) -> str:
    if live_orders_enabled(cfg):
        return "LIVE"
    if orders_allowed(cfg):
        return "PAPER"
    return "DRY-RUN"


def create_app(config_path: str = "config.yaml", token: str | None = None,
               extra_origins: list[str] | None = None) -> FastAPI:
    cfg0 = load_config(config_path)
    token = token or get_token(cfg0["state_dir"])
    bot = Bot(config_path)
    mem = MemoryLog()
    logging.getLogger("autotrader").addHandler(mem)
    logging.getLogger("autotrader").setLevel(logging.INFO)

    app = FastAPI(title="auto-trader", docs_url=None, redoc_url=None)
    app.state.bot = bot
    app.state.token = token
    app.add_middleware(CORSMiddleware, allow_origins=APP_ORIGINS + (extra_origins or []),
                       allow_methods=["GET", "POST", "PUT"], allow_headers=["Authorization", "Content-Type"])

    def auth(request: Request) -> None:
        h = request.headers.get("authorization", "")
        given = h[7:] if h.lower().startswith("bearer ") else ""
        if not given or not hmac.compare_digest(given.encode(), token.encode()):
            raise HTTPException(401, "Invalid or missing access token")

    A = [Depends(auth)]
    status_cache: dict = {"t": 0.0, "data": None}

    @app.get("/api/health")
    def health():
        return {"ok": True, "app": "auto-trader"}

    @app.get("/api/status", dependencies=A)
    def status(fresh: bool = False):
        if not fresh and status_cache["data"] and time.time() - status_cache["t"] < 10:
            data = dict(status_cache["data"])
        else:
            data = _status()
            status_cache.update(t=time.time(), data=data)
        data.update(bot_running=bot.running, last_cycle=bot.last_cycle, last_error=bot.last_error,
                    next_cycle=datetime.fromtimestamp(bot.next_cycle).isoformat(timespec="seconds")
                    if bot.next_cycle else None,
                    kill_switch=Path(bot.cfg()["kill_switch_file"]).exists())
        return data

    def _status() -> dict:
        from autotrader.engine import market_open
        cfg = bot.cfg()
        out = {"broker": cfg["broker"], "mode": mode_of(cfg), "symbols": cfg["symbols"], "broker_notice": None,
               "strategy": cfg["strategy"], "market_open": market_open(), "positions": [],
               "cash": None, "equity": None, "broker_error": None}
        if cfg["broker"] == "schwab":
            from autotrader.brokers.schwab import REFRESH_TOKEN_DAYS, login_age_days
            age = login_age_days(cfg["state_dir"])
            if age is not None and age >= REFRESH_TOKEN_DAYS - 2:
                left = max(0.0, REFRESH_TOKEN_DAYS - age)
                out["broker_notice"] = (f"Your Schwab login expires in {left:.1f} days. "
                                        "Run `python -m autotrader schwab-login` on the server.")
        try:
            with bot.lock:
                broker = bot._engine().broker
                if hasattr(broker, "clear_price_cache"):
                    broker.clear_price_cache()
                cash = broker.get_cash()
                equity = cash
                for s, p in broker.get_positions().items():
                    px = broker.get_price(s)
                    val = p.qty * px
                    equity += val
                    out["positions"].append({
                        "symbol": s, "qty": p.qty, "avg_cost": round(p.avg_cost, 4), "price": round(px, 4),
                        "value": round(val, 2),
                        "pnl": round((px - p.avg_cost) * p.qty, 2) if p.avg_cost else None,
                        "pnl_pct": round((px / p.avg_cost - 1) * 100, 2) if p.avg_cost else None})
            out["cash"], out["equity"] = round(cash, 2), round(equity, 2)
            day_file = Path(cfg["state_dir"]) / "risk_day.json"
            if day_file.exists():
                day = json.loads(day_file.read_text())
                out["day"] = day
                if day.get("start_equity"):
                    out["day_pnl"] = round(equity - day["start_equity"], 2)
        except Exception as e:
            out["broker_error"] = str(e)
        return out

    @app.get("/api/trades", dependencies=A)
    def trades(limit: int = 200):
        path = Path(bot.cfg()["log_dir"]) / "trades.csv"
        if not path.exists():
            return {"trades": []}
        with path.open() as f:
            rows = list(csv.DictReader(f))
        return {"trades": list(reversed(rows))[:limit]}

    @app.get("/api/logs", dependencies=A)
    def logs(lines: int = 200):
        return {"lines": list(mem.lines)[-lines:]}

    @app.post("/api/bot/start", dependencies=A)
    def bot_start():
        bot.start()
        return {"bot_running": True}

    @app.post("/api/bot/stop", dependencies=A)
    def bot_stop():
        bot.stop()
        return {"bot_running": bot.running}

    @app.post("/api/bot/run-once", dependencies=A)
    def bot_run_once():
        try:
            bot.run_once()
        except Exception as e:
            raise HTTPException(500, f"Cycle failed: {e}")
        status_cache["t"] = 0
        return {"ok": True, "last_cycle": bot.last_cycle}

    @app.post("/api/kill", dependencies=A)
    def kill():
        Path(bot.cfg()["kill_switch_file"]).write_text("Trading halted from the app.\n")
        log.warning("Kill switch turned ON from the app.")
        return {"kill_switch": True}

    @app.post("/api/resume", dependencies=A)
    def resume():
        Path(bot.cfg()["kill_switch_file"]).unlink(missing_ok=True)
        log.info("Kill switch turned off from the app.")
        return {"kill_switch": False}

    @app.get("/api/settings", dependencies=A)
    def get_settings():
        cfg = bot.cfg()
        return {"editable": filter_editable(cfg),
                "readonly": {"broker": cfg["broker"], "mode": mode_of(cfg),
                             "live_trading": cfg["live_trading"],
                             "webull_paper": cfg["webull"].get("paper", True),
                             "alpaca_paper": cfg["alpaca"].get("paper", True),
                             "paper_starting_cash": cfg["paper"]["starting_cash"]}}

    @app.put("/api/settings", dependencies=A)
    def put_settings(body: dict):
        clean = filter_editable(body)
        clean.pop("paper", None)  # changed only through /api/paper/reset, which restarts the account
        if "symbols" in clean:
            syms = [str(s).strip().upper() for s in clean["symbols"] if str(s).strip()]
            if not syms or not all(s.replace(".", "").replace("-", "").isalnum() and len(s) <= 10 for s in syms):
                raise HTTPException(400, "Symbols must be ticker symbols like AAPL, BRK.B")
            clean["symbols"] = syms
        if "strategy" in clean:
            from autotrader.config import _merge as _m
            from autotrader.strategies import build_strategy
            try:
                build_strategy(_m(bot.cfg()["strategy"], clean["strategy"]))
            except (ValueError, TypeError) as e:
                raise HTTPException(400, str(e))
        for k, v in clean.get("risk", {}).items():
            if not isinstance(v, (int, float)) or v < 0:
                raise HTTPException(400, f"{k} must be a non-negative number")
            if k.endswith("_pct") and v > 1:
                raise HTTPException(400, f"{k} is a fraction (0.05 = 5%)")
        path = Path(bot.cfg()["state_dir"]) / "settings.json"
        existing = json.loads(path.read_text()) if path.exists() else {}
        from autotrader.config import _merge
        merged = _merge(existing, clean)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(merged, indent=2))
        bot.reload()
        status_cache["t"] = 0
        log.info("Settings updated from the app: %s", clean)
        return get_settings()

    # ------------------------------------------------------------ brokers
    # One pip install at a time, run in the background so the phone app doesn't time out.
    installs: dict[str, dict] = {}
    install_lock = threading.Lock()

    def _install_worker(bid: str) -> None:
        from autotrader.brokers.registry import install_libraries
        ok, out = install_libraries([bid])
        tail = "\n".join(out.splitlines()[-15:])
        with install_lock:
            installs[bid] = {"state": "done" if ok else "failed", "output": tail, "finished": time.time()}
        (log.info if ok else log.warning)("Installing the %s library from the app %s.", bid,
                                          "succeeded" if ok else "failed")

    def _broker_list() -> dict:
        from autotrader.brokers.registry import BROKERS, PACKAGES, library_installed, readiness
        cfg = bot.cfg()
        items = []
        for bid, info in BROKERS.items():
            checks = readiness(bid, cfg)
            with install_lock:
                inst = dict(installs.get(bid) or {})
            items.append({"id": bid, **info, "current": bid == cfg["broker"],
                          "mode": mode_of({**cfg, "broker": bid}),
                          "ready": all(c["ok"] for c in checks), "checks": checks,
                          "packages": PACKAGES.get(bid, []),
                          "installable": bid in PACKAGES and not library_installed(bid),
                          "install": inst or None})
        return {"current": cfg["broker"], "bot_running": bot.running, "brokers": items,
                "live_switch": {"config_live_trading": bool(cfg["live_trading"]),
                                "env_live": os.getenv("AUTOTRADER_LIVE", "").lower() == "yes"}}

    def _first_problem(bid: str) -> str | None:
        from autotrader.brokers.registry import readiness
        for c in readiness(bid, bot.cfg()):
            if not c["ok"]:
                return f"{c['label']}: {c['hint']}"
        return None

    @app.get("/api/brokers", dependencies=A)
    def brokers():
        return _broker_list()

    @app.post("/api/brokers/{bid}/install", dependencies=A)
    def install_broker(bid: str):
        """pip-installs the broker's library. Only the fixed package list in the registry is ever used."""
        from autotrader.brokers.registry import PACKAGES, library_installed
        if bid not in PACKAGES:
            raise HTTPException(404 if bid != "paper" else 400,
                                "The paper simulator is built in." if bid == "paper" else "Unknown broker")
        if os.getenv("AUTOTRADER_ALLOW_INSTALL", "yes").lower() in ("no", "0", "false"):
            raise HTTPException(403, f"Installing from the app is turned off. Run "
                                     f"`python -m autotrader install-broker {bid}` on the server.")
        if library_installed(bid):
            return _broker_list()
        with install_lock:
            if any(v.get("state") == "running" for v in installs.values()):
                raise HTTPException(409, "Another install is still running. Try again when it finishes.")
            installs[bid] = {"state": "running", "output": "", "started": time.time()}
        log.info("Installing the %s library from the app: %s", bid, " ".join(PACKAGES[bid]))
        threading.Thread(target=_install_worker, args=(bid,), daemon=True, name=f"install-{bid}").start()
        return _broker_list()

    @app.post("/api/brokers/{bid}/test", dependencies=A)
    def test_broker(bid: str):
        """Read-only connection check: reads cash and positions, never places orders."""
        from autotrader.brokers import build_broker
        from autotrader.config import BROKER_NAMES
        if bid not in BROKER_NAMES:
            raise HTTPException(404, "Unknown broker")
        problem = _first_problem(bid)
        if problem:
            raise HTTPException(400, problem)
        try:
            with bot.lock:
                b = build_broker({**bot.cfg(), "broker": bid})
                cash = b.get_cash()
                positions = b.get_positions()
        except Exception as e:
            log.warning("Connection test for %s failed: %s", bid, e)
            raise HTTPException(502, f"Couldn't connect: {e}")
        log.info("Connection test for %s OK (%d positions).", bid, len(positions))
        return {"ok": True, "broker": bid, "cash": round(cash, 2), "positions": len(positions),
                "symbols": sorted(positions)[:20]}

    # ------------------------------------------------------------ scanner
    scan_cache: dict = {}

    def _scan_histories(universe: str, start: str):
        from autotrader import scanner
        cfg = bot.cfg()
        try:
            syms = scanner.universe_symbols(cfg, universe)
        except ValueError as e:
            raise HTTPException(400, str(e))
        key = (universe, tuple(syms), start, datetime.now().strftime("%Y-%m-%d %H"))
        if key not in scan_cache:
            scan_cache.clear()
            scan_cache[key] = scanner.load_histories(syms, cfg["data"], start=start)
        return scan_cache[key]

    @app.get("/api/scanner", dependencies=A)
    def scanner_info():
        from autotrader import scanner
        cfg = bot.cfg()
        rot_path = Path(cfg["state_dir"]) / "rotation.json"
        rot = json.loads(rot_path.read_text()) if rot_path.exists() else None
        return {"settings": scanner.scanner_cfg(cfg), "rotation": rot, "strategy": cfg["strategy"]["name"],
                "universes": [{"id": k, "label": v["label"]} for k, v in scanner.UNIVERSES.items()]}

    @app.post("/api/scanner/scan", dependencies=A)
    def run_scan(req: ScanRequest):
        from autotrader import scanner
        from autotrader.strategies import build_strategy, history_days
        cfg = bot.cfg()
        strategy = build_strategy(cfg["strategy"])
        days = int((max(history_days(strategy), req.lookback_days + 60)) * 1.5)
        start = (datetime.now() - pd_timedelta(days)).date().isoformat()
        if req.fresh:
            scan_cache.clear()
        hist, skipped = _scan_histories(req.universe, start)
        try:
            equity = status().get("equity")  # account value, to flag stocks too pricey for one share
        except Exception:
            equity = None
        equity = equity or float(cfg["paper"]["starting_cash"])
        rows = scanner.scan(hist, strategy, req.lookback_days, 0, equity, float(cfg["risk"]["max_position_pct"]))
        held = set(cfg["symbols"])
        for r in rows:
            r["in_list"] = r["symbol"] in held
        return {"rows": rows, "skipped": skipped, "strategy": cfg["strategy"]["name"],
                "lookback_days": req.lookback_days, "equity_used": round(equity, 2)}

    @app.post("/api/scanner/backtest", dependencies=A)
    def rotation_backtest(req: RotationBacktestRequest):
        from autotrader import scanner
        from autotrader.backtest import metrics
        from autotrader.strategies import build_strategy
        cfg = bot.cfg()
        strategy = build_strategy(cfg["strategy"])
        try:
            first = datetime.fromisoformat(req.start)
        except ValueError:
            raise HTTPException(400, "start must be a date like 2021-01-01")
        warm = int((max(strategy.warmup, req.lookback_days) + 30) * 1.5)
        start = (first - pd_timedelta(warm)).date().isoformat()
        hist, skipped = _scan_histories(req.universe, start)
        if not hist:
            raise HTTPException(502, "Couldn't download prices for that list.")
        initial = float(cfg["paper"]["starting_cash"])
        res = scanner.backtest_rotation(hist, strategy, req.top_n, req.lookback_days, initial=initial,
                                        slippage=float(cfg["backtest"]["slippage_pct"]), start=req.start)
        bench = None
        if "SPY" in hist:
            spy = hist["SPY"]["Close"]
        else:
            try:
                from autotrader.data import get_history
                spy = get_history("SPY", cfg["data"], start=start)["Close"]
            except Exception:
                spy = None
        if spy is not None:
            spy = spy[spy.index >= res["equity"].index[0]]
            bench = metrics(spy / spy.iloc[0] * initial)
        eq = res["equity"]
        step = max(1, len(eq) // 300)
        curve = [{"d": d.date().isoformat(), "v": round(float(v), 2)} for d, v in eq.iloc[::step].items()]
        return {"metrics": res["metrics"], "spy": bench, "picks": res["picks"][-12:], "curve": curve,
                "skipped": skipped, "strategy": cfg["strategy"]["name"],
                "survivorship_warning": req.universe != "etfs"}

    @app.put("/api/scanner/settings", dependencies=A)
    def save_scanner(req: ScannerSettings):
        from autotrader import scanner
        upd = {k: v for k, v in req.model_dump().items() if v is not None}
        if "universe" in upd and upd["universe"] not in scanner.UNIVERSES:
            raise HTTPException(400, "Unknown list")
        cfg = bot.cfg()
        if upd.get("auto_rotate"):
            try:
                scanner.universe_symbols({**cfg, "scanner": {**scanner.scanner_cfg(cfg), **upd}})
            except ValueError as e:
                raise HTTPException(400, str(e))
        path = Path(cfg["state_dir"]) / "settings.json"
        saved = json.loads(path.read_text()) if path.exists() else {}
        saved.setdefault("scanner", {}).update(upd)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(saved, indent=2))
        if "auto_rotate" in upd or "universe" in upd or "top_n" in upd or "lookback_days" in upd:
            (Path(cfg["state_dir"]) / "rotation.json").exists() and _reset_rotation_picks(Path(cfg["state_dir"]))
        bot.reload()
        log.warning("Scanner settings changed from the app: %s", upd)
        return scanner_info()

    @app.post("/api/paper/reset", dependencies=A)
    def reset_paper(req: PaperResetRequest):
        from autotrader.brokers.paper import reset_paper_account
        if bot.running:
            raise HTTPException(409, "Stop the bot before resetting the paper account.")
        with bot.lock:
            try:
                cash = reset_paper_account(bot.cfg(), req.starting_cash)
            except ValueError as e:
                raise HTTPException(400, str(e))
            bot.reload()
        status_cache["t"] = 0
        log.warning("Paper account reset from the app with $%s.", f"{cash:,.2f}")
        return {"ok": True, "starting_cash": cash}

    @app.post("/api/broker", dependencies=A)
    def switch_broker(req: SwitchBrokerRequest):
        from autotrader.config import BROKER_NAMES
        bid = req.broker
        if bid not in BROKER_NAMES:
            raise HTTPException(400, "Unknown broker")
        cfg = bot.cfg()
        if bid == cfg["broker"]:
            return _broker_list()
        if bot.running:
            raise HTTPException(409, "Stop the bot before switching brokers.")
        problem = _first_problem(bid)
        if problem:
            raise HTTPException(400, problem)
        target_mode = mode_of({**cfg, "broker": bid})
        if target_mode == "LIVE" and (req.confirm or "").strip().lower() != bid:
            raise HTTPException(400, f"{bid} would trade REAL money. Type '{bid}' to confirm.")
        state = Path(cfg["state_dir"])
        path = state / "settings.json"
        saved = json.loads(path.read_text()) if path.exists() else {}
        saved["broker"] = bid
        state.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(saved, indent=2))
        # Daily-loss baseline and stop-loss re-entry blocks belong to the old account
        for f in ("risk_day.json", "stopped.json", "targets.json"):
            (state / f).unlink(missing_ok=True)
        bot.reload()
        status_cache["t"] = 0
        log.warning("Broker switched from %s to %s from the app (mode: %s).", cfg["broker"], bid, target_mode)
        return _broker_list()

    def _load(symbols, start, end):
        from autotrader.data import get_history
        cfg = bot.cfg()
        symbols = [s.upper() for s in (symbols or cfg["symbols"])][:20]
        histories, skipped = {}, {}
        for s in symbols:
            try:
                histories[s] = get_history(s, cfg["data"], start=start or cfg["backtest"]["start"],
                                           end=end or cfg["backtest"]["end"])
            except Exception as e:
                skipped[s] = str(e)
        if not histories:
            raise HTTPException(400, f"No price data loaded: {skipped}")
        return histories, skipped

    def _downsample(series_by_key: dict, n: int = 400) -> list[dict]:
        import pandas as pd
        df = pd.concat(series_by_key, axis=1).ffill()
        step = max(1, len(df) // n)
        idx = list(range(0, len(df), step))
        if idx[-1] != len(df) - 1:
            idx.append(len(df) - 1)
        out = []
        for i in idx:
            row = {"date": df.index[i].date().isoformat()}
            for k in df.columns:
                v = df.iloc[i][k]
                row[k] = None if pd.isna(v) else round(float(v), 2)
            out.append(row)
        return out

    @app.get("/api/strategies", dependencies=A)
    def strategies():
        from autotrader.optimize import OBJECTIVES
        from autotrader.strategies import catalog
        return {"strategies": catalog(), "objectives": OBJECTIVES, "current": bot.cfg()["strategy"]}

    @app.post("/api/backtest/compare", dependencies=A)
    def backtest_compare(req: BacktestRequest):
        from autotrader.optimize import compare
        histories, skipped = _load(req.symbols, req.start, req.end)
        cfg = bot.cfg()
        if req.decay_guard_days is not None:
            cfg["strategy"] = {**cfg["strategy"], "decay_guard_days": req.decay_guard_days}
        try:
            c = compare(histories, cfg)
        except ValueError as e:
            raise HTTPException(400, str(e))
        curves = {**c["curves"], "buy_and_hold": c["bh_curve"]}
        return {"results": c["results"], "buy_and_hold": c["buy_and_hold"], "skipped": skipped,
                "equity": _downsample(curves)}

    jobs: dict[str, dict] = {}

    @app.post("/api/optimize", dependencies=A)
    def optimize_start(req: OptimizeRequest):
        from autotrader.optimize import OBJECTIVES, optimize
        from autotrader.strategies import REGISTRY
        if req.strategy not in REGISTRY:
            raise HTTPException(400, "Unknown strategy")
        if req.objective not in OBJECTIVES:
            raise HTTPException(400, "Unknown objective")
        if any(j["status"] == "running" for j in jobs.values()):
            raise HTTPException(409, "An optimization is already running.")
        histories, skipped = _load(req.symbols, req.start, req.end)
        job_id = secrets.token_hex(6)
        job = {"id": job_id, "status": "running", "done": 0, "total": req.trials, "best": None,
               "result": None, "error": None, "skipped": skipped}
        jobs.clear()
        jobs[job_id] = job

        def progress(done, total, best):
            job.update(done=done, total=total, best=best)

        def run():
            try:
                job["result"] = optimize(histories, bot.cfg(), req.strategy, trials=req.trials,
                                         objective=req.objective, train_frac=req.train_frac, progress=progress)
                job["status"] = "done"
                log.info("Optimization of %s finished: %s", req.strategy, job["result"]["best_params"])
            except Exception as e:
                job.update(status="error", error=str(e))
                log.exception("Optimization failed")

        threading.Thread(target=run, name="optimize", daemon=True).start()
        return {"job_id": job_id}

    @app.get("/api/optimize/{job_id}", dependencies=A)
    def optimize_status(job_id: str):
        if job_id not in jobs:
            raise HTTPException(404, "No such optimization")
        return jobs[job_id]

    # ------------------------------------------------------------ smart money
    smart_cache: dict[tuple, tuple[float, dict]] = {}
    smart_job: dict = {"status": "idle", "message": "", "progress": None, "error": None}

    def _sm_cached(key, ttl, fn):
        hit = smart_cache.get(key)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
        val = fn()
        smart_cache[key] = (time.time(), val)
        return val

    def _sm_ua_ok() -> bool:
        from autotrader.smartmoney.http import DEFAULT_UA, user_agent
        return user_agent(bot.cfg()) != DEFAULT_UA

    @app.get("/api/smart/symbol/{symbol}", dependencies=A)
    def smart_symbol(symbol: str, top: int = 0, fresh: bool = False):
        from autotrader.smartmoney.report import symbol_report
        sym = symbol.strip().upper()
        if not sym or len(sym) > 10 or not all(c.isalnum() or c in ".-" for c in sym):
            raise HTTPException(400, "Enter a stock symbol like AAPL.")
        top = max(10, min(top or bot.cfg().get("smart_money", {}).get("top_institutions", 200), 300))
        if fresh:
            smart_cache.pop(("sym", sym, top), None)
        try:
            return _sm_cached(("sym", sym, top), 900, lambda: symbol_report(bot.cfg(), sym, top))
        except Exception as e:
            log.exception("Smart money report failed")
            raise HTTPException(502, f"Couldn't build the report: {e}")

    @app.get("/api/smart/institutions", dependencies=A)
    def smart_institutions():
        from autotrader.smartmoney.institutions import processed
        from autotrader.smartmoney.report import cache_dir
        return {"quarters": processed(cache_dir(bot.cfg())), "job": smart_job, "user_agent_set": _sm_ua_ok(),
                "top_institutions": bot.cfg().get("smart_money", {}).get("top_institutions", 200)}

    # ------------------------------------------------------------ Congress trades
    congress_job = {"status": "idle", "message": "", "progress": None, "error": None}

    @app.get("/api/congress", dependencies=A)
    def congress_trades(name: str = "", ticker: str = "", side: str = "", days: int = 0, limit: int = 100):
        from autotrader.smartmoney import congress
        from autotrader.smartmoney.report import cache_dir
        if side not in ("", "buy", "sell", "exchange"):
            raise HTTPException(400, "side must be buy, sell or exchange")
        rows, stats = congress.load(cache_dir(bot.cfg()))
        found = congress.search(rows, name=name[:60], ticker=ticker[:10], side=side,
                                days=days or None, limit=max(1, min(limit, 500)))
        return {"trades": found, "total_trades": len(rows), "job": congress_job,
                "asset_types": congress.ASSET_TYPES,
                "stats": {"filings": stats["filings"], "read": stats["read"], "missing": stats["missing"],
                          "paper": stats["paper"][:30], "paper_count": len(stats["paper"]),
                          "unparsed": stats["unparsed"][:30], "updated": stats["updated"]}}

    @app.get("/api/congress/members", dependencies=A)
    def congress_members():
        from autotrader.smartmoney import congress
        from autotrader.smartmoney.report import cache_dir
        rows, _ = congress.load(cache_dir(bot.cfg()))
        return {"members": congress.members(rows)}

    @app.post("/api/congress/refresh", dependencies=A)
    def congress_refresh():
        from autotrader.smartmoney import congress
        from autotrader.smartmoney.http import Http
        from autotrader.smartmoney.report import cache_dir
        if congress_job["status"] == "running":
            raise HTTPException(409, "A download is already running.")
        congress_job.update(status="running", message="Downloading the House trade lists…", progress=None, error=None)

        def run():
            try:
                ht = congress.HouseTrades(cache_dir(bot.cfg()), Http(timeout=60))
                res = ht.refresh(congress.default_years(),
                                 progress=lambda d, n: congress_job.update(
                                     message=f"Reading trade reports: {d} of {n}", progress=d / n if n else 1))
                smart_cache.clear()
                congress_job.update(status="done", progress=1.0,
                                    message=f"Up to date: {res['filings']} reports"
                                            + (f", {len(res['errors'])} couldn't be downloaded" if res["errors"] else "") + ".")
                log.info("Congress trades refreshed: %s", res)
            except Exception as e:
                congress_job.update(status="error", error=str(e), message="")
                log.exception("Congress refresh failed")

        threading.Thread(target=run, name="congress-refresh", daemon=True).start()
        return {"job": congress_job}

    @app.post("/api/smart/institutions/refresh", dependencies=A)
    def smart_refresh():
        from autotrader.smartmoney import institutions
        from autotrader.smartmoney.http import Http, user_agent
        from autotrader.smartmoney.report import cache_dir
        if smart_job["status"] == "running":
            raise HTTPException(409, "A download is already running.")
        if not _sm_ua_ok():
            raise HTTPException(400, "The SEC requires a contact name and email for downloads. Set "
                                     "SEC_USER_AGENT=\"Your Name you@example.com\" in .env, then restart the server.")
        smart_job.update(status="running", message="Starting…", progress=None, error=None)

        def say(msg, frac=None):
            smart_job.update(message=msg, progress=frac)

        def run():
            try:
                institutions.refresh(Http(user_agent(bot.cfg()), timeout=120), cache_dir(bot.cfg()), progress=say)
                smart_cache.clear()
                smart_job.update(status="done", message="Institutional data is up to date.", progress=1.0)
                log.info("13F institutional data refreshed")
            except Exception as e:
                smart_job.update(status="error", error=str(e), message="")
                log.exception("13F refresh failed")

        threading.Thread(target=run, name="13f-refresh", daemon=True).start()
        return smart_job

    @app.get("/api/smart/market", dependencies=A)
    def smart_market(top: int = 0):
        from autotrader.smartmoney.institutions import processed
        from autotrader.smartmoney.report import cache_dir, market_report
        top = max(10, min(top or bot.cfg().get("smart_money", {}).get("top_institutions", 200), 300))
        key = ("mkt", top, tuple(m["processed"] for m in processed(cache_dir(bot.cfg()))))
        return _sm_cached(key, 3600, lambda: market_report(bot.cfg(), top))

    @app.post("/api/backtest", dependencies=A)
    def backtest(req: BacktestRequest):
        from autotrader.backtest import run_backtest
        from autotrader.data import get_history
        from autotrader.strategies import build_strategy

        cfg = bot.cfg()
        strat_cfg = dict(cfg["strategy"])
        if req.strategy:
            strat_cfg["name"] = req.strategy
        strat_cfg.update(req.params or {})
        if req.fast:
            strat_cfg["fast"] = req.fast
        if req.slow:
            strat_cfg["slow"] = req.slow
        if req.decay_guard_days is not None:
            strat_cfg["decay_guard_days"] = req.decay_guard_days
        try:
            strategy = build_strategy(strat_cfg)
        except (ValueError, TypeError) as e:
            raise HTTPException(400, str(e))
        histories, skipped = _load(req.symbols, req.start, req.end)
        res = run_backtest(histories, strategy, cfg)
        eq = res["equity"]
        step = max(1, len(eq) // 400)
        idx = list(range(0, len(eq), step))
        if idx[-1] != len(eq) - 1:
            idx.append(len(eq) - 1)
        bh = _buy_hold_curve(histories, cfg, res["sleeve_weight"])
        return {
            "strategy": {"name": strategy.name, "label": strategy.label, **strategy.params()}, "skipped": skipped,
            "portfolio": res["portfolio"], "buy_and_hold": res["buy_and_hold"],
            "per_symbol": res["per_symbol"],
            "equity": [{"date": eq.index[i].date().isoformat(), "value": round(float(eq.iloc[i]), 2),
                        "bh": _num(round(float(bh.iloc[i]), 2))} for i in idx],
            "trades": [{"date": t.date.date().isoformat(), "symbol": t.symbol, "side": t.side,
                        "qty": t.qty, "price": round(t.price, 2), "reason": t.reason}
                       for t in res["trades"][-300:]][::-1],
        }

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    app.mount("/", StaticFiles(directory=STATIC), name="static")
    return app


def pd_timedelta(days: int):
    from datetime import timedelta
    return timedelta(days=int(days))


def _reset_rotation_picks(state: Path) -> None:
    """New scanner settings: pick again on the next cycle, but remember what rotation holds."""
    p = state / "rotation.json"
    r = json.loads(p.read_text())
    r["month"] = None
    p.write_text(json.dumps(r, indent=2))


def _buy_hold_curve(histories, cfg, weight):
    import pandas as pd
    initial = float(cfg["paper"]["starting_cash"])
    n = len(histories)
    curves = pd.concat([(b["Close"] / b["Close"].iloc[0]) * initial * weight for b in histories.values()],
                       axis=1).ffill().bfill().sum(axis=1)
    return curves + initial * (1 - weight * n)
