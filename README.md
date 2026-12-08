# auto-trader

A small automated stock-trading bot built to be safe first. It can:

- **Backtest** a strategy on historical prices and compare it with buy-and-hold.
- **Paper trade** with a built-in simulator. This is the default and needs no account.
- **Trade through Public.com, Charles Schwab, Robinhood or Webull** using plug-in brokers. Public.com and Schwab use their official APIs, and Webull's paper account is supported.
- **Enforce risk limits** before every order: a position-size cap, a total-exposure cap, a stop-loss, a daily-loss halt, a cap on trades per day and a kill switch.
- **Record every decision** in `logs/trades.csv` and `logs/autotrader.log`.
- **Run from a web dashboard or the Android app.** You can see your account, start and stop the bot, use the kill switch, run backtests and change settings from either one.

> ⚠️ **Read this first.** This is experimental software, not financial advice. Automated trading can lose money quickly. A strategy that backtests well can still lose live. Start in paper mode and stay there until you understand what the bot does.

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env

python -m autotrader backtest                 # how would the strategy have done since 2018?
python -m autotrader run --once               # one paper-trading cycle with the built-in simulator
python -m autotrader status                   # cash, positions, P&L
python -m autotrader run                      # keep running every 15 min during market hours
```

## Commands

| Command | What it does |
|---|---|
| `backtest [--start 2020-01-01] [--end ...] [--symbols SPY AAPL] [--strategy rsi_reversion] [--param rsi_buy=5] [--out results]` | Runs a historical simulation and prints return, CAGR, max drawdown, Sharpe ratio and win rate, compared with buy-and-hold. `--out` also writes `equity.csv` and `trades.csv`. |
| `backtest --compare` | Runs every strategy on the same symbols and dates and prints them side by side. |
| `optimize --strategy breakout [--trials 100] [--objective sharpe\|return\|calmar] [--train 0.7]` | Searches for better settings with machine learning, then checks them on data the search never saw (see below). |
| `run [--once]` | Runs the trading loop. With `--once` it runs a single cycle, which is handy with cron or Task Scheduler. |
| `status` | Shows cash, positions, unrealized P&L and the kill-switch state. |
| `kill` / `resume` | Turns the kill switch on or off. While it's on, no orders of any kind are placed. |
| `serve [--host 0.0.0.0] [--port 8000] [--start-bot]` | Starts the web dashboard and the API that the Android app uses. |
| `robinhood-login` | Logs in to Robinhood once and saves the session. Do this before choosing Robinhood in the app. |
| `schwab-login` | Logs in to Schwab. Schwab requires this again every 7 days. |
| `webull-login` | Logs in to Webull once (verification code and security question). The session is saved for later runs. |

All settings are in `config.yaml`, which has comments explaining each one.

## How it decides

Pick a strategy with `strategy: name:` in `config.yaml` or on the dashboard's **Settings** page. Every strategy is long-only: it is either holding a symbol or out of it.

| Strategy | Name | Holds a symbol when… | Settings (defaults) |
|---|---|---|---|
| Moving-average crossover (default) | `sma_crossover` | its 20-day average is above its 50-day average | `fast` 20, `slow` 50 |
| 200-day trend filter | `trend_filter` | the price is above its 200-day average | `trend_ma` 200 |
| RSI dip-buying | `rsi_reversion` | it bought because RSI fell below `rsi_buy` while the price was above its `rsi_trend`-day average, until RSI rises above `rsi_sell` | `rsi_period` 2, `rsi_buy` 10, `rsi_sell` 70, `rsi_trend` 200 (0 = off) |
| Breakout (Donchian channel) | `breakout` | it closed above the highest high of the last `breakout_high` days, until it closes below the lowest low of the last `breakout_low` days | `breakout_high` 55, `breakout_low` 20 |

Each cycle, for each symbol, the bot does the following:
1. **Stop-loss.** If the price is `stop_loss_pct` below your average cost, it sells. It won't buy that symbol again until the signal resets (goes flat, then long again).
2. **Exit.** If the signal is flat and you hold the symbol, it sells.
3. **Entry.** If the signal is long and you don't hold the symbol, it buys as many whole shares as the risk limits allow.

**How the risk limits work:**
- The daily-loss halt stops new buys for the rest of the day. Sells are still allowed, because they reduce risk.
- The kill switch blocks every order.

### Comparing and optimizing

**Compare** (`backtest --compare`, or **Compare all strategies** on the Backtest page) runs every strategy with the same symbols, dates and risk limits, plus buy-and-hold, and draws them on one chart.

**Optimize** (`optimize`, or **Optimize with machine learning** on the Backtest page) uses [Optuna](https://optuna.org)'s Bayesian (TPE) search to try many combinations of a strategy's settings and keep the best by Sharpe ratio, total return or Calmar ratio. To catch overfitting it uses a walk-forward split:
- It searches only on the **older** part of your date range (70% by default).
- It then runs the winner and the defaults on the **newer** part, which the search never saw.
- If the optimized settings do worse than the defaults there, collapse, or make too few trades, you get a warning that the improvement was probably luck. On the dashboard, **Use optimized settings** saves them to Settings.

Be realistic about this. Optimizing on past prices often finds settings that fit the past and fail later, and in tests on sample data a plain buy-and-hold often beat every strategy. Use it to rule settings out, not as a promise of returns.

To add your own strategy, subclass `autotrader.strategies.base.Strategy`, then register it in `autotrader/strategies/__init__.py`. The `target(bars)` method returns 1 (long) or 0 (flat) for each bar. List its settings in `PARAMS` (each a `Param` with a range) so the dashboard, `--param` and the optimizer pick them up automatically.

## Brokers

Set `broker:` in `config.yaml`.

### `paper` (default)
This is a built-in simulator. It fills orders at the latest price plus slippage and saves your account to `state/paper_account.json`. To start over, delete that file.

### `public` (Public.com — official API)
```bash
pip install publicdotcom-py
# In the Public app/website go to Settings -> API and generate a secret key,
# then put it in .env as PUBLIC_API_SECRET (optionally PUBLIC_ACCOUNT_ID)
python -m autotrader status          # checks the connection; read-only
```
This adapter uses [Public's official Python SDK](https://public.com/api/docs). It trades your first **BROKERAGE** account, unless `PUBLIC_ACCOUNT_ID` names another one. It buys only with cash-only buying power, so it never uses margin. Orders are whole-share market orders, good for the day, placed during regular hours.

**Things to know about Public's API:**
- **No paper trading or sandbox.** Every order is real. Until you turn on live trading, the bot runs in **DRY-RUN** mode with Public.
- **Rate limit:** 10 requests per second.
- **Allowed use:** personal, non-commercial use only.

### `schwab` (Charles Schwab — official Trader API)
Schwab makes you register a developer app once. The approval can take a few days.

1. Sign up at [developer.schwab.com](https://developer.schwab.com) with your Schwab login.
2. Create an app with the product **"Accounts and Trading Production"**. Set the callback URL to `https://127.0.0.1:8182`.
3. Once Schwab marks the app **Ready For Use**, copy its **App Key** and **Secret** into `.env` as `SCHWAB_APP_KEY` and `SCHWAB_APP_SECRET`.
4. Install the library and log in:
   ```bash
   pip install "schwab-py>=1.5,<2.0"
   python -m autotrader schwab-login
   ```
   - The command prints a link. Open it, sign in to Schwab and approve access.
   - Your browser then lands on a page that won't load (that's expected). Copy the full address from the address bar and paste it back into the terminal.
