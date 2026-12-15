# nse-pocbreak (repo nse-footprint) — POC-break scanner, backtester and paper → live trading

Private web app for NSE F&O stocks on Kite Connect. It replaces the old footprint/order-flow app.
**No profit is guaranteed. Live orders go out only after you switch to LIVE and type `GO LIVE`.**

## The strategy
Per stock, per day, on closed candles of the signal timeframe (default 5 min):
1. A **dynamic fixed-range volume profile** is anchored at 09:15 and grows one candle at a time (each candle's volume spread evenly over its high–low rows). Its **POC** is the highest-volume row.
2. **Long:** in the first N candles (default 6 = 30 min) the stock falls 1.5–10% from the open. After that low, the first candle that **closes above the POC** (previous close below it) is the signal.
   **Short:** the mirror — an early rise, then the first close **below** the POC.
3. Filters: entry window (default 09:20–11:00), stop distance band (default 0.5–1.5%), optional strong-candle test.
4. **Shorts:** the break candle must close at least 0.75% **above EMA-20** (5-minute EMA carried over from previous days; `short_ema_gap_pct`, 0 = off; longs have an optional mirror, off by default).
5. Stop at the day's extreme so far (or fixed %, or ATR). **Short stops trigger only when a 5-minute candle closes above the stop** and exit at that close (wicks are ignored; a loss can exceed 1R). Live equity shorts also get an exchange SL 1R beyond as a safety net. Optional target, break-even, trailing; square-off 15:15.

The same code (`strategy.py`, `risk.py`) runs live and in the backtester, with no look-ahead.

## Screens
- **Live** — scanner of every F&O stock with its early move, current POC and setup state; candle chart with the FRVP histogram, POC, value area, signals and stops; signals with Take / Skip; open positions with live P&L and Exit; Paper/Live switch, Auto-trade, kill switch.
- **Trades & P&L** — daily/weekly/monthly net P&L, curve, stats by side × instrument × mode, trade list, signal log, events.
- **Backtest** — downloads ~6 months of real 5-minute Kite candles for all F&O stocks (incremental, refreshed after each close). Every strategy, exit, sizing and risk setting can be changed per run. Results: KPIs, curve, equity-vs-options on the same trades, signal funnel, breakdowns (side, entry time, stop distance, early move, exit reason, weekday, month, candle strength, best/worst stocks), trade log with CSV export, saved runs, "use these settings live".
  - **Alert-file backtest**: upload an alert CSV (Chartink export: `Date` like `05-11-2026 1:00 pm`, `Symbol`; ISO dates also work). Only those stocks and times are traded — entry at the open of the candle stamped with the alert time, using candles closed before it for filters and the stop — with all strategy, exit, sizing and risk settings applied. First alert per stock per day.
  - **Robustness tab** on every run: halves, week by week, net without the top 1/3/5/10 trades, longest losing run, and a seeded Monte Carlo (1,000 shuffles for drawdown/streaks, 1,000 resamples for the spread of net P&L and the chance of a loss).
- **Watchlist** — pre-market ranking of the F&O list by 5-day return vs NIFTY 50 (weakest 40% = PE candidates), previous day's range, trend vs SMA20/50, near-month futures OI change (short/long buildup, unwinding, covering; rollover days flagged). Built from daily data stored by the history download.
- **Journal → Daily check** — paper (or live) trades vs the backtest of the same days with the current settings: trades, net, difference, slippage cost, stocks traded in only one of them; CSV export.
- **Slippage tracker** — every fill vs the price the strategy assumes (signal close / stop / target / price at exit decision) and the bid-ask spread at entry; averages vs the backtest assumption, by exit reason, CSV. Stocks stream in FULL mode (best bid/ask) for this; `FP_STOCK_DEPTH=0` reverts to QUOTE mode.
- **NIFTY gate** (setting, default off): shorts only while NIFTY 50's last closed candle is below today's open (longs: above). Live uses 1-minute NIFTY candles; backtests use the stored NIFTY 50 history. No index data → no trade.
  - **Real option prices** (`Backtest option prices = kite`): option legs priced from Kite 1-minute candles of the contract the live engine would pick (cached in the store). Contracts that have already expired have no Kite history, so those trades get no option result and say so — nothing is modelled. Entry within 2 minutes of the signal or the contract counts as illiquid.
  - **Preset "FRVP PE options"** (PAPER only): buy 1 lot of the ATM PE, skip if one lot costs > ₹33k or the contract hasn't traded in 15 min, exit on the stock's stop / 15:15, premium safety stop −40%, premium trail from +20% keeping 60% of the best gain, 3 positions, −₹5,000 daily loss limit, real Kite option prices in backtests.
  - **Preset "FRVP PE final"** (Settings tab, PAPER mode only): short, alerts ≤10:00, EMA-20 gap 0.75–1.5%, rally <2%, stop = max(day high, +0.3%) on touch, hold to 15:15, ₹500 risk, 3 slots, −₹2,500 day stop, weakest 5-day stock first when signals share a candle.
- **Strategy settings** — the live rules (stored in the app database).

## Execution
- **Paper** (default): fills at the live quote (ask/bid for options, LTP ± slippage for equity), charges deducted.
- **Live**: equity as **MIS** with a marketable LIMIT entry and an exchange-side **SL** stop that follows the trailing stop; or **buy the ATM option** (CE for longs, PE for shorts, nearest monthly expiry ≥ N days away) with a protective SL on the premium. The app exits on the underlying's stop/target/square-off.
- Sizing: equity by margin × leverage (default ₹25,000 × 5) or by ₹ risk; options by premium budget, by matching the equity trade's delta, or fixed lots. A budget below one lot means no trade.
- Risk: total capital, max open positions, trades per day, daily loss, loss streak, entry window, kill switch (flatten all, paper, entries blocked for the day).

## Data honesty
- Backtest candles are real Kite data. **Backtested option prices are MODELLED** (Black-Scholes, IV = realised volatility × 1.15, floor 25%; current strike steps and lot sizes) because Kite has no history for expired contracts. Live and paper trades use real option quotes.
- When a candle touches both the stop and the target, the backtest assumes the stop.
- `FP_FEED=sim` runs synthetic ticks for testing the screen only; the UI shows a SIMULATED banner.

## Daily use
1. Log in to Kite once in the trading agent as usual. This app reads that session (read-only), loads the F&O universe from the instrument master, rebuilds today's candles if started late, and streams.
2. Open `https://footprint.<agent domain>` and sign in with the trading agent's username and password.

## Deploy (nse-trading-agent-01, alongside the trading agent)
Unchanged: push to `main` → tests on GitHub → self-hosted runner → `deploy/remote_deploy.sh` (health check, automatic rollback).
Settings are environment variables prefixed `FP_` (see `backend/app/config.py`); strategy defaults can also be set there, but the UI is the normal place. Host overrides go in `/opt/footprint/deploy/overrides.env`.
The app uses a new database file (`/data/pocbreak.db`); the old footprint database and tick recordings are left untouched in the volume.

## Develop
```
cd backend && pip install -r requirements.txt && pytest -q
FP_FEED=sim FP_SIM_SPEED=120 FP_DATA_DIR=/tmp/fp uvicorn app.main:app --port 8100   # open http://localhost:8100
```
