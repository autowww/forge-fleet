#!/usr/bin/env bash
# Register Granite app gateway for the host IBGW ingest PROCESS plugin.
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
UPSTREAM="${FORGE_MARKET_IBGW_INGEST_UPSTREAM:-http://127.0.0.1:${FORGE_MARKET_IBGW_INGEST_HOST_PORT:-19814}}"
PLUGIN_BEARER="${FORGE_MARKET_PLUGIN_TOKEN:-${FORGE_MARKET_PLUGIN_BEARER:-}}"

log() { printf 'register-ibgw-ingest-plugin-gateway: %s\n' "$*"; }
die() { log "ERROR: $*"; exit 1; }

[[ -n "$TOK" ]] || die "set FLEET_BEARER_TOKEN or FORGE_FLEET_BEARER_TOKEN"
[[ -n "$PLUGIN_BEARER" ]] || die "set FORGE_MARKET_PLUGIN_TOKEN for the upstream plugin"

log "PUT ${BASE}/v1/app-gateways/ibgw-ingest upstream=${UPSTREAM}"
curl -fsS -X PUT \
  -H "Authorization: Bearer ${TOK}" \
  -H "Content-Type: application/json" \
  -d "{\"upstream\":\"${UPSTREAM}\",\"inject_bearer\":true,\"upstream_bearer\":\"${PLUGIN_BEARER}\"}" \
  "${BASE}/v1/app-gateways/ibgw-ingest" | python3 -m json.tool
log "gateway registered"
