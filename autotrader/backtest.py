"""Event-driven backtester.

Each symbol gets its own sleeve of capital (equal split, capped by
risk.max_position_pct). A signal computed on bar t's close is executed at
bar t+1's open, with slippage and commission. The same stop-loss rule used in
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


@dataclass
class SleeveResult:
    symbol: str
    equity: pd.Series
    trades: list[Trade] = field(default_factory=list)


def run_sleeve(symbol: str, bars: pd.DataFrame, strategy: Strategy, capital: float,
               stop_loss_pct: float = 0.0, commission: float = 0.0,
               slippage_pct: float = 0.0, eval_start: pd.Timestamp | None = None) -> SleeveResult:
    """Simulate one symbol. With `eval_start`, indicators use all earlier bars as
    history but trading (and the equity curve) only starts at eval_start."""
    target = strategy.target(bars).to_numpy()
    first = 0 if eval_start is None else int(bars.index.searchsorted(pd.Timestamp(eval_start)))
    cash, shares, avg_cost = float(capital), 0, 0.0
    stopped = False  # blocks re-entry after a stop-out until signal resets
    trades: list[Trade] = []
    equity = []

    opens, lows, closes = bars["Open"].values, bars["Low"].values, bars["Close"].values
    for i in range(first, len(bars)):
        dt = bars.index[i]
        if i > first:
            want = target[i - 1]
            if want == 0:
                stopped = False
            # stop-loss: check intrabar low against stop price
            if shares and stop_loss_pct > 0:
                stop_px = avg_cost * (1 - stop_loss_pct)
                if lows[i] <= stop_px:
                    px = min(opens[i], stop_px) * (1 - slippage_pct)
                    cash += shares * px - commission
                    trades.append(Trade(symbol, dt, "SELL", shares, px, "stop_loss"))
                    shares, avg_cost, stopped = 0, 0.0, True
            if want == 1 and shares == 0 and not stopped:
                px = opens[i] * (1 + slippage_pct)
                qty = int((cash - commission) // px)
                if qty > 0:
                    cash -= qty * px + commission
                    shares, avg_cost = qty, px
                    trades.append(Trade(symbol, dt, "BUY", qty, px, "signal"))
            elif want == 0 and shares > 0:
                px = opens[i] * (1 - slippage_pct)
                cash += shares * px - commission
                trades.append(Trade(symbol, dt, "SELL", shares, px, "signal"))
                shares, avg_cost = 0, 0.0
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
    if trades is not None:
        # pair BUY->SELL round trips per symbol for win rate
        open_px: dict[str, float] = {}
        wins = closed = 0
        for t in trades:
            if t.side == "BUY":
                open_px[t.symbol] = t.price
            elif t.symbol in open_px:
                closed += 1
                wins += t.price > open_px.pop(t.symbol)
        out["trades"] = len(trades)
        out["round_trips"] = closed
        out["win_rate_pct"] = round(wins / closed * 100, 1) if closed else None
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
