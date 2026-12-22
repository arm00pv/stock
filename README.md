# Apex Desk — Smart Stock Picker & Paper Trading Platform

A multi-factor stock screening, smart daily picking, and paper-trading desk platform built with Flask, `yfinance`, TradingView Lightweight Charts, and dual SQLite / MySQL storage.

## Key Capabilities

- **Multi-Factor Smart Stock Picker (`scoring.py`)**: Scores candidates on a transparent **0–100 composite scale** (with `A+`–`D` grades, signal tags, and factor breakdowns) across trend structure (SMA50/200, Golden Cross), momentum (RSI-14, MACD, multi-day streaks), liquidity/relative volume, fundamentals, and Marketaux news sentiment. Dividend categories are screened on yield quality (avoiding yield traps), payout sustainability, trend health, and volatility.
- **Dark-Mode Trading Desk UI (`templates/index.html`, `static/style.css`, `static/app.js`)**:
  - Live market tape (`SPY`, `QQQ`, `DIA`, `IWM`, `VIX`) and NYSE open/closed status.
  - Slide-over **Stock Inspector** with interactive candlestick + volume + SMA50/SMA200 charts, fundamentals, factor scorecards, and latest headlines.
  - **Interactive Screener** with category, scoring mode, sector, max price, and S&P 500 filters.
  - **Paper Trading Desk** with aggregated open positions, weighted-average cost basis, unrealized & realized P&L, sector allocation, stop-loss / take-profit alerts, sell-flag warnings, and a Buy/Sell/Deposit order ticket.
  - **Closed-Loop Performance & Alpha** tracking 7/30/90-day returns benchmarked against `SPY`.
- **Historical Strategy Backtester (`backtester.py`)**: Look-ahead-free walk-forward simulation over 6M–18M windows with configurable rebalance cadence, top-K holdings, minimum composite score, optional stop-loss/take-profit exits, Sharpe ratio, CAGR, max drawdown, profit factor, and dual-line equity curve vs. `SPY`.
- **Signal Alerts & Webhooks (`alerts.py`)**: Dispatches high-conviction daily picks, negative-sentiment sell flags, and trade executions to **Discord** embeds, **Telegram** bots, or generic JSON webhooks (Slack/n8n) with score thresholds and a delivery audit log.
- **Alpaca Paper / Live Broker (`broker.py`)**: Connects to Alpaca Markets (`paper-api.alpaca.markets` by default) to view real account equity/buying power, sync open positions, route market/limit/bracket orders, cancel orders, and close positions.
- **Dual Database Backend (`database.py`)**: Automatically uses **SQLite** (`stocks.db`) out of the box for local development with starter seed data, or **MySQL** in production when `DB_HOST` is configured, with idempotent schema auto-migration.
- **Secured Async Pipelines (`jobs.py`, `app.py`)**: All cron/n8n maintenance routes (`/api/run-scraper`, `/api/run-enrichment`, `/api/run-sentiment-analysis`, `/api/run-performance-tracker`) and `/api/trigger-investment/<portfolio>` enforce `X-API-Key` authentication and execute long-running jobs asynchronously in background threads with `job_runs` history logging.

## Quick Start (Local Development)

```bash
pip install -r requirements.txt
python app.py
```

By default (without `DB_HOST` set), the app initializes `stocks.db`, seeds starter tickers and a default watchlist, and runs on `http://127.0.0.1:5001`.

## Environment Variables (`.env`)

| Variable | Description |
| --- | --- |
| `DB_HOST`, `DB_USER`, `DB_PASSWORD`, `DB_NAME` | Optional MySQL connection (omit or set `DB_BACKEND=sqlite` for local SQLite) |
| `SCRAPER_API_KEY` | Required `X-API-Key` header for protected automation endpoints |
| `ALPHAVANTAGE_API_KEY` | Used by `scraper.py` (`LISTING_STATUS`) |
| `MARKETAUX_API_KEY` | Optional news sentiment API key (falls back to Yahoo Finance headlines when unset) |
| `DISCORD_WEBHOOK_URL` | Optional Discord webhook for automatic signal alerts |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | Optional Telegram bot credentials for signal alerts |
| `ALERT_WEBHOOK_URL` | Optional generic JSON webhook (Slack / n8n / Zapier) |
| `ALPACA_API_KEY`, `ALPACA_SECRET_KEY` | Optional Alpaca Markets API credentials |
| `ALPACA_PAPER` | Defaults to `true` (`paper-api.alpaca.markets`); set `false` only for live trading |
| `PORT` | Server port (default `5001`) |

## Running Tests

```bash
pytest
```

For production deployment with Gunicorn, Apache2, and MySQL automation schedules, see `DEPLOY.md`.
