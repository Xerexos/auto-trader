# auto-trader

A small automated stock-trading bot built to be safe first. It can:

- **Backtest** a strategy on historical prices and compare it with buy-and-hold.
- **Paper trade** with a built-in simulator. This is the default and needs no account.
- **Trade through Public.com, Charles Schwab, Alpaca, Robinhood or Webull** using plug-in brokers. Public.com, Schwab and Alpaca use their official APIs, and Alpaca's and Webull's paper accounts are supported.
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

**Brokers:** each real broker needs its own Python library, and you only install the ones you use. You don't need to run pip by hand:
- **From the command line:** `python -m autotrader install-broker alpaca` (or `schwab`, `public`, `robinhood`, `webull`, or `--all`). Run it with no names to see what's installed.
- **From the dashboard or the Android app:** tap **Install library** on the broker's card on the Brokers page.
- **Automatically:** `run` and `status` offer to install the library for the broker in `config.yaml` if it's missing. `run --install` installs it without asking.

Libraries go into the same Python that runs the bot. Only the fixed package list in `autotrader/brokers/registry.py` is ever installed. To turn off installing from the app, set `AUTOTRADER_ALLOW_INSTALL=no` in `.env`.

## Commands

| Command | What it does |
|---|---|
| `backtest [--start 2020-01-01] [--end ...] [--symbols SPY AAPL] [--strategy rsi_reversion] [--param rsi_buy=5] [--out results]` | Runs a historical simulation and prints return, CAGR, max drawdown, Sharpe ratio and win rate, compared with buy-and-hold. `--out` also writes `equity.csv` and `trades.csv`. |
| `backtest --compare` | Runs every strategy on the same symbols and dates and prints them side by side, best Calmar ratio first. |
| `backtest --decay-guard 504` | Adds the decay guard (see below) to the strategy being tested. `0` turns it off. |
| `optimize --strategy breakout [--trials 100] [--objective calmar\|sharpe\|return] [--train 0.7]` | Searches for better settings with machine learning, then checks them on data the search never saw (see below). |
| `run [--once]` | Runs the trading loop. With `--once` it runs a single cycle, which is handy with cron or Task Scheduler. |
| `status` | Shows cash, positions, unrealized P&L and the kill-switch state. |
| `scan [--list etfs\|large_caps\|custom] [--lookback 252]` | Ranks a whole list by momentum among the symbols your strategy would hold (see [Scanner](#scanner)). `--backtest [--hold 5] [--start 2021-01-01]` tests monthly rotation into the top picks against SPY. |
| `congress [--name pelosi] [--ticker NVDA] [--side buy] [--days 90] [--members] [--refresh]` | Searches stock trades reported by members of the US House (see [Smart money](#smart-money)). |
| `reset-paper [--cash 1000]` | Starts the paper account over with fresh cash and no positions. Changing `paper.starting_cash` alone doesn't change an account that already exists. You can also do this under **Settings → Paper account**. |
| `kill` / `resume` | Turns the kill switch on or off. While it's on, no orders of any kind are placed. |
| `serve [--tailscale] [--port 8000] [--start-bot]` | Starts the web dashboard and the API that the Android app uses. `--tailscale` publishes it privately to your phone over Tailscale (see [Android app](#android-app)). |
| `smart-money AAPL NVDA [--market] [--refresh] [--top 200]` | Shows what insiders, the largest institutions and short sellers are doing in each stock (see [Smart money](#smart-money)). `--refresh` downloads the latest institutional data; `--market` lists what the largest institutions bought and sold most. |
| `install-broker [alpaca public schwab robinhood webull] [--all] [--upgrade]` | Installs the Python library a broker needs. With no names it lists which are installed. |
| `robinhood-login` | Logs in to Robinhood once and saves the session. Do this before choosing Robinhood in the app. |
| `schwab-login` | Logs in to Schwab. Schwab requires this again every 7 days. |
| `webull-login` | Logs in to Webull once (verification code and security question). The session is saved for later runs. |

All settings are in `config.yaml`, which has comments explaining each one.

## How it decides

Pick a strategy with `strategy: name:` in `config.yaml` or on the dashboard's **Settings** page. Every strategy is long-only. Most are either fully in a symbol or out of it; the MA ladder can hold a third, two thirds or all of its share.

| Strategy | Name | Holds a symbol when… | Settings (defaults) |
|---|---|---|---|
| Moving-average crossover (default) | `sma_crossover` | its 20-day average is above its 50-day average | `fast` 20, `slow` 50 |
| 200-day trend filter | `trend_filter` | the price is above its 200-day average | `trend_ma` 200 |
| RSI dip-buying | `rsi_reversion` | it bought because RSI fell below `rsi_buy` while the price was above its `rsi_trend`-day average, until RSI rises above `rsi_sell` | `rsi_period` 2, `rsi_buy` 10, `rsi_sell` 70, `rsi_trend` 200 (0 = off) |
| Breakout (Donchian channel) | `breakout` | it closed above the highest high of the last `breakout_high` days, until it closes below the lowest low of the last `breakout_low` days | `breakout_high` 55, `breakout_low` 20 |
| Moving-average ladder | `ma_ladder` | holds one third for each of its 50-, 150- and 200-day averages that the price is above | `ladder_fast` 50, `ladder_mid` 150, `ladder_slow` 200 |
| Close-near-low dip (IBS) | `ibs_dip` | buys at the close when the day closed in the bottom `ibs_buy` of its range; sells at a close in the top part (`ibs_exit`) or after `ibs_hold` days | `ibs_buy` 0.2, `ibs_exit` 0.5, `ibs_hold` 2 |

The MA ladder and IBS dip strategies are versions of two ideas from a 2026 video in which four AIs competed to build a trading strategy.

**Trading at the close.** The IBS dip strategy decides from the day's own close, so it trades at the close instead of the next morning's open. The live bot places those orders only in the last `loop.close_window_minutes` (20 by default) before 4 pm ET, so run the loop with `interval_minutes` of 15 or less. Every other strategy trades at the next open.

**Decay guard** (optional, `decay_guard_days` under `strategy:`, or the checkbox on the Backtest and Settings pages). For each symbol the bot keeps a paper record of what the strategy *would* have made, even while it isn't trading. If that record adds up to a loss over the last `decay_guard_days` trading days (504 is about two years), the bot stops trading the strategy on that symbol until the record turns positive again. It protects against a strategy that has quietly stopped working. On 2005–2026 prices for SPY, QQQ, IWM and TLT it mostly *lowered* the Calmar ratio, because it also pauses during ordinary slumps and then misses the recovery, so it is off by default.

Each cycle, for each symbol, the bot does the following:
1. **Stop-loss.** If the price is `stop_loss_pct` below your average cost, it sells. It won't buy that symbol again until the signal resets (goes flat, then long again).
2. **Exit or reduce.** If the signal is flat and you hold the symbol, it sells. If the signal dropped to a smaller share (the MA ladder), it sells down to that share.
3. **Entry or add.** If the signal wants more than you hold, it buys whole shares up to the signal's share of `max_position_pct`, within the risk limits.

**How the risk limits work:**
- The daily-loss halt stops new buys for the rest of the day. Sells are still allowed, because they reduce risk.
- The kill switch blocks every order.

### Comparing and optimizing

**Compare** (`backtest --compare`, or **Compare all strategies** on the Backtest page) runs every strategy with the same symbols, dates and risk limits, plus buy-and-hold, and draws them on one chart.

**Optimize** (`optimize`, or **Optimize with machine learning** on the Backtest page) uses [Optuna](https://optuna.org)'s Bayesian (TPE) search to try many combinations of a strategy's settings and keep the best by Calmar ratio (the default: yearly return divided by the worst drop), Sharpe ratio or total return. To catch overfitting it uses a walk-forward split:
- It searches only on the **older** part of your date range (70% by default).
- It then runs the winner and the defaults on the **newer** part, which the search never saw.
- If the optimized settings do worse than the defaults there, collapse, or make too few trades, you get a warning that the improvement was probably luck. On the dashboard, **Use optimized settings** saves them to Settings.

Be realistic about this. Optimizing on past prices often finds settings that fit the past and fail later, and in tests on sample data a plain buy-and-hold often beat every strategy. Use it to rule settings out, not as a promise of returns.

Results on real prices, 2021 to December 2026, with the default settings, no leverage and trading costs included (warm-up data from 2005):

| | QQQ alone: yearly return | worst drop | Calmar | SPY alone: Calmar |
|---|---|---|---|---|
| MA ladder | 12.8% | −16.1% | **0.79** | 0.51 |
| Buy and hold | 14.0% | −35.1% | 0.40 | **0.55** |
| IBS dip | 8.0% | −18.6% | 0.43 | 0.43 |

On QQQ the ladder earned nearly the buy-and-hold return with less than half the worst drop. On SPY nothing beat buy-and-hold. The IBS dip strategy's large returns in the video came from leverage and other markets; without leverage it earned 5–8% a year.

To add your own strategy, subclass `autotrader.strategies.base.Strategy`, then register it in `autotrader/strategies/__init__.py`. The `target(bars)` method returns, for each bar, the share of a full position to hold, from 0 (flat) to 1 (fully long). Set `fill = "close"` if it should trade at that bar's close instead of the next open. List its settings in `PARAMS` (each a `Param` with a range) so the dashboard, `--param` and the optimizer pick them up automatically.

## Scanner

The bot normally trades only the symbols in your list. The **Scanner** page (or `python -m autotrader scan`) checks a bigger list with your current strategy and ranks the symbols it would hold by **momentum**: how much they rose over the last 3, 6 or 12 months. Tap **Add** to put one in your Symbols list.

Lists:
- `etfs`: 38 ETFs covering US indexes, sectors, international markets, bonds, gold and oil.
- `large_caps`: 60 large US companies.
- `custom`: your own list, under `scanner: custom:` in `config.yaml`.

**Automatic rotation** (off by default) makes the bot ignore your Symbols list. On the first check of each month it holds the top `top_n` picks, split equally, and sells the ones it bought that dropped out of the top. Your strategy's exits still apply between months, and each position is capped at `max_total_exposure_pct / top_n`. It only sells positions it bought itself, never your other holdings. Stocks that cost more than your max-per-stock limit for one share are skipped.

Be realistic about it:
- On the ETF list (top 5, 12-month momentum, trend filter) it earned +13.4%/yr from 2021 to December 2026, with a worst drop of −26%. Buying and holding SPY earned +13.5%/yr with a worst drop of −24%.
- In 2015–2020 it earned almost nothing while SPY earned about 13%/yr. Its edge over buy-and-hold comes and goes.
- Backtests on `large_caps` look spectacular, but only because the list was chosen in 2026 and includes companies we now know became giants (survivorship bias). The app warns about this. Only the ETF list is a fair test.

## Smart money

The **Smart money** page (and the `smart-money` command) answers "what are the big players doing?" for a stock, using free public filings. Everything here is reported **with a delay**, so use it as background, not as a trading signal on its own.

| Source | What it shows | How fresh |
|---|---|---|
| **Company insiders** (SEC Form 4) | Open-market buys and sales by officers, directors and 10% owners, with sales under pre-scheduled 10b5-1 plans marked. Several insiders buying with their own money is the most meaningful pattern. | Filed within 2 business days |
| **Short sellers** (FINRA) | Shares sold short, change over about a month, the short share of all shares, days to cover (how crowded the short is), and the short share of daily volume. | Short interest twice a month, about 1–2 weeks late; short volume daily |
| **Largest institutions** (SEC Form 13F) | Of the largest 200 money managers by size (you can choose 50–300), how many hold the stock, how many bought, added, trimmed or sold out, the net change, and how many hold puts and calls on it. | Quarterly, filed up to 45 days after the quarter ends. The SEC's bulk files appear a few weeks after that, so this can be 3–5 months old. |

The page also shows **what the largest institutions are doing** across the market: their biggest net buys and sells, the most popular new positions, and the biggest increases in put options.

**Set up:**
1. Add your name and email to `.env`. The SEC requires this, and it's only sent to sec.gov:
   ```
   SEC_USER_AGENT="Jane Doe jane@example.com"
   ```
2. Click **Download latest data** on the Smart money page, or run `python -m autotrader smart-money --refresh`. This downloads the two newest quarterly 13F files from the SEC (about 100 MB each) and boils them down to about 20 MB in `state/smartmoney/`. It takes about a minute and briefly needs about 1 GB of memory. Click it again after each quarter's data comes out (in mid-March, June, September and December).

Insider and short data are fetched live when you look up a stock, and cached.

**Be aware:**
- **13F filings show only long positions**, never short sales. They're filed late, and the largest filers are mostly index funds and banks, whose changes partly reflect money moving in and out of index funds.
- **Puts are not always bets on a fall.** Institutions often hold them as a hedge against stock they own.
- **Raw 13F data has errors.** Some managers report values in the wrong units, or mix up shares and dollars. Filings whose prices don't match the market are left out (the page shows how many), and stock splits are adjusted for.
- **Corporate actions can look like trades.** A merger, spin-off or ticker change can make everyone "sell" one security and "buy" another; these are marked.
- **Ticker matching is approximate.** 13F filings identify stocks by CUSIP, not ticker. Common ETFs and dual-class stocks (GOOG/GOOGL, BRK-A/BRK-B) are mapped explicitly, and other stocks are matched by company name. If a stock with several share classes might be matched to the wrong one, the page says so. You can pin a stock to the right CUSIP in `config.yaml` under `smart_money: cusips:`.
- The "Leans bullish/bearish" label just counts rule-of-thumb signals. It's not a prediction.

### Congress trades

The **Congress trades** card on the Smart money page (or `python -m autotrader congress`) searches the stock trades that members of the US **House** reported. You can search by member name (any part, in any order, with suggestions as you type), by stock symbol, or both, and filter by buys or sells and period. Tap a member's name to see all of their trades. Looking up a stock also shows which members bought or sold it in the last 90 days.

- **Data:** the official Periodic Transaction Reports from the House Clerk (disclosures-clerk.house.gov). The first **Download** reads this year's and last year's reports, about 1,000 PDFs, in about a minute. Later downloads only fetch new reports.
- **Paper filings:** reports filed on paper are scanned images that can't be read automatically. The app links to them instead.
- **Reading the dates:** members have up to **45 days** to report a trade, so each row shows both the trade date and the filing date. Amounts are given only as ranges. A **?** marks a trade dated after it was reported, which is almost always a typo in the filing.
- **Use:** copying these trades hasn't reliably beaten the market. By law (5 U.S.C. 13107) these reports may not be used for commercial purposes, to set anyone's credit rating, or to solicit money. Personal research is fine.
- **Senate trades aren't included yet.** The Senate's site requires each person to accept those legal terms before searching.

## Brokers

Set `broker:` in `config.yaml`.

### `paper` (default)
This is a built-in simulator. It fills orders at the latest price plus slippage and saves your account to `state/paper_account.json`. To start over, delete that file.

### `public` (Public.com — official API)
```bash
python -m autotrader install-broker public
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
   python -m autotrader install-broker schwab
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

### `alpaca` (Alpaca — official API, paper trading included)
```bash
python -m autotrader install-broker alpaca
# In the Alpaca dashboard, create API keys (paper keys come from the Paper Trading view),
# then put them in .env as ALPACA_API_KEY and ALPACA_SECRET_KEY
```
With `alpaca.paper: true` (the default), the bot trades **Alpaca's paper account**, with no live-trading switches needed. Prices come from Alpaca's free IEX feed; set `ALPACA_DATA_FEED=sip` if you pay for the full feed. Real-money trading needs live keys, `alpaca.paper: false` and the live-trading switches described below. This adapter is tested against a mock of Alpaca's library, not yet against a real account, so try the paper account first.

### Vanguard — not supported
Vanguard doesn't offer an API for individual investors to trade. The only options are tools that control a web browser and log in to Vanguard's website with your password. They break whenever Vanguard changes its website, and they may go against Vanguard's terms. So Vanguard isn't included.

### `webull`
```bash
python -m autotrader install-broker webull
# put WEBULL_USERNAME / WEBULL_PASSWORD in .env
python -m autotrader webull-login     # enter the code Webull sends you
```
With `webull.paper: true` (the default), the bot trades **Webull's paper account**. Real-money trading also needs `webull.paper: false`, `WEBULL_TRADE_PIN` set in `.env`, and the live-trading switches described below.

### `robinhood`
```bash
python -m autotrader install-broker robinhood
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
| **Smart money** | Look up what company insiders, the largest institutions and short sellers are doing in a stock, and what the largest institutions bought and sold most last quarter. |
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

**Connect it to your bot with Tailscale (recommended).** [Tailscale](https://tailscale.com/download) is a free app that puts your computer and phone on a private, encrypted network, so the app works at home, at work or on mobile data, and nothing is opened to the internet.
1. Install Tailscale on the computer that runs the bot and on your phone, and log in to both with the same account.
2. *(Recommended)* In the [Tailscale admin console](https://login.tailscale.com/admin/dns), on the **DNS** page, turn on **MagicDNS** and **HTTPS Certificates**. This gives the bot a proper `https://` address.
3. Start the server with Tailscale:
   ```bash
   python -m autotrader serve --tailscale
   ```
   It prints the address and access token, for example:
   ```
   auto-trader dashboard:  https://my-pc.tail1234.ts.net
   access token:           ...
   ```
4. Open the app on your phone (with the Tailscale app connected), enter that address and the token, then tap **Connect**.

How it works: the server only listens on the computer itself (`127.0.0.1`), and `tailscale serve` passes requests from your own Tailscale devices to it over HTTPS. When the server stops, the Tailscale address is switched off again (add `--keep-tailscale-serve` to keep it). If HTTPS Certificates aren't turned on for your tailnet (`tailscale cert` then says "your Tailscale account does not support getting TLS certs"), `--tailscale` falls back to listening on the computer's Tailscale IP, and the address looks like `http://100.x.y.z:8000`. That address is still only reachable from your own Tailscale devices.

Tips:
- To keep the bot running when you close the terminal, run it as a service or in `tmux`/`screen`, and set your computer not to sleep.
- If the Tailscale command isn't on your PATH (common on Windows and macOS), set `TAILSCALE_CLI` to its full path.

**Same Wi-Fi only (without Tailscale):** run `python -m autotrader serve --host 0.0.0.0`, find the computer's local IP address (such as `192.168.1.20`), and enter `http://192.168.1.20:8000` in the app. Don't forward port 8000 on your router.

**Build it yourself:** install Node 20+, JDK 21 and Android Studio, then run:
```bash
cd mobile
npm install
npm run sync         # copies the dashboard into the Android project
npm run open         # opens Android Studio (or: npm run build:debug)
```

## Turning on real-money trading

Real orders are sent **only** when all three of these are true:
1. `broker` is `public`, `schwab` or `robinhood`, or `alpaca` or `webull` with `paper: false`.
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
  strategies/       SMA crossover, trend filter, MA ladder, RSI dip-buying, IBS dip, breakout, decay guard
  backtest.py       event-driven backtester and metrics
  optimize.py       compare-all and Optuna walk-forward optimizer
  risk.py           risk manager (limits, daily-loss halt, kill switch)
  engine.py         live/paper trading loop and trade journal
  brokers/          paper simulator, Public.com, Schwab, Alpaca, Robinhood, Webull
  smartmoney/       insiders (SEC Form 4), short interest (FINRA), institutions (SEC 13F)
  web/              web API (FastAPI), Tailscale helper and the dashboard UI (static/)
mobile/             Android app (Capacitor) that wraps the dashboard
.github/workflows/  CI: tests and Android APK build
tests/              unit tests (no network needed)
```
