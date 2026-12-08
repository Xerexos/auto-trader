"""Command-line interface: python -m autotrader <command>"""
from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from autotrader.config import live_orders_enabled, load_config, orders_allowed


def _setup_logging(cfg: dict) -> None:
    Path(cfg["log_dir"]).mkdir(parents=True, exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        handlers=[logging.StreamHandler(sys.stdout),
                                  logging.FileHandler(Path(cfg["log_dir"]) / "autotrader.log")])


def cmd_backtest(cfg: dict, args) -> int:
    from autotrader.backtest import run_backtest
    from autotrader.data import get_history
    from autotrader.strategies import build_strategy

    symbols = [s.upper() for s in args.symbols] if args.symbols else cfg["symbols"]
    start = args.start or cfg["backtest"]["start"]
    end = args.end or cfg["backtest"]["end"]
    histories = {}
    for s in symbols:
        try:
            histories[s] = get_history(s, cfg["data"], start=start, end=end)
        except Exception as e:
            print(f"  ! skipping {s}: {e}")
    if not histories:
        print("No data loaded.")
        return 1
    res = run_backtest(histories, build_strategy(cfg["strategy"]), cfg)

    def show(title: str, m: dict) -> None:
        print(f"\n{title}")
        for k, v in m.items():
            print(f"  {k:<18} {v}")

    print(f"Strategy: {cfg['strategy']} | sleeve per symbol: {res['sleeve_weight']:.0%} of capital")
    show("STRATEGY (portfolio)", res["portfolio"])
    show("BUY & HOLD (same symbols/sizes)", res["buy_and_hold"])
    print("\nPer symbol:")
    for s, m in res["per_symbol"].items():
        print(f"  {s:<6} return {m['total_return_pct']:>8}%  maxDD {m['max_drawdown_pct']:>7}%  "
              f"trades {m['trades']:>4}  win {m['win_rate_pct']}%")
    if args.out:
        out = Path(args.out)
        out.mkdir(parents=True, exist_ok=True)
        res["equity"].to_csv(out / "equity.csv", header=["equity"])
        with (out / "trades.csv").open("w") as f:
            f.write("date,symbol,side,qty,price,reason\n")
            for t in res["trades"]:
                f.write(f"{t.date.date()},{t.symbol},{t.side},{t.qty},{t.price:.4f},{t.reason}\n")
        print(f"\nWrote {out/'equity.csv'} and {out/'trades.csv'}")
    print("\nPast performance does not guarantee future results.")
    return 0


def _build_engine(cfg: dict):
    from autotrader.brokers import build_broker
    from autotrader.data import get_history
    from autotrader.engine import Engine
    from autotrader.risk import RiskManager
    from autotrader.strategies import build_strategy

    broker = build_broker(cfg)
    send = orders_allowed(cfg)
    risk = RiskManager(cfg["risk"], cfg["state_dir"], cfg["kill_switch_file"])
    return Engine(cfg, broker, build_strategy(cfg["strategy"]), risk,
                  history_fn=lambda s: get_history(s, cfg["data"]), send_orders=send,
                  live=live_orders_enabled(cfg))


def _banner(cfg: dict) -> None:
    log = logging.getLogger("autotrader")
    b = cfg["broker"]
    if b == "paper":
        log.info("Broker: built-in PAPER simulator (no real money).")
    elif b == "webull" and cfg["webull"].get("paper", True):
        log.info("Broker: Webull PAPER account (no real money).")
    elif live_orders_enabled(cfg):
        log.warning("Broker: %s -- LIVE TRADING WITH REAL MONEY IS ENABLED.", b)
    else:
        log.info("Broker: %s -- DRY-RUN (orders are logged, not sent). Set live_trading: true "
                 "and AUTOTRADER_LIVE=yes to trade for real.", b)


def cmd_run(cfg: dict, args) -> int:
    _setup_logging(cfg)
    _banner(cfg)
    engine = _build_engine(cfg)
    if args.once:
        engine.run_cycle()
    else:
        try:
            engine.run_forever()
        except KeyboardInterrupt:
            logging.getLogger("autotrader").info("Stopped by user.")
    return 0


