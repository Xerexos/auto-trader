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


def _load_histories(cfg: dict, args) -> dict:
    from autotrader.data import get_history

    symbols = [s.upper() for s in args.symbols] if args.symbols else cfg["symbols"]
    histories = {}
    for s in symbols:
        try:
            histories[s] = get_history(s, cfg["data"], start=args.start or cfg["backtest"]["start"],
                                       end=args.end or cfg["backtest"]["end"])
        except Exception as e:
            print(f"  ! skipping {s}: {e}")
    return histories


def _strategy_cfg(cfg: dict, args) -> dict:
    st = dict(cfg["strategy"])
    if getattr(args, "strategy", None):
        st["name"] = args.strategy
    for kv in getattr(args, "param", None) or []:
        k, _, v = kv.partition("=")
        st[k.strip()] = float(v) if "." in v else int(v)
    return st


def cmd_backtest(cfg: dict, args) -> int:
    from autotrader.backtest import run_backtest
    from autotrader.strategies import build_strategy

    histories = _load_histories(cfg, args)
    if not histories:
        print("No data loaded.")
        return 1
    if getattr(args, "decay_guard", None) is not None:
        cfg["strategy"] = {**cfg["strategy"], "decay_guard_days": args.decay_guard}
    if args.compare:
        from autotrader.optimize import compare
        c = compare(histories, cfg)
        print(f"{'Strategy':<34}{'Return':>10}{'CAGR':>9}{'Max DD':>9}{'Calmar':>8}{'Sharpe':>8}{'Trades':>8}")
        rows = [(r["label"], r["metrics"]) for r in c["results"]] + [("Buy & hold", c["buy_and_hold"])]
        for label, m in sorted(rows, key=lambda r: -(r[1].get("calmar") or -99)):
            print(f"{label:<34}{m['total_return_pct']:>9}%{m['cagr_pct']:>8}%{m['max_drawdown_pct']:>8}%"
                  f"{str(m.get('calmar')):>8}{m['sharpe']:>8}{m.get('trades', '-'):>8}")
        if cfg["strategy"].get("decay_guard_days"):
            print(f"\nDecay guard on: {cfg['strategy']['decay_guard_days']} trading days.")
        print("Sorted by Calmar ratio (annual return / worst drawdown).")
        print("\nPast performance does not guarantee future results.")
        return 0
    res = run_backtest(histories, build_strategy(_strategy_cfg(cfg, args)), cfg)

    def show(title: str, m: dict) -> None:
        print(f"\n{title}")
        for k, v in m.items():
            print(f"  {k:<18} {v}")

    st = build_strategy(_strategy_cfg(cfg, args))
    print(f"Strategy: {st.label} {st.params()} | sleeve per symbol: {res['sleeve_weight']:.0%} of capital")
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


def cmd_optimize(cfg: dict, args) -> int:
    from autotrader.optimize import optimize

    histories = _load_histories(cfg, args)
    if not histories:
        print("No data loaded.")
        return 1

    def progress(done, total, best):
        print(f"\r  searching... {done}/{total}  best training score: {best}", end="", flush=True)

    r = optimize(histories, cfg, args.strategy, trials=args.trials, objective=args.objective,
                 train_frac=args.train, progress=progress)
    print(f"\n\n{r['label']}: optimizing {r['objective_label']} with {r['trials']} trials")
    print(f"  training period: {r['train_period'][0]} .. {r['train_period'][1]}   "
          f"test period (unseen): {r['test_period'][0]} .. {r['test_period'][1]}")
    print(f"\n  default settings:   {r['default_params']}")
    print(f"  optimized settings: {r['best_params']}\n")
    print(f"  {'':<22}{'train score':>12}{'TEST score':>12}{'test return':>13}{'test max DD':>13}")
    for label, d in (("Default", r["default"]), ("Optimized", r["optimized"])):
        t = d["test"]
        print(f"  {label:<22}{str(d['train_score']):>12}{str(d['test_score']):>12}"
              f"{t.get('total_return_pct', '-'):>12}%{t.get('max_drawdown_pct', '-'):>12}%")
    bh = r["buy_and_hold_test"]
    print(f"  {'Buy & hold':<22}{'':>12}{'':>12}{bh.get('total_return_pct', '-'):>12}%{bh.get('max_drawdown_pct', '-'):>12}%")
    print()
    for w in r["warnings"]:
        print("  ! " + w)
    if r["holds_up"]:
        print("  The optimized settings held up on the unseen test period.")
        print(f"  To use them: set these under `strategy:` in config.yaml, or apply them in the dashboard.")
    return 0


