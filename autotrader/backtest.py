"""Event-driven backtester.

Each symbol gets its own sleeve of capital (equal split, capped by
risk.max_position_pct). A signal computed on bar t's close is executed at
bar t+1's open (or at bar t's close for strategies with fill = "close"), with
slippage and commission. Targets can be fractions of the sleeve. The same stop-loss rule used in
live trading is applied: after a stop-out the symbol is not re-bought until the
strategy goes flat and then signals long again.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import pandas as pd

from autotrader.strategies.base import Strategy


@dataclass
class Trade:
    symbol: str
    date: pd.Timestamp
    side: str
    qty: int
    price: float
    reason: str
    rt_pnl: float | None = None  # set on the sell that closes a position: profit of that round trip


@dataclass
class SleeveResult:
    symbol: str
    equity: pd.Series
    trades: list[Trade] = field(default_factory=list)


def run_sleeve(symbol: str, bars: pd.DataFrame, strategy: Strategy, capital: float,
               stop_loss_pct: float = 0.0, commission: float = 0.0,
               slippage_pct: float = 0.0, eval_start: pd.Timestamp | None = None) -> SleeveResult:
    """Simulate one symbol. With `eval_start`, indicators use all earlier bars as
    history but trading (and the equity curve) only starts at eval_start.

    Targets are fractions of the sleeve (0 = flat, 1 = fully invested, 1/3 = a third).
    The position is resized only when the target changes, so price drift doesn't
    cause constant small trades. Strategies with fill = "close" trade at the close of
    the signal bar; all others trade at the next bar's open."""
    target = strategy.target(bars).clip(0, 1).fillna(0).to_numpy()
    at_close = getattr(strategy, "fill", "next_open") == "close"
    first = 0 if eval_start is None else int(bars.index.searchsorted(pd.Timestamp(eval_start)))
    cash, shares, avg_cost = float(capital), 0, 0.0
    held = 0.0         # target the current position was sized for
    stopped = False    # blocks re-entry after a stop-out until the signal resets to flat
    cycle_cost = cycle_proceeds = 0.0
    trades: list[Trade] = []
    equity = []

    opens, lows, closes = bars["Open"].values, bars["Low"].values, bars["Close"].values

    def sell(dt, qty, px, reason):
        nonlocal cash, shares, avg_cost, cycle_proceeds, cycle_cost, held
        cash += qty * px - commission
        shares -= qty
        cycle_proceeds += qty * px - commission
        rt = None
        if shares == 0:
            rt = cycle_proceeds - cycle_cost
            cycle_cost = cycle_proceeds = 0.0
            avg_cost, held = 0.0, 0.0
        trades.append(Trade(symbol, dt, "SELL", qty, px, reason, rt))

    def buy(dt, qty, px, reason):
        nonlocal cash, shares, avg_cost, cycle_cost
        cash -= qty * px + commission
        avg_cost = (avg_cost * shares + px * qty) / (shares + qty)
        shares += qty
        cycle_cost += qty * px + commission
        trades.append(Trade(symbol, dt, "BUY", qty, px, reason))

    for i in range(first, len(bars)):
        dt = bars.index[i]
        if at_close:
            want, base_px = target[i], closes[i]
        elif i > first:
            want, base_px = target[i - 1], opens[i]
        else:
            want, base_px = None, None
        if want is not None:
            if want == 0:
                stopped = False
            # stop-loss: check intrabar low against stop price
            if shares and stop_loss_pct > 0:
                stop_px = avg_cost * (1 - stop_loss_pct)
                if lows[i] <= stop_px:
                    sell(dt, shares, min(opens[i], stop_px) * (1 - slippage_pct), "stop_loss")
                    stopped = True
            if want != held and not (want > held and stopped):
                value = cash + shares * base_px
                desired = int(want * value // base_px) if want > 0 else 0
                if desired < shares:
                    sell(dt, shares - desired, base_px * (1 - slippage_pct), "signal")
                elif desired > shares:
                    px = base_px * (1 + slippage_pct)
                    qty = min(desired - shares, int((cash - commission) // px))
                    if qty > 0:
                        buy(dt, qty, px, "signal")
                held = want if shares or want == 0 else held
        equity.append(cash + shares * closes[i])
    return SleeveResult(symbol, pd.Series(equity, index=bars.index[first:], name=symbol), trades)


def metrics(equity: pd.Series, trades: list[Trade] | None = None) -> dict:
    equity = equity.dropna()
    if len(equity) < 2:
        return {}
    rets = equity.pct_change().dropna()
    years = max((equity.index[-1] - equity.index[0]).days / 365.25, 1e-9)
    total = equity.iloc[-1] / equity.iloc[0] - 1
    cagr = (equity.iloc[-1] / equity.iloc[0]) ** (1 / years) - 1 if equity.iloc[-1] > 0 else -1.0
    dd = (equity / equity.cummax() - 1).min()
    sharpe = (rets.mean() / rets.std() * math.sqrt(252)) if rets.std() > 0 else 0.0
    out = {
        "start": equity.index[0].date().isoformat(),
        "end": equity.index[-1].date().isoformat(),
        "final_equity": round(float(equity.iloc[-1]), 2),
        "total_return_pct": round(total * 100, 2),
        "cagr_pct": round(cagr * 100, 2),
        "max_drawdown_pct": round(float(dd) * 100, 2),
        "sharpe": round(float(sharpe), 2),
    }
    out["calmar"] = round(cagr * 100 / abs(dd * 100), 2) if dd < 0 else None
    if trades is not None:
        closed = [t.rt_pnl for t in trades if t.rt_pnl is not None]
        out["trades"] = len(trades)
        out["round_trips"] = len(closed)
        out["win_rate_pct"] = round(sum(p > 0 for p in closed) / len(closed) * 100, 1) if closed else None
    return out


def sleeve_weight(n: int, risk: dict) -> float:
    w = min(1.0 / n, float(risk["max_position_pct"]))
    return min(w, float(risk["max_total_exposure_pct"]) / n)


def buy_and_hold(histories: dict[str, pd.DataFrame], cfg: dict, eval_start=None) -> pd.Series:
    initial = float(cfg["paper"]["starting_cash"])
    w = sleeve_weight(len(histories), cfg["risk"])
    parts = []
    for b in histories.values():
        c = b["Close"] if eval_start is None else b["Close"][b.index >= pd.Timestamp(eval_start)]
        parts.append(c / c.iloc[0] * initial * w)
    return pd.concat(parts, axis=1).ffill().bfill().sum(axis=1) + initial * (1 - w * len(histories))


def run_backtest(histories: dict[str, pd.DataFrame], strategy: Strategy, cfg: dict,
                 eval_start=None) -> dict:
    risk, bt = cfg["risk"], cfg["backtest"]
    initial = float(cfg["paper"]["starting_cash"])
    n = len(histories)
    weight = sleeve_weight(n, risk)
    sleeves = {s: run_sleeve(s, bars, strategy, initial * weight,
                             stop_loss_pct=float(risk["stop_loss_pct"]),
                             commission=float(bt["commission"]),
                             slippage_pct=float(bt["slippage_pct"]), eval_start=eval_start)
               for s, bars in histories.items()}
    curves = pd.concat([r.equity for r in sleeves.values()], axis=1).ffill().bfill()
    unallocated = initial * (1 - weight * n)
    portfolio = curves.sum(axis=1) + unallocated
    all_trades = sorted((t for r in sleeves.values() for t in r.trades), key=lambda t: t.date)

    bh = buy_and_hold(histories, cfg, eval_start)  # same sleeve sizes

    return {
        "portfolio": metrics(portfolio, all_trades),
        "buy_and_hold": metrics(bh),
        "per_symbol": {s: metrics(r.equity, r.trades) for s, r in sleeves.items()},
        "equity": portfolio,
        "trades": all_trades,
        "sleeve_weight": weight,
    }
