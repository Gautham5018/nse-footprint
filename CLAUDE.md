# nse-footprint — CLAUDE.md

Real-time footprint / order-flow app with paper and live trading on Kite Connect. See README.md.

- Code: `backend/app/` (FastAPI + canvas UI in `static/`). Tests: `cd backend && pytest -q` — must pass before every push.
- Deploy: push to `main` → `.github/workflows/deploy.yml` → tests on GitHub → self-hosted runner (label `footprint`) on Lightsail host `nse-trading-agent-01` → `deploy/remote_deploy.sh` (health check, auto-rollback). Compose project `footprint`, joins the agent's `nta_default` network.
- Kite session: read-only from the trading agent's Postgres `kv['kite_session']` (one daily login). Never write to the agent's database.
- Do not touch `nse-orderflow-vpn-01` (3.6.12.14). Live orders originate from this host's registered static IP.
- Budget: no new AWS resources without asking (whole account ≤ ₹2,000/month).

Rules:
- Never fabricate market data. Synthetic ticks exist only in `FP_FEED=sim` (UI shows SIMULATED) and in tests.
- Aggressor side is estimated from ticks — keep that label in the UI.
- Never hardcode lot sizes, tick sizes or expiries — read them from the Kite instrument master.
- Live orders only after explicit LIVE + `GO LIVE`, with today's Kite session. Kill switch forces paper.
- Never widen stops, never average down, never force size up to one lot.
- Kite market data stays private (login required): no public dashboards.