def _build_engine(cfg: dict):
    from autotrader.brokers import build_broker
    from autotrader.data import get_history
    from autotrader.engine import Engine
    from autotrader.risk import RiskManager
    from autotrader.strategies import build_strategy

    broker = build_broker(cfg)
    send = orders_allowed(cfg)
    from autotrader.strategies import history_days

    risk = RiskManager(cfg["risk"], cfg["state_dir"], cfg["kill_switch_file"])
    strategy = build_strategy(cfg["strategy"])
    # load enough history for the strategy's warm-up (and the decay guard's look-back)
    need = history_days(strategy)
    if (cfg.get("scanner") or {}).get("auto_rotate"):
        from autotrader.scanner import scanner_cfg
        sc = scanner_cfg(cfg)
        need = max(need, int((sc["lookback_days"] + sc["skip_days"] + 30) * 1.5))
    data_cfg = {**cfg["data"], "lookback_days": max(int(cfg["data"].get("lookback_days", 400)), need)}
    return Engine(cfg, broker, strategy, risk,
                  history_fn=lambda s: get_history(s, data_cfg), send_orders=send,
                  live=live_orders_enabled(cfg))


def _banner(cfg: dict) -> None:
    log = logging.getLogger("autotrader")
    b = cfg["broker"]
    if b == "paper":
        log.info("Broker: built-in PAPER simulator (no real money).")
    elif b == "webull" and cfg["webull"].get("paper", True):
        log.info("Broker: Webull PAPER account (no real money).")
    elif b == "alpaca" and cfg["alpaca"].get("paper", True):
        log.info("Broker: Alpaca PAPER account (no real money).")
    elif live_orders_enabled(cfg):
        log.warning("Broker: %s -- LIVE TRADING WITH REAL MONEY IS ENABLED.", b)
    else:
        log.info("Broker: %s -- DRY-RUN (orders are logged, not sent). Set live_trading: true "
                 "and AUTOTRADER_LIVE=yes to trade for real.", b)


def _ensure_broker_library(cfg: dict, assume_yes: bool = False) -> bool:
    """If the configured broker's library is missing, offer to install it. Returns True if usable."""
    from autotrader.brokers.registry import BROKERS, PACKAGES, install_libraries, library_installed

    b = cfg["broker"]
    if b not in PACKAGES or library_installed(b):
        return True
    name = BROKERS[b]["name"]
    print(f"{name} needs {' '.join(PACKAGES[b])}, which isn't installed.")
    if not assume_yes:
        if not sys.stdin.isatty():
            print(f"Install it with: python -m autotrader install-broker {b}")
            return False
        if input("Install it now? [y/N] ").strip().lower() not in ("y", "yes"):
            return False
    ok, _ = install_libraries([b], stream=True)
    print(f"Installed {name}'s library." if ok else f"Couldn't install {name}'s library (see pip's output above).")
    return ok


def cmd_install_broker(cfg: dict, args) -> int:
    from autotrader.brokers.registry import BROKERS, PACKAGES, install_libraries, library_installed

    names = list(PACKAGES) if args.all else [n.lower() for n in args.brokers]
    if not names:
        print(f"{'Broker':<11} {'Library':<15} Packages")
        for b, pkgs in PACKAGES.items():
            mark = "installed" if library_installed(b) else "not installed"
            cur = "  (in use)" if b == cfg["broker"] else ""
            print(f"{b:<11} {mark:<15} {' '.join(pkgs)}{cur}")
        print("\nInstall one with: python -m autotrader install-broker alpaca   (or --all)")
        return 0
    bad = [n for n in names if n not in PACKAGES]
    if bad:
        hint = " (the paper simulator is built in)" if bad == ["paper"] else ""
        print(f"Unknown broker: {', '.join(bad)}{hint}. Choose from: {', '.join(PACKAGES)}.")
        return 2
    todo = names if args.upgrade else [n for n in names if not library_installed(n)]
    for n in names:
        if n not in todo:
            print(f"{BROKERS[n]['name']}: already installed (use --upgrade to update it).")
    if not todo:
        return 0
    print("Installing: " + ", ".join(p for n in todo for p in PACKAGES[n]))
    ok, _ = install_libraries(todo, upgrade=args.upgrade, stream=True)
    if ok:
        print("Done. Next: put the broker's keys in .env, then choose it on the Brokers page or in config.yaml.")
    else:
        print("pip failed; see its output above.")
    return 0 if ok else 1


