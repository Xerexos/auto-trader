"""Scanner: rank a list of stocks/ETFs and (optionally) rotate into the strongest.

Ranking: among symbols where the chosen strategy currently says "hold", rank by
momentum (return over the last `lookback_days` trading days, skipping the most
recent `skip_days`). Momentum, buying what has risen most over the last
3-12 months, is one of the most-studied effects in markets. It also has sharp
drawdowns when leadership reverses.

Rotation: once a month, hold the top `top_n` equally; between rebalances, the
strategy's own exits still apply (e.g. the MA ladder sells when a pick falls
below its averages).
"""
from __future__ import annotations

import math
from datetime import date, timedelta

import numpy as np
import pandas as pd

from autotrader.backtest import Trade, metrics

# Liquid ETFs across US size, sectors, international, bonds and commodities.
ETFS = ["SPY", "QQQ", "IWM", "DIA", "MDY", "VTI", "EFA", "EEM", "VWO", "EWJ", "FXI", "INDA",
        "XLK", "XLF", "XLV", "XLE", "XLI", "XLY", "XLP", "XLU", "XLB", "XLRE", "XLC", "SMH",
        "XBI", "KRE", "ITB", "VNQ", "GLD", "SLV", "DBC", "USO", "TLT", "IEF", "SHY", "LQD",
        "HYG", "TIP"]

# Large, heavily traded US companies (a fixed list chosen in 2026; see the survivorship
# warning in backtest_rotation).
LARGE_CAPS = ["AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META", "AVGO", "TSLA", "BRK-B", "JPM",
              "LLY", "V", "UNH", "XOM", "MA", "COST", "HD", "PG", "JNJ", "ABBV", "WMT", "NFLX",
              "BAC", "CRM", "ORCL", "AMD", "KO", "PEP", "MRK", "CVX", "ADBE", "TMO", "CSCO",
              "ACN", "MCD", "LIN", "ABT", "WFC", "DIS", "INTU", "IBM", "CAT", "GE", "QCOM",
              "TXN", "AMGN", "PM", "NOW", "ISRG", "GS", "VZ", "AMAT", "BKNG", "HON", "LOW",
              "SPGI", "RTX", "NEE", "PFE", "UBER"]

UNIVERSES = {
    "etfs": {"label": "ETFs (38)", "symbols": ETFS},
    "large_caps": {"label": "Large US companies (60)", "symbols": LARGE_CAPS},
    "custom": {"label": "My own list", "symbols": []},
}

DEFAULTS = {"universe": "etfs", "custom": [], "top_n": 5, "lookback_days": 252, "skip_days": 0,
            "auto_rotate": False}


def scanner_cfg(cfg: dict) -> dict:
    return {**DEFAULTS, **(cfg.get("scanner") or {})}


def universe_symbols(cfg: dict, name: str | None = None) -> list[str]:
    sc = scanner_cfg(cfg)
    name = name or sc["universe"]
    if name == "custom":
        syms = [str(s).upper() for s in sc.get("custom") or []]
        if not syms:
            raise ValueError("The custom list is empty: add symbols under scanner: custom: in config.yaml.")
        return syms
    if name not in UNIVERSES:
        raise ValueError(f"Unknown list '{name}'. Choose from {', '.join(UNIVERSES)}.")
    return list(UNIVERSES[name]["symbols"])


def load_histories(symbols: list[str], data_cfg: dict, start: str | None = None,
                   end: str | None = None) -> tuple[dict[str, pd.DataFrame], dict[str, str]]:
    """Download many symbols. Yahoo is fetched in one batch; CSV files one by one."""
    from autotrader.data import _normalize, get_history

    if start is None:
        start = (date.today() - timedelta(days=int(data_cfg.get("lookback_days", 400)))).isoformat()
    out, skipped = {}, {}
    if data_cfg.get("source", "yahoo") == "yahoo" and len(symbols) > 1:
        import yfinance as yf
        raw = yf.download(symbols, start=start, end=end, interval=data_cfg.get("interval", "1d"),
                          auto_adjust=True, progress=False, group_by="ticker", threads=True)
        for s in symbols:
            try:
                df = _normalize(raw[s].copy()) if s in raw.columns.get_level_values(0) else None
            except Exception:
                df = None
            if df is None or df.empty:
                skipped[s] = "no data from Yahoo Finance"
            else:
                out[s] = df
        return out, skipped
    for s in symbols:
        try:
            out[s] = get_history(s, data_cfg, start=start, end=end)
        except Exception as e:
            skipped[s] = str(e)
    return out, skipped


def momentum(close: pd.Series, lookback: int, skip: int = 0) -> pd.Series:
    """Return over `lookback` bars ending `skip` bars ago."""
    return close.shift(skip) / close.shift(skip + lookback) - 1


