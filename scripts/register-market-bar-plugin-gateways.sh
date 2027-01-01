#!/usr/bin/env bash
# Register Mercury app gateways for Yahoo and TradingView GET plugins.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

if [[ -f "$ROOT/../forge-certificators/example-banks/forge-certificator-secrets.env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source "$ROOT/../forge-certificators/example-banks/forge-certificator-secrets.env"
  set +a
fi

CFG_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/forge-fleet"
if [[ -f "$CFG_DIR/forge-fleet.env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source "$CFG_DIR/forge-fleet.env"
  set +a
fi

BASE="${FORGE_FLEET_BASE_URL:-${FLEET_BASE_URL:-http://127.0.0.1:${FLEET_LOCAL_PORT:-18766}}}"
TOK="${FORGE_FLEET_BEARER_TOKEN:-${FLEET_BEARER_TOKEN:-}}"
YAHOO_UPSTREAM="${FORGE_MARKET_YAHOO_PLUGIN_UPSTREAM:-http://127.0.0.1:${FORGE_MARKET_YAHOO_PLUGIN_HOST_PORT:-19811}}"
TV_UPSTREAM="${FORGE_MARKET_TV_PLUGIN_UPSTREAM:-http://127.0.0.1:${FORGE_MARKET_TV_PLUGIN_HOST_PORT:-19812}}"

log() { printf 'register-market-bar-plugin-gateways: %s\n' "$*"; }
die() { log "ERROR: $*"; exit 1; }

[[ -n "$TOK" ]] || die "set FLEET_BEARER_TOKEN or FORGE_FLEET_BEARER_TOKEN"

register() {
  local slug="$1"
  local upstream="$2"
  log "PUT ${BASE}/v1/app-gateways/${slug} upstream=${upstream}"
  curl -fsS -X PUT \
    -H "Authorization: Bearer ${TOK}" \
    -H "Content-Type: application/json" \
    -d "{\"upstream\":\"${upstream}\",\"inject_bearer\":true,\"app_bearer_env\":\"FORGE_MARKET_PLUGIN_TOKEN\"}" \
    "${BASE}/v1/app-gateways/${slug}" | python3 -m json.tool
}

register market-bars-yahoo "$YAHOO_UPSTREAM"
register market-bars-tradingview "$TV_UPSTREAM"
log "gateways registered"