5. Run `python -m autotrader status` to check the connection. It only reads your account.

**Things to know about Schwab's API:**
- **You must log in again every 7 days.** Schwab requires this. Run `schwab-login` again when needed. The dashboard warns you 2 days before your login expires.
- **No paper trading through the API.** thinkorswim's paperMoney can't be used. Until you turn on live trading, the bot runs in **DRY-RUN** mode with Schwab.
- **More than one Schwab account?** Set `SCHWAB_ACCOUNT_NUMBER` in `.env`.
- **How it trades:** cash only, no margin. Stocks and ETFs only, as whole-share market orders, good for the day.
- **Library:** this uses the community `schwab-py` library, which wraps Schwab's official API. The adapter is tested against sample Schwab responses, not against a live account yet. Try `status` and dry-run first.

### Vanguard — not supported
Vanguard doesn't offer an API for individual investors to trade. The only options are tools that control a web browser and log in to Vanguard's website with your password. They break whenever Vanguard changes its website, and they may go against Vanguard's terms. So Vanguard isn't included.

### `webull`
```bash
pip install webull
# put WEBULL_USERNAME / WEBULL_PASSWORD in .env
python -m autotrader webull-login     # enter the code Webull sends you
```
With `webull.paper: true` (the default), the bot trades **Webull's paper account**. Real-money trading also needs `webull.paper: false`, `WEBULL_TRADE_PIN` set in `.env`, and the live-trading switches described below.

### `robinhood`
```bash
pip install robin_stocks pyotp
# put ROBINHOOD_USERNAME / ROBINHOOD_PASSWORD (and optionally ROBINHOOD_MFA_SECRET) in .env
```
**Robinhood has no paper-trading mode.** Until you turn on live trading, the bot runs in **DRY-RUN** mode with Robinhood. It reads your real account and logs what it *would* do, but sends no orders.

