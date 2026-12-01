#!/bin/bash
# Runs ON the host (self-hosted runner). Usage: remote_deploy.sh <release-id>
# Switch release -> compose up -> health check -> automatic rollback on failure.
set -euo pipefail
REL="$1"
cd /opt/footprint
PREV=$(readlink current || true)
cp deploy/.env "releases/$REL/deploy/.env"
ln -sfn "releases/$REL" current
cd current/deploy
healthy() { docker compose -p footprint exec -T footprint python -c \
  "import urllib.request,json;assert json.load(urllib.request.urlopen('http://localhost:8000/health',timeout=5))['status']=='ok'" >/dev/null 2>&1; }
docker compose -p footprint up -d --build --remove-orphans
for i in $(seq 1 40); do
  if healthy; then
    docker compose -p footprint ps
    echo "DEPLOY_OK $REL"
    keep_a=$(readlink -f /opt/footprint/current); keep_b=$(readlink -f "/opt/footprint/$PREV" 2>/dev/null || true)
    ls -1d /opt/footprint/releases/*/ 2>/dev/null | sed 's:/$::' | sort | head -n -4 | while read -r d; do
      [ "$(readlink -f "$d")" = "$keep_a" ] || [ "$(readlink -f "$d")" = "$keep_b" ] || rm -rf "$d"
    done
    docker image prune -f >/dev/null || true
    exit 0
  fi
  sleep 5
done
echo "HEALTH_FAILED $REL"; docker compose -p footprint logs --tail 80 footprint || true
if [ -n "$PREV" ] && [ -d "/opt/footprint/$PREV" ]; then
  echo "ROLLING_BACK_TO $PREV"; cd /opt/footprint && ln -sfn "$PREV" current && cd current/deploy
  docker compose -p footprint up -d --build --remove-orphans
fi
exit 1