def cmd_run(cfg: dict, args) -> int:
    if not _ensure_broker_library(cfg, assume_yes=args.install):
        return 1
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

    if not _ensure_broker_library(cfg):
        return 1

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


def cmd_scan(cfg: dict, args) -> int:
    from datetime import date, timedelta

    from autotrader import scanner
    from autotrader.backtest import metrics
    from autotrader.strategies import build_strategy, history_days

    sc = scanner.scanner_cfg(cfg)
    universe = args.list or sc["universe"]
    lookback = args.lookback or sc["lookback_days"]
    strategy = build_strategy(_strategy_cfg(cfg, args))
    try:
        syms = scanner.universe_symbols(cfg, universe)
    except ValueError as e:
        print(e)
        return 2
    if args.backtest:
        top_n = args.hold or sc["top_n"]
        first = date.fromisoformat(args.start)
        start = (first - timedelta(days=int((max(strategy.warmup, lookback) + 30) * 1.5))).isoformat()
        print(f"Downloading {len(syms)} symbols…")
        hist, skipped = scanner.load_histories(syms, cfg["data"], start=start)
        initial = float(cfg["paper"]["starting_cash"])
        res = scanner.backtest_rotation(hist, strategy, top_n, lookback, initial=initial,
                                        slippage=float(cfg["backtest"]["slippage_pct"]), start=args.start)
        m = res["metrics"]
        print(f"\nRotation: top {top_n} of '{universe}' by {lookback}-day momentum, filtered by {strategy.name}")
        print(f"  {m['start']} → {m['end']}: {m['cagr_pct']:+.1f}%/yr, worst drop {m['max_drawdown_pct']:.1f}%, "
              f"Calmar {m['calmar']}, {m['trades']} trades")
        spy = hist.get("SPY")
        if spy is not None:
            c = spy["Close"][spy.index >= res["equity"].index[0]]
            b = metrics(c / c.iloc[0] * initial)
            print(f"  SPY buy & hold: {b['cagr_pct']:+.1f}%/yr, worst drop {b['max_drawdown_pct']:.1f}%, Calmar {b['calmar']}")
        if universe != "etfs":
            print("  ! This list was chosen in 2026 and includes today's winners, so this backtest is too optimistic.")
        print("  Recent picks: " + " | ".join(f"{p['date'][:7]} {','.join(p['picks']) or '-'}" for p in res["picks"][-4:]))
        return 0
    start = (date.today() - timedelta(days=int(max(history_days(strategy), lookback + 60) * 1.5))).isoformat()
    print(f"Scanning {len(syms)} symbols from '{universe}' with {strategy.name}…")
    hist, skipped = scanner.load_histories(syms, cfg["data"], start=start)
    rows = scanner.scan(hist, strategy, lookback)
    print(f"\n{'#':>3} {'Symbol':<7} {'Strategy':<8} {'Momentum':>9} {'1 month':>8} {'Price':>10}")
    for r in rows[: args.top]:
        if "error" in r:
            continue
        sig = "hold" if r["signal"] >= 1 else f"{r['signal']:.0%}" if r["signal"] > 0 else "out"
        print(f"{r['rank']:>3} {r['symbol']:<7} {sig:<8} {r['momentum_pct']:>+8.1f}% {r['return_1m_pct']:>+7.1f}% "
              f"{r['price']:>10,.2f}")
    if skipped:
        print("No data: " + ", ".join(sorted(skipped)))
    return 0