def scan(histories: dict[str, pd.DataFrame], strategy, lookback: int = 126, skip: int = 0,
         equity: float | None = None, max_position_pct: float | None = None) -> list[dict]:
    """Rank symbols on their latest bar. Holds (strategy says hold) come first, by momentum."""
    rows = []
    for s, bars in histories.items():
        close = bars["Close"]
        if len(close) <= max(lookback + skip, strategy.warmup):
            rows.append({"symbol": s, "error": f"only {len(close)} days of prices"})
            continue
        sig = float(np.clip(strategy.target(bars).iloc[-1], 0, 1))
        mom = float(momentum(close, lookback, skip).iloc[-1])
        rets = close.pct_change().iloc[-63:]
        price = float(close.iloc[-1])
        row = {"symbol": s, "price": round(price, 2), "as_of": close.index[-1].date().isoformat(),
               "signal": round(sig, 2), "momentum_pct": round(mom * 100, 1),
               "return_1m_pct": round(float(close.iloc[-1] / close.iloc[-22] - 1) * 100, 1),
               "volatility_pct": round(float(rets.std() * math.sqrt(252)) * 100, 1)}
        if equity and max_position_pct:
            row["affordable"] = price <= equity * max_position_pct
        rows.append(row)
    ok = [r for r in rows if "error" not in r]
    ok.sort(key=lambda r: (r["signal"] <= 0, -r["momentum_pct"]))
    for i, r in enumerate(ok, 1):
        r["rank"] = i
    return ok + [r for r in rows if "error" in r]


def pick(ranked: list[dict], top_n: int, affordable_only: bool = False) -> list[str]:
    out = [r["symbol"] for r in ranked if "error" not in r and r["signal"] > 0
           and (not affordable_only or r.get("affordable", True))]
    return out[:top_n]


def backtest_rotation(histories: dict[str, pd.DataFrame], strategy, top_n: int = 3,
                      lookback: int = 126, skip: int = 0, initial: float = 100_000,
                      slippage: float = 0.0005, commission: float = 0.0,
                      start: str | None = None) -> dict:
    """Monthly rotation into the top `top_n` by momentum among symbols the strategy holds.

    Decisions use the previous close; orders fill at the next open (whole shares).
    """
    syms = list(histories)
    opens = pd.DataFrame({s: h["Open"] for s, h in histories.items()}).sort_index()
    closes = pd.DataFrame({s: h["Close"] for s, h in histories.items()}).sort_index()
    have = closes.notna()
    closes_ff = closes.ffill()
    sig = pd.DataFrame({s: strategy.target(h).clip(0, 1) for s, h in histories.items()}).reindex(closes.index)
    mom = pd.DataFrame({s: momentum(h["Close"], lookback, skip) for s, h in histories.items()}).reindex(closes.index)
    # a symbol needs enough history for both the strategy and momentum
    ready = pd.DataFrame({s: pd.Series(np.arange(len(h)) >= max(strategy.warmup, lookback + skip),
                                       index=h.index) for s, h in histories.items()}).reindex(closes.index)
    ready = ready.fillna(False).astype(bool)

    dates = closes.index
    first = 1 if start is None else max(1, int(dates.searchsorted(pd.Timestamp(start))))
    cash, shares = float(initial), {s: 0 for s in syms}
    held_w = {s: 0.0 for s in syms}
    picks: list[str] = []
    trades: list[Trade] = []
    cost_basis = {s: 0.0 for s in syms}
    equity, pick_log = [], []
    for i in range(first, len(dates)):
        d, prev = dates[i], dates[i - 1]
        if i == first or d.month != prev.month:
            eligible = [s for s in syms if ready.at[prev, s] and have.at[prev, s]
                        and sig.at[prev, s] > 0 and not math.isnan(mom.at[prev, s])]
            picks = sorted(eligible, key=lambda s: -mom.at[prev, s])[:top_n]
            pick_log.append({"date": d.date().isoformat(), "picks": picks})
        value = cash + sum(shares[s] * (opens.at[d, s] if have.at[d, s] else closes_ff.at[prev, s])
                           for s in syms if shares[s])
        want = {s: (sig.at[prev, s] / top_n if s in picks else 0.0) for s in syms}
        for side in ("SELL", "BUY"):
            for s in syms:
                if not have.at[d, s] or want[s] == held_w[s]:
                    continue
                px = float(opens.at[d, s])
                if not px or math.isnan(px):
                    continue
                target_qty = int(want[s] * value // px)
                delta = target_qty - shares[s]
                if side == "SELL" and delta < 0:
                    fill = px * (1 - slippage)
                    q = -delta
                    pnl = (fill - cost_basis[s]) * q - commission
                    cash += q * fill - commission
                    shares[s] -= q
                    trades.append(Trade(s, d, "SELL", q, round(fill, 4),
                                        "rotate" if want[s] == 0 else "reduce",
                                        rt_pnl=round(pnl, 2) if shares[s] == 0 else None))
                    held_w[s] = want[s]
                elif side == "BUY" and delta > 0:
                    fill = px * (1 + slippage)
                    q = min(delta, int((cash - commission) // fill))
                    if q > 0:
                        cost_basis[s] = (cost_basis[s] * shares[s] + fill * q) / (shares[s] + q)
                        cash -= q * fill + commission
                        shares[s] += q
                        trades.append(Trade(s, d, "BUY", q, round(fill, 4), "rotate"))
                    held_w[s] = want[s]
                elif delta == 0:
                    held_w[s] = want[s]
        equity.append((d, cash + sum(shares[s] * closes_ff.at[d, s] for s in syms if shares[s])))
    eq = pd.Series(dict(equity))
    return {"equity": eq, "trades": trades, "metrics": metrics(eq, trades), "picks": pick_log}