> **About the Robinhood and Webull integrations.** Neither Robinhood nor Webull offers an official public API for retail stock trading through these libraries. `robin_stocks` and `webull` are community-maintained, unofficial libraries.
> - They can stop working whenever the broker changes its private API.
> - Automated access may go against the broker's terms of service.
> - These adapters have not been tested against real accounts.
>
> Try them with paper or dry-run mode first.

## Web dashboard

```bash
python -m autotrader serve
```
Open **http://localhost:8000** and paste the **access token** that the command prints.

You can choose your own token by setting `AUTOTRADER_WEB_TOKEN` in `.env`. Otherwise one is generated and saved to `state/web_token.txt`.

| Screen | What you can do |
|---|---|
| **Dashboard** | See account value, cash, today's P&L and positions. Start or stop the bot, run one check, and use the **Stop all trading** kill switch. |
| **Trades** | Read the full trade journal: PAPER, DRY-RUN or LIVE, and why each trade happened. |
| **Backtest** | Test any strategy on any symbols and dates against buy-and-hold, compare all strategies on one chart, and run the machine-learning optimizer. |
| **Settings** | Change symbols, the strategy and its settings, risk limits and the schedule. |
| **Brokers** | See which brokers are set up, test a connection (read-only) and switch brokers. Switching only works while the bot is stopped. A broker that would trade real money needs you to type its name to confirm. |
| **Logs** | Watch the bot's activity as it happens. |

For safety, the app **cannot** turn on real-money trading. That's only possible on the server, by setting `live_trading: true` in `config.yaml` **and** `AUTOTRADER_LIVE=yes` in `.env`. A broker you choose in the app is saved in `state/settings.json` and overrides `broker:` in `config.yaml`.

The dashboard is also an installable web app (a PWA). In Chrome on Android, open the menu and choose **Add to Home screen**.

## Android app

The Android app is in `mobile/`. It's the same dashboard packaged as a real app with Capacitor. It's a remote control: **the bot itself keeps running on your computer or server**, and your broker passwords and API keys never leave that machine.

**Get the APK:** every push to `main` builds one automatically.
1. On GitHub, go to **Actions → Android APK** and open the latest successful run.
2. Download the **auto-trader-android** file. It's a zip containing `app-debug.apk`.
3. Copy the APK to your phone and open it. Android will ask you to allow installs from that source.

**Connect it to your bot:**
1. On the computer that runs the bot, start the server so your phone can reach it:
   ```bash
   python -m autotrader serve --host 0.0.0.0
   ```
2. Find that computer's local IP address, such as `192.168.1.20`.
3. Open the app, enter `http://192.168.1.20:8000` and the access token, then tap **Connect**.

**Away from home:** don't open port 8000 to the internet. Install [Tailscale](https://tailscale.com/) (free) on the computer and the phone, then use the computer's Tailscale address in the app. Your connection stays private and encrypted.

**Build it yourself:** install Node 20+, JDK 21 and Android Studio, then run:
```bash
cd mobile
npm install
npm run sync         # copies the dashboard into the Android project
npm run open         # opens Android Studio (or: npm run build:debug)
```

## Turning on real-money trading

Real orders are sent **only** when all three of these are true:
1. `broker` is `public`, `schwab` or `robinhood`, or `webull` with `webull.paper: false`.
2. `live_trading: true` is set in `config.yaml`.
3. The environment variable `AUTOTRADER_LIVE=yes` is set (in `.env`).

If any one is missing, orders are logged as `DRY-RUN` and nothing is sent. When live trading is active, the startup log shows a warning.

## Market data

By default, market data comes from Yahoo Finance through `yfinance`, which is free and gives daily bars. To use your own data, set `data.source: csv` and put one `<SYMBOL>.csv` file per symbol (with `Date,Open,High,Low,Close,Volume` columns) in `data/`. The live loop checks regular US market hours (9:30–16:00 ET, Monday–Friday). It does not know about exchange holidays.

## Tests

```bash
python -m pytest -q
```

## Project layout

```
autotrader/
  cli.py            command-line entry point
  config.py         config loading and live-trading safety gates
  data.py           Yahoo / CSV price data
  strategies/       strategy interface: SMA crossover, trend filter, RSI dip-buying, breakout
  backtest.py       event-driven backtester and metrics
  optimize.py       compare-all and Optuna walk-forward optimizer
  risk.py           risk manager (limits, daily-loss halt, kill switch)
  engine.py         live/paper trading loop and trade journal
  brokers/          paper simulator, Public.com, Schwab, Robinhood, Webull
  web/              web API (FastAPI) and the dashboard UI (static/)
mobile/             Android app (Capacitor) that wraps the dashboard
.github/workflows/  CI: tests and Android APK build
tests/              unit tests (no network needed)
```