def cmd_status(cfg: dict, args) -> int:
    from autotrader.brokers import build_broker

    broker = build_broker(cfg)
    cash = broker.get_cash()
    total = cash
    print(f"Broker: {broker.name}")
    print(f"Cash:   ${cash:,.2f}")
    for s, p in broker.get_positions().items():
        px = broker.get_price(s)
        val = p.qty * px
        total += val
        pnl = (px / p.avg_cost - 1) * 100 if p.avg_cost else 0
        print(f"  {s:<6} {p.qty:>8g} sh  avg ${p.avg_cost:,.2f}  now ${px:,.2f}  value ${val:,.2f}  {pnl:+.1f}%")
    print(f"Equity: ${total:,.2f}")
    print(f"Kill switch: {'ON' if Path(cfg['kill_switch_file']).exists() else 'off'}")
    return 0


def cmd_kill(cfg: dict, args) -> int:
    Path(cfg["kill_switch_file"]).write_text("Trading halted. Delete this file or run `resume`.\n")
    print("Kill switch ON: the bot will place no orders until you run `python -m autotrader resume`.")
    return 0


def cmd_resume(cfg: dict, args) -> int:
    Path(cfg["kill_switch_file"]).unlink(missing_ok=True)
    print("Kill switch off.")
    return 0


def cmd_schwab_login(cfg: dict, args) -> int:
    from autotrader.brokers.schwab import interactive_login
    interactive_login(cfg["state_dir"])
    return 0


def cmd_robinhood_login(cfg: dict, args) -> int:
    from autotrader.brokers.robinhood import RobinhoodBroker
    RobinhoodBroker(cfg["state_dir"])  # prompts for a verification code if Robinhood asks
    print("Logged in to Robinhood; session saved under", cfg["state_dir"])
    return 0


def cmd_webull_login(cfg: dict, args) -> int:
    from autotrader.brokers.webull import interactive_login
    interactive_login(cfg["state_dir"], paper=cfg["webull"].get("paper", True))
    return 0


def cmd_serve(cfg: dict, args) -> int:
    import uvicorn

    from autotrader.web.server import create_app, get_token

    _setup_logging(cfg)
    _banner(cfg)
    token = get_token(cfg["state_dir"])
    app = create_app(args.config, token=token, extra_origins=args.allow_origin)
    if args.start_bot:
        app.state.bot.start()
    shown = "localhost" if args.host in ("127.0.0.1", "localhost") else "<this computer's IP address>"
    print("\n" + "=" * 64)
    print(f"  auto-trader dashboard:  http://{shown}:{args.port}")
    print(f"  access token:           {token}")
    print("  (set AUTOTRADER_WEB_TOKEN in .env to choose your own)")
    if args.host not in ("127.0.0.1", "localhost"):
        print("  Reachable from other devices on your network. Use a strong token,")
        print("  and don't expose this port to the internet without HTTPS (see README).")
    print("=" * 64 + "\n")
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="autotrader", description="Automated stock trading bot")
    p.add_argument("-c", "--config", default="config.yaml")
    sub = p.add_subparsers(dest="cmd", required=True)

    b = sub.add_parser("backtest", help="test the strategy on historical data")
    b.add_argument("--start")
    b.add_argument("--end")
    b.add_argument("--symbols", nargs="+")
    b.add_argument("--out", help="folder to write equity.csv and trades.csv")
    b.set_defaults(fn=cmd_backtest)

    r = sub.add_parser("run", help="run the trading loop")
    r.add_argument("--once", action="store_true", help="run a single cycle and exit")
    r.set_defaults(fn=cmd_run)

    sub.add_parser("status", help="show cash, positions and equity").set_defaults(fn=cmd_status)
    sub.add_parser("kill", help="turn on the kill switch (stop all orders)").set_defaults(fn=cmd_kill)
    sub.add_parser("resume", help="turn off the kill switch").set_defaults(fn=cmd_resume)
    sub.add_parser("schwab-login", help="log in to Schwab (needed every 7 days)").set_defaults(fn=cmd_schwab_login)
    sub.add_parser("robinhood-login", help="log in to Robinhood once (saves a session)").set_defaults(fn=cmd_robinhood_login)
    sub.add_parser("webull-login", help="one-time Webull login (MFA)").set_defaults(fn=cmd_webull_login)

    w = sub.add_parser("serve", help="start the web dashboard / API for the browser and Android app")
    w.add_argument("--host", default="127.0.0.1", help="0.0.0.0 to allow your phone on the same network")
    w.add_argument("--port", type=int, default=8000)
    w.add_argument("--start-bot", action="store_true", help="start the trading loop immediately")
    w.add_argument("--allow-origin", action="append", default=[], help="extra CORS origin (repeatable)")
    w.set_defaults(fn=cmd_serve)

    args = p.parse_args(argv)
    cfg = load_config(args.config)
    return args.fn(cfg, args)
