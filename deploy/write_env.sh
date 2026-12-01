#!/bin/bash
# Builds /opt/footprint/deploy/.env on the host from the trading agent's env (same Kite app, same login password).
# No new GitHub secrets needed. Never echoes secret values.
set -euo pipefail
NTA=/opt/nta/deploy/.env
[ -f "$NTA" ] || { echo "::error::$NTA not found — deploy nse-trading-agent first"; exit 1; }
get() { grep -E "^$1=" "$NTA" | head -1 | cut -d= -f2-; }
umask 077
mkdir -p /opt/footprint/deploy
LOCAL=/opt/footprint/deploy/.local
[ -f "$LOCAL" ] || echo "FP_SESSION_SECRET=$(openssl rand -hex 32)" > "$LOCAL"
{
  echo "APP_DOMAIN=$(get APP_DOMAIN)"
  echo "FP_FEED=kite"
  echo "FP_KITE_API_KEY=$(get NTA_KITE_API_KEY)"
  echo "FP_NTA_DATABASE_URL=postgresql+psycopg://nta:$(get DB_PASSWORD)@db/nta"
  echo "FP_APP_USERNAME=$(get NTA_APP_USERNAME)"
  echo "FP_APP_PASSWORD_HASH=$(get NTA_APP_PASSWORD_HASH)"
  cat "$LOCAL"
  # optional overrides kept on the host (risk limits, instruments), e.g. FP_RISK_PER_TRADE=2000
  [ -f /opt/footprint/deploy/overrides.env ] && cat /opt/footprint/deploy/overrides.env || true
} > /opt/footprint/deploy/.env
echo "env written"