def cmd_congress(cfg: dict, args) -> int:
    from autotrader.smartmoney import congress
    from autotrader.smartmoney.http import Http
    from autotrader.smartmoney.report import cache_dir

    cd = cache_dir(cfg)
    rows, stats = congress.load(cd)
    if args.refresh or not stats["read"]:
        print("Downloading House trade reports (this year and last)…")
        res = congress.HouseTrades(cd, Http(timeout=60)).refresh(
            congress.default_years(), progress=lambda d, n: print(f"  {d}/{n}", end="\r", flush=True))
        print(f"\n  {res['filings']} reports, {res['downloaded']} new" +
              (f", {len(res['errors'])} failed" if res["errors"] else ""))
        rows, stats = congress.load(cd)
    if args.members:
        ms = [m for m in congress.members(rows) if not args.name or congress._norm(args.name) in congress._norm(m["name"])]
        for m in ms:
            print(f"{m['name']:<34} {m['district']:<6} {m['trades']:>4} trades  last {m['last']}")
        return 0
    found = congress.search(rows, name=args.name or "", ticker=args.ticker or "", side=args.side or "",
                            days=args.days or None, limit=args.limit)
    if not found:
        print("No trades found. Try a longer --days, or check the spelling with --members.")
        return 0
    print(f"{'Traded':<11} {'Member':<26} {'Trade':<5} {'Ticker':<7} {'Amount':<26} Asset")
    for r in found:
        flag = "?" if r["date_suspect"] else " "
        kind = "" if r["asset_type"] == "ST" else f" [{congress.ASSET_TYPES.get(r['asset_type'], r['asset_type'])}]"
        print(f"{r['date']}{flag}{r['member'][:26]:<26} {r['type'][:5]:<5} {str(r['ticker'] or '-'):<7} "
              f"{r['amount'][:26]:<26} {r['asset'][:40]}{kind}")
    print(f"\n{len(found)} trades. Reported up to 45 days late; amounts are ranges. "
          f"{len(stats['paper'])} paper-filed reports can't be read automatically.")
    return 0


def cmd_reset_paper(cfg: dict, args) -> int:
    from autotrader.brokers.paper import reset_paper_account
    try:
        cash = reset_paper_account(cfg, args.cash)
    except ValueError as e:
        print(e)
        return 2
    print(f"Paper account reset: ${cash:,.2f} cash, no positions. (Trade log kept in {cfg['log_dir']}.)")
    print("If the dashboard server is running, restart it so it picks this up.")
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


