#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

for f in \
  "$ROOT/../forge-certificators/example-banks/forge-certificator-secrets.env" \
  "${HOME}/.config/forge-fleet/forge-fleet.env"; do
  if [[ -f "$f" ]]; then
    set -a
    # shellcheck disable=SC1090
    source "$f"
    set +a
  fi
done

export FLEET_ADMIN_BASE_URL="${FLEET_ADMIN_BASE_URL:-http://192.168.50.242:18767}"
export FLEET_BEARER_TOKEN="${FLEET_BEARER_TOKEN:-${FORGE_FLEET_BEARER_TOKEN:-}}"

if [[ ! -d node_modules/playwright ]]; then
  npm install
  npx playwright install chromium
fi

exec node "$ROOT/scripts/granite-local-network-playwright.mjs"