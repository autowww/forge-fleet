#!/usr/bin/env bash
# Register Fleet app gateway for Mercury cold storage (loopback :9798).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CFG_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/forge-fleet"
if [[ -f "$CFG_DIR/forge-fleet.env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source "$CFG_DIR/forge-fleet.env"
  set +a
fi

BASE="${FORGE_FLEET_BASE_URL:-${FLEET_BASE_URL:-http://127.0.0.1:${FLEET_LOCAL_PORT:-18766}}}"
TOK="${FORGE_FLEET_BEARER_TOKEN:-${FLEET_BEARER_TOKEN:-}}"
SERVICE_ID="${FORGE_COLD_GATEWAY_ID:-cold-storage}"
UPSTREAM="${FORGE_COLD_GATEWAY_UPSTREAM:-http://127.0.0.1:${FORGE_COLD_PORT:-9798}}"

log() { printf 'register-cold-storage-gateway: %s\n' "$*"; }
die() { log "ERROR: $*"; exit 1; }

[[ -n "$TOK" ]] || die "set FLEET_BEARER_TOKEN or FORGE_FLEET_BEARER_TOKEN"

log "PUT ${BASE}/v1/app-gateways/${SERVICE_ID} upstream=${UPSTREAM}"
curl -fsS -X PUT \
  -H "Authorization: Bearer ${TOK}" \
  -H "Content-Type: application/json" \
  -d "{\"upstream\":\"${UPSTREAM}\",\"inject_bearer\":false}" \
  "${BASE}/v1/app-gateways/${SERVICE_ID}" | python3 -m json.tool

log "gateway registered — health probe: ${BASE}/v1/app-gateways/${SERVICE_ID}/v1/health"
