# nse-footprint — real-time footprint, order-flow setups, paper → live trading

Private web app for NIFTY / BANKNIFTY futures and top F&O stocks on Kite Connect.
**No profit is guaranteed. Live orders go out only after you switch to LIVE and type `GO LIVE`.**

## What it does
- **Footprint chart** (1 / 3 / 5 / 15 min): sell × buy volume per price row, diagonal imbalances (≥3:1), POC, depth refills, delta and volume per bar, cumulative delta (CVD).
- **Depth**: 5-level ladder, total buy vs sell quantity.
- **Setups** (on closed bars, no look-ahead): absorption, stacked imbalance, delta divergence, exhaustion, initiative breakout. Optional OI filter for futures.
- **Execution**: Paper by default. Switch to Live any time (needs today's Kite login + `GO LIVE`). Manual (Take/Skip each signal, or Buy/Sell with a stop in rows) or Auto-trade.
- **Exits**: T1 = 1.5R books half (when size allows) and moves the stop to breakeven; T2 = 3R; square-off 15:15. Live positions get an exchange-side stop-limit (SL) order right after the fill.
- **Risk**: ₹ risk per trade sets size from the stop distance (never forced up to one lot), daily loss limit, max open positions, max trades/day, loss-streak lockout, 09:20–14:45 entry window, kill switch (flatten all, paper, entries blocked for the day).
- **Alerts**: sound + browser notification on every new signal (toggle "Alerts").
- **P&L**: daily / weekly / monthly totals, cumulative curve, win rate, profit factor, max drawdown — Paper, Live or All. Gross, before charges.
- **Journal**: every paper and live trade, win rate, average R and profit factor per setup — this is how the setups earn trust before live use.
- **Backtest**: replays recorded days through the same engine (setups, risk limits, paper fills, Auto-trade on). Pick days, setups, signal timeframe, risk per trade and daily loss limit. Results are labelled RECORDED-TICK BACKTEST.
- **Recorder**: every tick (with depth) saved to Parquet; replay any recorded day with `FP_FEED=replay FP_REPLAY_DATE=YYYY-MM-DD`.

## Data honesty
Kite streams snapshots (LTP, cumulative volume, 5-level depth), not a trade-by-trade tape with aggressor flags.
Buy/sell side is **estimated per tick** (price at/above the previous best ask = buy, at/below the previous best bid = sell, else tick rule).
Kite has no historical ticks or depth, so backtests run only on days this app has recorded (from the first live session onward); the list grows each trading day.
`FP_FEED=sim` runs synthetic ticks for testing the screen only; the UI shows a SIMULATED banner.

## Daily use
1. Log in to Kite once in the trading agent as usual. This app reads that day's session (read-only) and starts streaming automatically.
2. Open `https://footprint.<agent domain>` and sign in with the trading agent's username and password.

## Deploy (nse-trading-agent-01, alongside the trading agent)
One-time:
1. GitHub → this repo → Settings → Actions → Runners → **New self-hosted runner** → copy the token.
2. On the host (Lightsail browser SSH): `bash deploy/setup_runner.sh <TOKEN>`.
3. Merge the nse-trading-agent PR that adds the `footprint.{$APP_DOMAIN}` route to its Caddyfile.

After that, every push to `main` runs tests on GitHub, then deploys on the host with a health check and automatic rollback.
Settings are environment variables prefixed `FP_` (see `backend/app/config.py`); put host overrides in `/opt/footprint/deploy/overrides.env`.

## Develop
```
cd backend && pip install -r requirements.txt && pytest -q
FP_FEED=sim FP_DATA_DIR=/tmp/fp uvicorn app.main:app --port 8100   # open http://localhost:8100
```