def cmd_smart_money(cfg: dict, args) -> int:
    from autotrader.smartmoney import institutions
    from autotrader.smartmoney.http import DEFAULT_UA, Http, user_agent
    from autotrader.smartmoney.report import cache_dir, market_report, symbol_report

    if user_agent(cfg) == DEFAULT_UA:
        print("Note: set SEC_USER_AGENT=\"Your Name you@example.com\" in .env; the SEC requires a contact "
              "for downloads.\n")
    if args.refresh:
        def say(msg, frac=None):
            print("\r" + msg.ljust(70), end="", flush=True)
        institutions.refresh(Http(user_agent(cfg), timeout=120), cache_dir(cfg), progress=say)
        print()
    top = args.top or cfg["smart_money"]["top_institutions"]
    money = lambda v: "—" if v is None else f"${v / 1e9:,.2f}B" if abs(v) >= 1e9 else f"${v / 1e6:,.1f}M"  # noqa: E731
    if args.market:
        m = market_report(cfg, top)
        if not m.get("available"):
            print(m["reason"], "Run: python -m autotrader smart-money --refresh")
            return 1
        print(f"Top {top} institutions, quarter ended {m['period']} vs {m['prev_period']}:")
        for key, title in (("buys", "Biggest net buys"), ("sells", "Biggest net sells"), ("put_bets", "Biggest new put bets")):
            print(f"\n{title}:")
            for r in m[key][:10]:
                amt = r.get("flow", r.get("change"))
                print(f"  {(r.get('ticker') or '?'):6} {r['name'][:34]:34} {money(amt):>12}"
                      + (f"  ({r['buyers']} buying / {r['sellers']} selling)" if "buyers" in r else ""))
    for sym in args.symbols:
        r = symbol_report(cfg, sym, top)
        print(f"\n=== {r['symbol']}  {r['company'] or ''}   overall: {r['lean'].upper()}")
        for sig in r["signals"]:
            print(f"  [{sig['tone']}] {sig['text']}")
        if not r["signals"]:
            print("  No strong signals.")
        ins, sh, inst = r["insiders"], r["shorts"], r["institutions"]
        if ins.get("available"):
            sm = ins["summary"]
            print(f"  Insiders ({ins['days']}d): {sm['buys']} buys {money(sm['buy_value'])}, "
                  f"{sm['sells']} sales {money(sm['sell_value'])}")
        else:
            print("  Insiders:", ins.get("reason"))
        if sh.get("latest"):
            L = sh["latest"]
            print(f"  Short interest {L['date']}: {L['short_shares']:,} shares"
                  + (f" ({sh['pct_of_shares']}% of shares)" if sh.get("pct_of_shares") else "")
                  + f", {L['days_to_cover']} days to cover")
        else:
            print("  Short interest:", sh.get("reason") or "no data")
        if inst.get("available"):
            t = inst["top"]
            print(f"  Top {top} institutions ({inst['period']}): {t['holders']} hold it"
                  + (f"; {t['new']} new, {t['added']} added, {t['trimmed']} trimmed, {t['sold_out']} sold out; "
                     f"net {t['net_pct']:+.1f}%" if t.get("net_pct") is not None else ""))
        else:
            print("  Institutions:", inst.get("reason"), "" if not inst.get("missing") else
                  "Run: python -m autotrader smart-money --refresh")
    if not (args.symbols or args.market or args.refresh):
        print("Give one or more symbols, --market, or --refresh. See --help.")
        return 2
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
    ts = None
    if args.tailscale:
        from autotrader.web import tailscale
        try:
            ts = tailscale.setup(args.port)
        except tailscale.TailscaleError as e:
            print(f"\nTailscale: {e}\n")
            return 1
        args.host = ts["host"]
    print("\n" + "=" * 64)
    if ts:
        print(f"  auto-trader dashboard:  {ts['url']}")
        print("  (on your Tailscale network only: phone and computer need the Tailscale app")
        print("   logged in to the same account)")
    else:
        shown = "localhost" if args.host in ("127.0.0.1", "localhost") else "<this computer's IP address>"
        print(f"  auto-trader dashboard:  http://{shown}:{args.port}")
    print(f"  access token:           {token}")
    print("  (set AUTOTRADER_WEB_TOKEN in .env to choose your own)")
    if ts and ts["note"]:
        print("  " + ts["note"])
    elif not ts and args.host not in ("127.0.0.1", "localhost"):
        print("  Reachable from other devices on your network. Use a strong token,")
        print("  and don't expose this port to the internet. To reach it from your phone")
        print("  anywhere, use --tailscale instead (see README).")
    print("=" * 64 + "\n")
    try:
        uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    finally:
        if ts and ts["mode"] == "https" and not args.keep_tailscale_serve:
            from autotrader.web import tailscale
            tailscale.stop_https(ts["cli"])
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
    b.add_argument("--strategy", help="strategy to test (default: the one in config)")
    b.add_argument("--param", action="append", help="override a strategy setting, e.g. --param rsi_buy=15")
    b.add_argument("--compare", action="store_true", help="compare every strategy side by side")
    b.add_argument("--decay-guard", type=int, default=None, metavar="DAYS",
                   help="pause a strategy on a symbol while following it lost money over the last DAYS "
                        "trading days (504 = 2 years; 0 = off). Overrides the saved setting.")
    b.set_defaults(fn=cmd_backtest)

    o = sub.add_parser("optimize", help="tune a strategy's settings with machine learning (train/test split)")
    o.add_argument("--strategy", required=True, help="sma_crossover | trend_filter | rsi_reversion | breakout")
    o.add_argument("--trials", type=int, default=100)
    o.add_argument("--objective", default="calmar", choices=["calmar", "sharpe", "return"],
                   help="what to maximize (default: calmar = annual return / worst drawdown)")
    o.add_argument("--train", type=float, default=0.7, help="fraction of history used for the search")
    o.add_argument("--start")
    o.add_argument("--end")
    o.add_argument("--symbols", nargs="+")
    o.set_defaults(fn=cmd_optimize)

    r = sub.add_parser("run", help="run the trading loop")
    r.add_argument("--once", action="store_true", help="run a single cycle and exit")
    r.add_argument("--install", action="store_true",
                   help="install the configured broker's library first if it's missing, without asking")
    r.set_defaults(fn=cmd_run)

    ib = sub.add_parser("install-broker", help="install the Python library a broker needs (no args: show what's installed)")
    ib.add_argument("brokers", nargs="*", metavar="BROKER", help="alpaca, public, schwab, robinhood or webull")
    ib.add_argument("--all", action="store_true", help="install every broker's library")
    ib.add_argument("--upgrade", action="store_true", help="update libraries that are already installed")
    ib.set_defaults(fn=cmd_install_broker)

    sub.add_parser("status", help="show cash, positions and equity").set_defaults(fn=cmd_status)
    sc = sub.add_parser("scan", help="rank a list of stocks/ETFs by momentum among those your strategy would hold")
    sc.add_argument("--list", choices=["etfs", "large_caps", "custom"], help="which list (default: scanner.universe)")
    sc.add_argument("--lookback", type=int, help="momentum period in trading days (63, 126, 252)")
    sc.add_argument("--strategy", help="strategy used as the filter (default: the one in use)")
    sc.add_argument("--param", action="append", help="override a strategy setting")
    sc.add_argument("--top", type=int, default=20, help="rows to show")
    sc.add_argument("--backtest", action="store_true", help="backtest monthly rotation into the top picks")
    sc.add_argument("--hold", type=int, help="with --backtest: how many picks to hold (default: scanner.top_n)")
    sc.add_argument("--start", default="2021-01-01", help="with --backtest: first day")
    sc.set_defaults(fn=cmd_scan)

    cg = sub.add_parser("congress", help="stock trades reported by members of the US House")
    cg.add_argument("--name", help="member name, e.g. Pelosi or 'Nancy Pelosi'")
    cg.add_argument("--ticker", help="stock symbol, e.g. NVDA")
    cg.add_argument("--side", choices=["buy", "sell", "exchange"])
    cg.add_argument("--days", type=int, default=90, help="only trades in the last N days (0 = all; default 90)")
    cg.add_argument("--limit", type=int, default=50)
    cg.add_argument("--members", action="store_true", help="list members who reported trades")
    cg.add_argument("--refresh", action="store_true", help="download the latest reports first")
    cg.set_defaults(fn=cmd_congress)

    rp = sub.add_parser("reset-paper", help="start the paper account over with fresh cash")
    rp.add_argument("--cash", type=float, help="starting cash (default: paper.starting_cash in config.yaml)")
    rp.set_defaults(fn=cmd_reset_paper)
    sub.add_parser("kill", help="turn on the kill switch (stop all orders)").set_defaults(fn=cmd_kill)
    sub.add_parser("resume", help="turn off the kill switch").set_defaults(fn=cmd_resume)
    sub.add_parser("schwab-login", help="log in to Schwab (needed every 7 days)").set_defaults(fn=cmd_schwab_login)
    sub.add_parser("robinhood-login", help="log in to Robinhood once (saves a session)").set_defaults(fn=cmd_robinhood_login)
    sub.add_parser("webull-login", help="one-time Webull login (MFA)").set_defaults(fn=cmd_webull_login)

    sm = sub.add_parser("smart-money", help="what insiders, big institutions and short sellers are doing")
    sm.add_argument("symbols", nargs="*", help="stock symbols, e.g. AAPL NVDA")
    sm.add_argument("--top", type=int, default=0, help="how many of the largest institutions to follow (default 200)")
    sm.add_argument("--market", action="store_true", help="show what the largest institutions bought and sold most")
    sm.add_argument("--refresh", action="store_true", help="download the latest quarterly 13F data from the SEC (~200 MB)")
    sm.set_defaults(fn=cmd_smart_money)

    w = sub.add_parser("serve", help="start the web dashboard / API for the browser and Android app")
    w.add_argument("--host", default="127.0.0.1", help="0.0.0.0 to allow your phone on the same network")
    w.add_argument("--port", type=int, default=8000)
    w.add_argument("--start-bot", action="store_true", help="start the trading loop immediately")
    w.add_argument("--allow-origin", action="append", default=[], help="extra CORS origin (repeatable)")
    w.add_argument("--tailscale", action="store_true",
                   help="publish the dashboard to your own devices over Tailscale (https://<computer>.<tailnet>.ts.net)")
    w.add_argument("--keep-tailscale-serve", action="store_true",
                   help="with --tailscale: leave the Tailscale HTTPS address configured after the server stops")
    w.set_defaults(fn=cmd_serve)

    args = p.parse_args(argv)
    cfg = load_config(args.config)
    return args.fn(cfg, args)
