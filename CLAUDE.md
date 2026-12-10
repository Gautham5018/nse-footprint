# nse-footprint — CLAUDE.md

POC-break scanner, candle backtester and paper/live trading for NSE F&O stocks on Kite Connect (the old footprint app was replaced). See README.md.

- Code: `backend/app/` (FastAPI + canvas UI in `static/`). Strategy logic lives only in `strategy.py` + `risk.py` and is shared by `engine.py` (live) and `backtest.py`. Tests: `cd backend && pytest -q` — must pass before every push.
- Deploy: push to `main` → `.github/workflows/deploy.yml` → tests on GitHub → self-hosted runner (label `footprint`) on Lightsail host `nse-trading-agent-01` → `deploy/remote_deploy.sh` (health check, auto-rollback). Compose project `footprint`, joins the agent's `nta_default` network.
- Kite session: read-only from the trading agent's Postgres `kv['kite_session']` (one daily login). Never write to the agent's database.
- Do not touch `nse-orderflow-vpn-01` (3.6.12.14). Live orders originate from this host's registered static IP.
- Budget: no new AWS resources without asking (whole account ≤ ₹2,000/month).

Rules:
- Never fabricate market data. Synthetic ticks exist only in `FP_FEED=sim` (UI shows SIMULATED) and in tests.
- Backtested option prices are modelled (Black-Scholes) — keep the MODELLED label wherever they appear.
- No look-ahead: a signal may use only candles closed at or before its own close.
- Never hardcode lot sizes, tick sizes, strikes or expiries — read them from the Kite instrument master.
- Kite historical API: stay under 3 calls/second (shared limiter in `history.py`).
- Live orders only after explicit LIVE + `GO LIVE`, with today's Kite session. Kill switch forces paper.
- Never widen stops, never average down, never force size up to one lot.
- Kite market data stays private (login required): no public dashboards.
