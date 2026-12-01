#!/bin/bash
# ONE-TIME, on nse-trading-agent-01 (Lightsail browser SSH), as the ubuntu user:
#   curl -fsSL https://raw.githubusercontent.com/Gautham5018/nse-footprint/main/deploy/setup_runner.sh -o setup_runner.sh  (or paste it)
#   bash setup_runner.sh <RUNNER_TOKEN>
# Get RUNNER_TOKEN from GitHub: nse-footprint → Settings → Actions → Runners → New self-hosted runner (Linux x64).
# Installs a second runner (label: footprint) for this repo under the existing 'nta' user. The trading agent's runner is untouched.
set -euo pipefail
TOKEN="${1:?usage: setup_runner.sh <RUNNER_TOKEN>}"
sudo mkdir -p /opt/footprint/releases /opt/footprint/deploy /opt/footprint-runner
sudo chown -R nta:nta /opt/footprint /opt/footprint-runner
VER=$(curl -fsSL https://api.github.com/repos/actions/runner/releases/latest | jq -r .tag_name | tr -d v)
sudo -u nta bash -c "cd /opt/footprint-runner && curl -fsSL -o r.tgz https://github.com/actions/runner/releases/download/v$VER/actions-runner-linux-x64-$VER.tar.gz && tar xzf r.tgz && rm r.tgz && ./config.sh --unattended --url https://github.com/Gautham5018/nse-footprint --token $TOKEN --name footprint-01 --labels footprint --replace"
cd /opt/footprint-runner && sudo ./svc.sh install nta && sudo ./svc.sh start
echo "RUNNER_OK — push to main (or re-run the deploy workflow) to deploy."
