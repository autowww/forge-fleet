#!/usr/bin/env bash
# Local Fleet rollout: build/start Market Studio compose stack and register managed service.
# No SSH — operators trigger via POST /v1/admin/forge-market-studio-rollout.
set -eEuo pipefail

FLEET_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=scripts/fleet-rollout-step.sh
source "${FLEET_ROOT}/scripts/fleet-rollout-step.sh"
FORGE_MARKET_ENV="${FORGE_MARKET_ENV:-prod}"
FORGE_MARKET_ROOT="${FORGE_MARKET_ROOT:-}"
COMPOSE_FILES="${FORGE_MARKET_COMPOSE_FILES:-compose.granite.yaml}"
if [[ "${FORGE_MARKET_ENV}" == "dev" ]]; then
  _role="${FORGE_HOST_ROLE:-}"
  if [[ -z "$_role" && -r /etc/forge/host-role ]]; then
    _role="$(tr -d '[:space:]' </etc/forge/host-role)"
  fi
  if [[ -z "$_role" ]]; then
    _role="$(hostname -s 2>/dev/null || true)"
  fi
  if [[ "$_role" == "mercury" ]]; then
    COMPOSE_FILES="${FORGE_MARKET_COMPOSE_FILES:-compose.mercury.yaml}"
    export FORGE_MARKET_REMOTE_POSTGRES=1
    export INCLUDE_STUDIO_UI="${INCLUDE_STUDIO_UI:-1}"
    export FORGE_MARKET_API_ONLY="${FORGE_MARKET_API_ONLY:-0}"
  fi
fi
FORGE_MARKET_SKIP_BUILD="${FORGE_MARKET_SKIP_BUILD:-0}"
# Fleet rollout request may pass FORGE_MARKET_BACKEND_VERSION; compose .env must not win.
_REQUESTED_BACKEND_VERSION="${FORGE_MARKET_BACKEND_VERSION:-}"

log() { printf 'rollout-forge-market-studio: %s\n' "$*"; }
die() { log "ERROR: $*"; exit 1; }

_resolve_rollout_service_id() {
  _rollout_python "
from fleet_server.market_studio_rollout_env import rollout_identity
import os
sid, _ = rollout_identity(os.environ.get('FORGE_MARKET_ENV','prod'))
print(sid)
"
}

_init_rollout_status() {
  _FLEET_SERVICE_ID="$(_resolve_rollout_service_id)"
  _LOG_PATH="${FLEET_FORGE_MARKET_STUDIO_ROLLOUT_LOG:-$HOME/.local/state/forge-fleet/rollout-logs/${_FLEET_SERVICE_ID}.log}"
  mkdir -p "$(dirname "$_LOG_PATH")"
  fleet_rollout_begin "${_FLEET_SERVICE_ID}" "${_LOG_PATH}"
}

_on_rollout_error() {
  local _exit=$?
  fleet_rollout_failed "${_CURRENT_STEP:-unknown}" \
    "Rollout failed at '${_CURRENT_STEP:-unknown}' (exit ${_exit})"
  exit "${_exit}"
}

FORGE_MARKET_ENV="${FORGE_MARKET_ENV:-prod}"

_rollout_python() {
  (cd "$FLEET_ROOT" && python3 -c "$1")
}

if [[ -z "${MARKET_STUDIO_ROOT:-}" ]]; then
  MARKET_STUDIO_ROOT="$(_rollout_python "
from pathlib import Path
from fleet_server.market_studio_rollout_env import compose_root_for_env
import os
print(compose_root_for_env(Path('${FLEET_ROOT}'), os.environ.get('FORGE_MARKET_ENV','prod')))
")"
fi
export MARKET_STUDIO_ROOT

resolve_forge_market_root() {
  if [[ -n "${FORGE_MARKET_ROOT}" && -f "${FORGE_MARKET_ROOT}/studio-server/studio_server.py" ]]; then
    printf '%s' "$FORGE_MARKET_ROOT"
    return 0
  fi
  local candidate
  for candidate in \
    "/home/administrator/forge-market" \
    "$FLEET_ROOT/../forge-market" \
    "$HOME/forge-market" \
    "$HOME/Code/forge-market"; do
    if [[ -f "$candidate/studio-server/studio_server.py" ]]; then
      printf '%s' "$candidate"
      return 0
    fi
  done
  return 1
}

compose() {
  if docker compose version &>/dev/null; then
    docker compose "$@"
  elif command -v docker-compose &>/dev/null; then
    docker-compose "$@"
  else
    log "ERROR: docker compose not available"
    return 127
  fi
}

_remediate_postgres_tuning_mount() {
  local root="$MARKET_STUDIO_ROOT"
  local mistaken="${root}/postgres-tuning.conf"
  if [[ -d "$mistaken" ]]; then
    log "WARN: removing mistaken directory $mistaken (compose expects a file mount)"
    rm -rf "$mistaken"
  fi
  local env_file="${root}/.env"
  [[ -f "$env_file" ]] || return 0
  local cur=""
  cur="$(grep -E '^FORGE_MARKET_PG_TUNING_CONF=' "$env_file" 2>/dev/null | head -1 | cut -d= -f2- || true)"
  if [[ -z "$cur" || "$cur" == "./postgres-tuning.conf" ]]; then
    if [[ -f "${root}/postgres-tuning.conf.disabled" ]]; then
      (cd "$root" && _persist_compose_env_key FORGE_MARKET_PG_TUNING_CONF ./postgres-tuning.conf.disabled)
      log "postgres PG-A tuning: pointed FORGE_MARKET_PG_TUNING_CONF at postgres-tuning.conf.disabled"
    fi
  fi
}

ensure_paths() {
  [[ -f "$MARKET_STUDIO_ROOT/compose.yaml" ]] || die "missing $MARKET_STUDIO_ROOT/compose.yaml"
  FORGE_MARKET_ROOT="$(resolve_forge_market_root)" || die "forge-market checkout missing (set FORGE_MARKET_ROOT or clone beside Fleet)"
  export FORGE_MARKET_ROOT
  log "using forge-market root $FORGE_MARKET_ROOT"
  _remediate_postgres_tuning_mount
  local tuning="${FORGE_MARKET_PG_TUNING_CONF:-./postgres-tuning.conf.disabled}"
  if [[ -f "$MARKET_STUDIO_ROOT/$tuning" || -f "$tuning" ]]; then
    : # mount target exists
  elif [[ "$tuning" == *disabled* ]]; then
    log "postgres PG-A tuning: disabled (default)"
  else
    log "WARN: FORGE_MARKET_PG_TUNING_CONF=$tuning not found beside compose — postgres mount may fail"
  fi
}

_persist_compose_env_key() {
  local key="$1"
  local val="${2:-}"
  [[ -n "$val" ]] || return 0
  if grep -q "^${key}=" .env 2>/dev/null; then
    sed -i "s|^${key}=.*|${key}=${val}|" .env
  else
    echo "${key}=${val}" >>.env
  fi
  export "${key}=${val}"
}

_persist_mercury_ibgw_bearer() {
  local data_dir="${FLEET_DATA_DIR:-$HOME/.local/state/forge-fleet}"
  local peers="$data_dir/etc/remote-peers.json"
  local bearer=""
  if [[ -f "$peers" ]]; then
    bearer="$(python3 - "$peers" <<'PY'
import json, sys
from pathlib import Path
doc = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
for row in doc.get("peers") or []:
    if str(row.get("id") or "") == "mercury":
        print(str(row.get("bearer_token") or "").strip())
        break
PY
)"
  fi
  _persist_compose_env_key FORGE_MARKET_PLUGIN_IBGW_URL "${FORGE_MARKET_PLUGIN_IBGW_URL:-https://mercury.forgedc.net/v1/app-gateways/ibgw}"
  _persist_compose_env_key FORGE_MARKET_PLUGIN_IBGW_INGEST_URL "${FORGE_MARKET_PLUGIN_IBGW_INGEST_URL:-http://host.docker.internal:19814}"
  if [[ -n "$bearer" ]]; then
    _persist_compose_env_key FORGE_MARKET_IBGW_PLUGIN_BEARER "$bearer"
    log "market studio Mercury IBGW bearer persisted (value not logged)"
  else
    log "WARN: mercury remote-peer bearer missing; Granite cannot call the Mercury IBGW gateway"
  fi
  _persist_compose_env_key FORGE_MARKET_IBGW_INGEST_BEARER "${FORGE_FLEET_BEARER_TOKEN:-${FLEET_BEARER_TOKEN:-}}"
}

_ensure_ibgw_ingest_plugin() {
  local dest="${FORGE_MARKET_IBGW_INGEST_ROOT:-$HOME/forge-market-plugins-ibgw-ingest}"
  local url="${FORGE_MARKET_IBGW_INGEST_GIT_URL:-https://github.com/autowww/forge-market-plugins-ibgw-ingest.git}"
  if [[ ! -d "$dest/.git" ]]; then
    log "cloning ibgw-ingest plugin into $dest"
    git clone "$url" "$dest" || {
      log "WARN: ibgw-ingest clone failed; Harvest will stay on the previous Studio path until the plugin is present"
      return 0
    }
  else
    git -C "$dest" fetch --prune origin || true
    git -C "$dest" pull --ff-only || log "WARN: ibgw-ingest pull failed"
  fi
  if [[ ! -x "$dest/.venv/bin/python" ]]; then
    python3 -m venv "$dest/.venv"
    "$dest/.venv/bin/pip" install -q pytest || true
  fi
  mkdir -p "$HOME/.config/systemd/user"
  if [[ -f "$dest/deploy/forge-market-plugins-ibgw-ingest.service" ]]; then
    sed "s|%h|$HOME|g" "$dest/deploy/forge-market-plugins-ibgw-ingest.service" > "$HOME/.config/systemd/user/forge-market-plugins-ibgw-ingest.service"
    systemctl --user daemon-reload || true
    systemctl --user enable --now forge-market-plugins-ibgw-ingest.service || log "WARN: ibgw-ingest unit failed to start"
  fi
  if [[ -x "$FLEET_ROOT/scripts/register-ibgw-ingest-plugin-gateway.sh" ]]; then
    FORGE_FLEET_BASE_URL="${FORGE_FLEET_BASE_URL:-http://127.0.0.1:${FLEET_LOCAL_PORT:-18766}}" \
      FORGE_MARKET_PLUGIN_TOKEN="${FORGE_MARKET_PLUGIN_TOKEN:-${FORGE_FLEET_BEARER_TOKEN:-}}" \
      "$FLEET_ROOT/scripts/register-ibgw-ingest-plugin-gateway.sh" || log "WARN: ibgw-ingest gateway register failed"
  fi
}

_scrub_fleet_env_skip_ui_build() {
  local env_file="${XDG_CONFIG_HOME:-$HOME/.config}/forge-fleet/forge-fleet.env"
  [[ -f "$env_file" ]] || return 0
  if [[ "${FORGE_MARKET_SKIP_UI_BUILD:-0}" == "1" ]]; then
    return 0
  fi
  if grep -q '^FORGE_MARKET_SKIP_UI_BUILD=' "$env_file" 2>/dev/null; then
    sed -i '/^FORGE_MARKET_SKIP_UI_BUILD=/d' "$env_file"
    log "removed FORGE_MARKET_SKIP_UI_BUILD from ${env_file} (studio-ui builds enabled by default)"
  fi
}

_persist_granite_env_key() {
  local file="$1"
  local key="$2"
  local val="${3:-}"
  [[ -n "$file" && -n "$val" ]] || return 0
  mkdir -p "$(dirname "$file")"
  if [[ -f "$file" ]] && grep -q "^${key}=" "$file" 2>/dev/null; then
    sed -i "s|^${key}=.*|${key}=${val}|" "$file"
  else
    echo "${key}=${val}" >>"$file"
  fi
}

_persist_granite_llm_loopback() {
  local gateway_port="${FORGE_GATEWAY_HOST_PORT:-18080}"
  local loopback_url="http://host.docker.internal:${gateway_port}/v1"
  if ! curl -fsS --connect-timeout 3 --max-time 10 "http://127.0.0.1:${gateway_port}/healthz" >/dev/null 2>&1; then
    log "skip LLM loopback persist (forge-gateway :${gateway_port} not healthy)"
    return 0
  fi
  log "persisting loopback LLM_BASE_URL=${loopback_url}"
  _persist_compose_env_key LLM_BASE_URL "$loopback_url"
  _persist_compose_env_key FORGE_MARKET_NARRATIVE_LLM_QUEUE "1"
  if [[ -n "${LLM_BEARER_TOKEN:-}" ]]; then
    _persist_compose_env_key LLM_API_KEY "${LLM_BEARER_TOKEN}"
  fi
  if [[ "$FORGE_MARKET_ENV" != "dev" && -n "${GRANITE_MARKET_ENV:-}" ]]; then
    _persist_granite_env_key "$GRANITE_MARKET_ENV" LLM_BASE_URL "$loopback_url"
    _persist_granite_env_key "$GRANITE_MARKET_ENV" FORGE_MARKET_NARRATIVE_LLM_QUEUE "1"
    if [[ -n "${LLM_BEARER_TOKEN:-}" ]]; then
      _persist_granite_env_key "$GRANITE_MARKET_ENV" LLM_API_KEY "${LLM_BEARER_TOKEN}"
    fi
  fi
}

# Persist /health release labels from the synced tree (FORGE_MARKET_SYNCED_GIT_SHA wins).
_persist_release_labels() {
  cd "$MARKET_STUDIO_ROOT"
  local git_sha12 backend_version
  git_sha12="$(_resolve_git_sha12)"
  if [[ -n "$git_sha12" ]]; then
    export FORGE_MARKET_GIT_SHA="$git_sha12"
    _persist_compose_env_key FORGE_MARKET_GIT_SHA "$git_sha12"
  fi
  local old_backend=""
  old_backend="$(grep -E '^FORGE_MARKET_BACKEND_VERSION=' .env 2>/dev/null | head -1 | cut -d= -f2- || true)"
  backend_version="$(_resolve_backend_version || true)"
  if [[ -n "$backend_version" ]]; then
    local src="toml"
    [[ -n "${_REQUESTED_BACKEND_VERSION:-}" ]] && src="request"
    log "backend_version ${old_backend:-?} -> ${backend_version} (source=${src})"
    export FORGE_MARKET_BACKEND_VERSION="$backend_version"
    _persist_compose_env_key FORGE_MARKET_BACKEND_VERSION "$backend_version"
  fi
}

_default_pgdata_volume() {
  _rollout_python "
from fleet_server.market_studio_rollout_env import volume_names
import os
pg, _ = volume_names(os.environ.get('FORGE_MARKET_ENV','prod'))
print(pg)
"
}

_default_appdata_volume() {
  _rollout_python "
from fleet_server.market_studio_rollout_env import volume_names
import os
_, app = volume_names(os.environ.get('FORGE_MARKET_ENV','prod'))
print(app)
"
}

_default_studio_host_port() {
  _rollout_python "
from fleet_server.market_studio_rollout_env import host_ports
import os
app, _ = host_ports(os.environ.get('FORGE_MARKET_ENV','prod'))
print(app)
"
}

_default_postgres_host_port() {
  _rollout_python "
from fleet_server.market_studio_rollout_env import host_ports
import os
_, pg = host_ports(os.environ.get('FORGE_MARKET_ENV','prod'))
print(pg)
"
}

# The HEAD of the build context wins over any inherited or previously persisted
# FORGE_MARKET_GIT_SHA. A stale value here mislabels the image and makes
# /health report a commit that is not the one running, which is the signal
# operators use to decide whether a rollout actually took effect.
_resolve_git_sha12() {
  local sha="${FORGE_MARKET_SYNCED_GIT_SHA:-}"
  if [[ -z "$sha" && -d "${FORGE_MARKET_ROOT}/.git" ]]; then
    sha="$(git -C "${FORGE_MARKET_ROOT}" rev-parse --short=12 HEAD 2>/dev/null || true)"
  fi
  if [[ -z "$sha" ]]; then
    sha="${FORGE_MARKET_GIT_SHA:-}"
  fi
  printf '%.12s' "$sha"
}

_resolve_backend_version() {
  # Request from Fleet rollout overrides synced toml. Never use a stale value from compose .env.
  if [[ -n "${_REQUESTED_BACKEND_VERSION:-}" ]]; then
    printf '%s' "$_REQUESTED_BACKEND_VERSION"
    return 0
  fi
  local toml="${FORGE_MARKET_ROOT}/studio-versions.toml"
  [[ -f "$toml" ]] || return 0
  python3 - "$toml" <<'PY'
import sys
import tomllib
from pathlib import Path

data = tomllib.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
print(str((data.get("backend") or {}).get("version") or "").strip())
PY
}

ensure_env_file() {
  cd "$MARKET_STUDIO_ROOT"
  CFG_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/forge-fleet"
  ENV_FILE="$CFG_DIR/forge-fleet.env"
  GRANITE_MARKET_ENV="$CFG_DIR/forge-market-granite.env"
  local pgdata_vol
  pgdata_vol="$(_default_pgdata_volume)"
  local studio_port postgres_port
  studio_port="$(_default_studio_host_port)"
  postgres_port="$(_default_postgres_host_port)"
  if [[ ! -f .env ]]; then
    if docker volume inspect "$pgdata_vol" &>/dev/null; then
      log "existing pgdata volume ($pgdata_vol) — seeding .env with stable compose defaults"
      if [[ "$FORGE_MARKET_ENV" == "dev" ]] && _mercury_dev_rollout; then
        cat >.env <<EOF
FORGE_MARKET_COMPOSE_PROJECT=forge-market-studio-dev
FORGE_MARKET_APP_CONTAINER=forge-market-app-dev
FORGE_MARKET_PG_RELAY_CONTAINER=forge-market-pg-relay-dev
FORGE_MARKET_APP_IMAGE=forge-market-app:studio
FORGE_MARKET_APPDATA_VOLUME=forge_market_studio_dev_data
FORGE_MARKET_REMOTE_POSTGRES=1
FORGE_MARKET_ROOT=${FORGE_MARKET_ROOT}
POSTGRES_USER=forge_market
POSTGRES_PASSWORD=forge_market_dev
POSTGRES_DB=forge_market
FORGE_MARKET_DATABASE_URL=postgresql://forge_market:forge_market_dev@pg-relay:5432/forge_market
FORGE_MARKET_STUDIO_HOST_PORT=${studio_port}
FORGE_MARKET_API_ONLY=0
INCLUDE_STUDIO_UI=1
FORGE_MARKET_PERIOD_COMPLETION_V3=1
FORGE_PG_RELAY_URL=wss://granite.forgedc.net/pg-relay
EOF
      elif [[ "$FORGE_MARKET_ENV" == "dev" ]]; then
        cat >.env <<EOF
FORGE_MARKET_COMPOSE_PROJECT=forge-market-studio-dev
FORGE_MARKET_PG_CONTAINER=forge-market-postgres-dev
FORGE_MARKET_APP_CONTAINER=forge-market-app-dev
FORGE_MARKET_APP_IMAGE=forge-market-app:studio
FORGE_MARKET_PGDATA_VOLUME=forge_market_studio_dev_pgdata
FORGE_MARKET_APPDATA_VOLUME=forge_market_studio_dev_data
FORGE_MARKET_ROOT=${FORGE_MARKET_ROOT}
POSTGRES_USER=forge_market
POSTGRES_PASSWORD=forge_market_dev
POSTGRES_DB=forge_market
FORGE_MARKET_DATABASE_URL=postgresql://forge_market:forge_market_dev@postgres:5432/forge_market
FORGE_MARKET_STUDIO_HOST_PORT=${studio_port}
FORGE_MARKET_POSTGRES_HOST_PORT=${postgres_port}
FORGE_MARKET_API_ONLY=1
FORGE_MARKET_PERIOD_COMPLETION_V3=1
INCLUDE_STUDIO_UI=0
EOF
      else
        cat >.env <<EOF
FORGE_MARKET_ROOT=${FORGE_MARKET_ROOT}
POSTGRES_USER=forge_market
POSTGRES_PASSWORD=forge_market_dev
POSTGRES_DB=forge_market
FORGE_MARKET_DATABASE_URL=postgresql://forge_market:forge_market_dev@postgres:5432/forge_market
FORGE_MARKET_STUDIO_HOST_PORT=${studio_port}
FORGE_MARKET_POSTGRES_HOST_PORT=${postgres_port}
FORGE_MARKET_API_ONLY=1
FORGE_MARKET_PERIOD_COMPLETION_V3=1
INCLUDE_STUDIO_UI=0
EOF
      fi
    elif _mercury_dev_rollout && [[ -f .env.mercury.example ]]; then
      cp .env.mercury.example .env
      log "created .env from .env.mercury.example — set FORGE_PG_RELAY_SECRET before start"
    elif [[ -f .env.example ]]; then
      cp .env.example .env
      log "created .env from .env.example — review secrets before production"
    else
      cat >.env <<EOF
FORGE_MARKET_ROOT=${FORGE_MARKET_ROOT}
POSTGRES_USER=forge_market
POSTGRES_PASSWORD=forge_market_dev
POSTGRES_DB=forge_market
FORGE_MARKET_DATABASE_URL=postgresql://forge_market:forge_market_dev@postgres:5432/forge_market
FORGE_MARKET_STUDIO_HOST_PORT=${studio_port}
FORGE_MARKET_POSTGRES_HOST_PORT=${postgres_port}
EOF
    fi
  fi
  if [[ -f "$ENV_FILE" ]]; then
    # shellcheck disable=SC1090
    set -a && source "$ENV_FILE" && set +a
  fi
  if [[ "$FORGE_MARKET_ENV" != "dev" && -f "$GRANITE_MARKET_ENV" ]]; then
    # shellcheck disable=SC1090
    set -a && source "$GRANITE_MARKET_ENV" && set +a
  fi
  _fleet_url_from_host="${FORGE_FLEET_BASE_URL:-}"
  _fleet_token_from_host="${FORGE_FLEET_BEARER_TOKEN:-${FLEET_BEARER_TOKEN:-}}"
  _root_override="${FORGE_MARKET_ROOT:-}"
  _dockerfile_override="${FORGE_MARKET_DOCKERFILE:-}"
  # shellcheck disable=SC1091
  set -a && source .env && set +a
  if [[ -n "${_REQUESTED_BACKEND_VERSION:-}" ]]; then
    export FORGE_MARKET_BACKEND_VERSION="$_REQUESTED_BACKEND_VERSION"
  else
    unset FORGE_MARKET_BACKEND_VERSION
  fi
  if [[ -n "$_root_override" ]]; then
    FORGE_MARKET_ROOT="$_root_override"
  else
    FORGE_MARKET_ROOT="$(resolve_forge_market_root)" || die "forge-market checkout missing (set FORGE_MARKET_ROOT)"
  fi
  export FORGE_MARKET_ROOT
  if [[ -n "$_dockerfile_override" ]]; then
    export FORGE_MARKET_DOCKERFILE="$_dockerfile_override"
  elif [[ "$FORGE_MARKET_ENV" == "dev" ]]; then
    export FORGE_MARKET_DOCKERFILE="$FLEET_ROOT/deploy/forge-market-studio-dev/Dockerfile.market-app"
  else
    export FORGE_MARKET_DOCKERFILE="$FLEET_ROOT/deploy/forge-market-studio/Dockerfile.market-app"
  fi
  if grep -q '^FORGE_MARKET_ROOT=' .env 2>/dev/null; then
    sed -i "s|^FORGE_MARKET_ROOT=.*|FORGE_MARKET_ROOT=${FORGE_MARKET_ROOT}|" .env
  else
    echo "FORGE_MARKET_ROOT=${FORGE_MARKET_ROOT}" >>.env
  fi
  if grep -q '^FORGE_MARKET_DOCKERFILE=' .env 2>/dev/null; then
    sed -i "s|^FORGE_MARKET_DOCKERFILE=.*|FORGE_MARKET_DOCKERFILE=${FORGE_MARKET_DOCKERFILE}|" .env
  else
    echo "FORGE_MARKET_DOCKERFILE=${FORGE_MARKET_DOCKERFILE}" >>.env
  fi
  _persist_compose_env_key FORGE_MARKET_SEC_CONTACT "${FORGE_MARKET_SEC_CONTACT:-}"
  if [[ "${FORGE_MARKET_HARVEST_CATCH_UP:-}" == "1" ]]; then
    export FORGE_MARKET_ASYNC_ROLLUP="${FORGE_MARKET_ASYNC_ROLLUP:-1}"
    export FORGE_MARKET_HARVEST_DERIVE_ON_UPLOAD="${FORGE_MARKET_HARVEST_DERIVE_ON_UPLOAD:-0}"
    export FORGE_MARKET_STUDIO_PRIORITY_WORKERS="${FORGE_MARKET_STUDIO_PRIORITY_WORKERS:-8}"
    log "harvest catch-up drain profile (derive-off upload, async rollup, priority workers)"
  fi
  for _harvest_tune_key in \
    FORGE_MARKET_ASYNC_ROLLUP \
    FORGE_MARKET_HARVEST_DERIVE_ON_UPLOAD \
    FORGE_MARKET_STUDIO_PRIORITY_WORKERS \
    FORGE_MARKET_STUDIO_HTTP_WORKERS \
    FORGE_MARKET_STUDIO_BOOTSTRAP_WORKERS \
    FORGE_MARKET_STUDIO_REMOTE_WORKERS \
    FORGE_MARKET_BAR_SOURCE_STAGE_HARVEST_BULK \
    FORGE_MARKET_UPSERT_CHUNK_SIZE \
    FORGE_MARKET_COMPUTE_MAX_WORKERS \
    FORGE_MARKET_COMPUTE_MAX_PARALLEL_BATCHES \
    FORGE_MARKET_DB_POOL_MAX \
    FORGE_MARKET_PG_TUNING_CONF \
    FORGE_MARKET_STUDIO_HTTP_PROCESSES \
    FORGE_MARKET_SEC_FIC_UI \
    FORGE_MARKET_SEC_FIC_ANALYZE; do
    if [[ -n "${!_harvest_tune_key:-}" ]]; then
      _persist_compose_env_key "$_harvest_tune_key" "${!_harvest_tune_key}"
    fi
  done
  if [[ -n "${FORGE_MARKET_APP_IMAGE:-}" ]]; then
    _persist_compose_env_key FORGE_MARKET_APP_IMAGE "${FORGE_MARKET_APP_IMAGE}"
  fi
  if docker volume inspect "$pgdata_vol" &>/dev/null; then
    if grep -q '^POSTGRES_PASSWORD=change-me' .env 2>/dev/null; then
      log "repair compose .env postgres credentials for existing pgdata volume"
      sed -i 's|^POSTGRES_PASSWORD=.*|POSTGRES_PASSWORD=forge_market_dev|' .env
      sed -i 's|^FORGE_MARKET_DATABASE_URL=.*|FORGE_MARKET_DATABASE_URL=postgresql://forge_market:forge_market_dev@postgres:5432/forge_market|' .env
    fi
  fi
  if [[ -f "/home/administrator/forge-market/studio-server/studio_server.py" ]]; then
    FORGE_MARKET_ROOT="/home/administrator/forge-market"
    export FORGE_MARKET_ROOT
    if grep -q '^FORGE_MARKET_ROOT=' .env 2>/dev/null; then
      sed -i "s|^FORGE_MARKET_ROOT=.*|FORGE_MARKET_ROOT=${FORGE_MARKET_ROOT}|" .env
    fi
  fi
  if [[ "$FORGE_MARKET_ENV" != "dev" ]]; then
    local v3_off=""
    if [[ -f "$GRANITE_MARKET_ENV" ]] && grep -qE '^FORGE_MARKET_PERIOD_COMPLETION_V3=0' "$GRANITE_MARKET_ENV" 2>/dev/null; then
      v3_off=1
    elif grep -qE '^FORGE_MARKET_PERIOD_COMPLETION_V3=0' .env 2>/dev/null; then
      v3_off=1
    fi
    if [[ -z "$v3_off" ]]; then
      _persist_compose_env_key FORGE_MARKET_PERIOD_COMPLETION_V3 "1"
      export FORGE_MARKET_PERIOD_COMPLETION_V3=1
    fi
    _persist_granite_llm_loopback
    if [[ -z "${FORGE_FLEET_BEARER_TOKEN:-}" && -n "${_fleet_token_from_host:-}" ]]; then
      export FORGE_FLEET_BEARER_TOKEN="${_fleet_token_from_host}"
    fi
    if [[ -z "${FORGE_FLEET_BEARER_TOKEN:-}" && -n "${FLEET_BEARER_TOKEN:-}" ]]; then
      export FORGE_FLEET_BEARER_TOKEN="${FLEET_BEARER_TOKEN}"
    fi
    if [[ -z "${FORGE_FLEET_BEARER_TOKEN:-}" ]]; then
      local fleet_env="${XDG_CONFIG_HOME:-$HOME/.config}/forge-fleet/forge-fleet.env"
      if [[ -f "$fleet_env" ]]; then
        local fleet_tok
        fleet_tok="$(grep -E '^(FORGE_FLEET_BEARER_TOKEN|FLEET_BEARER_TOKEN)=' "$fleet_env" | tail -n 1 | cut -d= -f2- | tr -d '"' | tr -d "'")"
        if [[ -n "$fleet_tok" ]]; then
          export FORGE_FLEET_BEARER_TOKEN="$fleet_tok"
        fi
      fi
    fi
    if [[ -z "${FORGE_FLEET_BASE_URL:-}" && -n "${_fleet_url_from_host:-}" ]]; then
      export FORGE_FLEET_BASE_URL="${_fleet_url_from_host}"
    fi
    _fleet_url="${FORGE_FLEET_BASE_URL:-http://host.docker.internal:18766}"
    _fleet_url="${_fleet_url//127.0.0.1/host.docker.internal}"
    _fleet_url="${_fleet_url//localhost/host.docker.internal}"
    # Fleet on Granite binds loopback only, so the Market container must call the public origin.
    if [[ "$_fleet_url" == *"host.docker.internal"* || "$_fleet_url" == *"127.0.0.1"* || "$_fleet_url" == *"localhost"* ]]; then
      _fleet_url="https://granite.forgedc.net"
    fi
    _persist_compose_env_key FORGE_FLEET_BASE_URL "${_fleet_url}"
    if [[ -n "${FORGE_FLEET_BEARER_TOKEN:-}" ]]; then
      _persist_compose_env_key FORGE_FLEET_BEARER_TOKEN "${FORGE_FLEET_BEARER_TOKEN}"
      log "market studio fleet auth persisted (bearer present, value not logged)"
    else
      log "WARN: FORGE_FLEET_BEARER_TOKEN unset; news extraction cannot queue from the studio container"
    fi
    # Ensure FORGE_MARKET_STUDIO_API_TOKEN is set (gateway bearer injection depends on it).
    if ! grep -q '^FORGE_MARKET_STUDIO_API_TOKEN=' .env 2>/dev/null || [[ "$(grep -E '^FORGE_MARKET_STUDIO_API_TOKEN=' .env | cut -d= -f2- | tr -d '"')" == "" ]]; then
      _new_studio_tok="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
      _persist_compose_env_key FORGE_MARKET_STUDIO_API_TOKEN "${_new_studio_tok}"
      log "FORGE_MARKET_STUDIO_API_TOKEN generated and persisted (value not logged)"
    else
      log "FORGE_MARKET_STUDIO_API_TOKEN already set in compose .env"
    fi
    _persist_mercury_ibgw_bearer
    _ensure_ibgw_ingest_plugin
    if [[ -z "${FORGE_MLX_BEARER:-}" ]]; then
      local mlx_env="${XDG_CONFIG_HOME:-$HOME/.config}/forge-mlx/forge-mlx.env"
      if [[ -f "$mlx_env" ]]; then
        local mlx_tok mlx_url
        mlx_tok="$(grep -E '^FORGE_MLX_BEARER=' "$mlx_env" | tail -n 1 | cut -d= -f2- | tr -d '"' | tr -d "'")"
        mlx_url="$(grep -E '^FORGE_MLX_BASE_URL=' "$mlx_env" | tail -n 1 | cut -d= -f2- | tr -d '"' | tr -d "'")"
        [[ -n "$mlx_tok" ]] && export FORGE_MLX_BEARER="$mlx_tok"
        [[ -n "$mlx_url" ]] && export FORGE_MLX_BASE_URL="$mlx_url"
      fi
    fi
    if [[ -n "${FORGE_MLX_BEARER:-}" ]]; then
      _persist_compose_env_key FORGE_MLX_BEARER "${FORGE_MLX_BEARER}"
      _persist_compose_env_key FORGE_MLX_BASE_URL "${FORGE_MLX_BASE_URL:-https://mlx.forgedc.net}"
      log "market studio MLX auth persisted (bearer present, value not logged)"
    else
      log "WARN: FORGE_MLX_BEARER unset; Storage cannot read MLX from the studio container"
    fi
  fi
}

_sync_kitchensink_for_ui_build() {
  local ks_root="$1"
  local ks_ref="${FORGE_MARKET_KITCHENSINK_GIT_REF:-master}"
  [[ -d "$ks_root/.git" ]] || return 1
  log "syncing forgesdlc-kitchensink at ${ks_root} (${ks_ref})"
  git -C "$ks_root" fetch --depth 1 origin "$ks_ref" 2>/dev/null \
    || git -C "$ks_root" fetch origin "$ks_ref" 2>/dev/null \
    || return 1
  git -C "$ks_root" reset --hard "origin/${ks_ref}" || return 1
}

_ensure_kitchensink_clone() {
  local ks_root="$1"
  local git_remote="${FORGE_MARKET_KITCHENSINK_GIT_REMOTE:-https://github.com/autowww/forgesdlc-kitchensink.git}"
  [[ -n "$ks_root" ]] || return 1
  if [[ -f "${ks_root}/react/ForgeRunHeader.tsx" ]]; then
    _sync_kitchensink_for_ui_build "$ks_root" || true
    return 0
  fi
  if [[ -d "$ks_root/.git" ]]; then
    if [[ ! -f "${ks_root}/react/ForgeRunHeader.tsx" ]]; then
      log "replacing incomplete kitchensink checkout at ${ks_root}"
      rm -rf "$ks_root"
    else
      _sync_kitchensink_for_ui_build "$ks_root" || log "WARN: kitchensink sync failed at ${ks_root}"
      [[ -f "${ks_root}/react/ForgeRunHeader.tsx" ]] && return 0
    fi
  fi
  if [[ -e "$ks_root" ]]; then
    log "WARN: kitchensink path ${ks_root} exists but is not a git checkout — skipping clone"
    return 1
  fi
  log "cloning forgesdlc-kitchensink into ${ks_root}"
  mkdir -p "$(dirname "$ks_root")"
  git clone --depth 1 --origin origin "$git_remote" "$ks_root" || return 1
}

_ensure_git_fallback_clone() {
  local fallback="$1"
  local git_remote="${FORGE_MARKET_GIT_REMOTE:-https://github.com/autowww/forge-market.git}"
  [[ -n "$fallback" ]] || return 1
  if [[ -d "$fallback/.git" ]]; then
    return 0
  fi
  if [[ -e "$fallback" ]]; then
    local backup="${fallback}.stale-$(date -u +%Y%m%dT%H%M%SZ)"
    log "replacing non-git forge-market path ${fallback} (backup ${backup})"
    mv "$fallback" "$backup" || return 1
  fi
  log "cloning forge-market into ${fallback} from ${git_remote}"
  mkdir -p "$(dirname "$fallback")"
  git clone --origin origin "$git_remote" "$fallback" || return 1
}

# An origin branch whose tip is exactly HEAD. Adopting it is safe because the
# tree does not change; it only makes the checkout trackable again. Guessing
# origin/HEAD instead would silently roll production back to a divergent branch.
_remote_branch_at_head() {
  local root="$1"
  git -C "$root" for-each-ref --format='%(refname)' --points-at HEAD refs/remotes/origin \
    2>/dev/null | grep -v '^refs/remotes/origin/HEAD$' | head -n 1 | sed 's#^refs/remotes/origin/##'
}

# `git pull` cannot infer a ref on a detached HEAD or a branch with no
# upstream, so it fails and the rollout would otherwise build the stale tree.
_git_pull_can_infer_ref() {
  local root="$1"
  git -C "$root" symbolic-ref -q HEAD >/dev/null 2>&1 || return 1
  git -C "$root" rev-parse --abbrev-ref --symbolic-full-name '@{upstream}' >/dev/null 2>&1 || return 1
}

_sync_git_tree() {
  local root="$1"
  local git_ref="${FORGE_MARKET_GIT_REF:-}"
  if [[ -z "$git_ref" ]] && ! _git_pull_can_infer_ref "$root"; then
    git_ref="$(_remote_branch_at_head "$root")"
    if [[ -z "$git_ref" ]]; then
      log "ERROR: ${root} is detached (or on a branch with no upstream) at $(git -C "$root" rev-parse --short HEAD 2>/dev/null) and no origin branch points at it"
      log "ERROR: set FORGE_MARKET_GIT_REF to the branch to deploy — refusing to guess a ref or build the stale tree"
      return 1
    fi
    log "detached HEAD in ${root} — origin/${git_ref} points at HEAD, adopting it"
  fi
  if [[ -n "$git_ref" ]]; then
    log "git fetch/checkout ${git_ref} in ${root}"
    git -C "$root" fetch --prune origin "$git_ref" || return 1
    git -C "$root" checkout -B forge-market-rollout "FETCH_HEAD" || return 1
    return 0
  fi
  log "git pull --ff-only in ${root}"
  git -C "$root" pull --ff-only
}

_repair_studio_static_permissions() {
  local root="$1"
  local static="${root}/studio-server/static/studio"
  [[ -e "$static" ]] || return 0
  local uid gid
  uid="$(id -u)"
  gid="$(id -g)"
  if chown -R "${uid}:${gid}" "$static" 2>/dev/null; then
    return 0
  fi
  if command -v sudo >/dev/null 2>&1 && sudo chown -R "${uid}:${gid}" "$static" 2>/dev/null; then
    return 0
  fi
  log "repair studio static permissions via docker (uid=${uid})"
  docker run --rm \
    -v "${root}/studio-server/static:/mnt/static" \
    alpine:3.20 \
    sh -c "chown -R ${uid}:${gid} /mnt/static/studio 2>/dev/null || chmod -R a+rwX /mnt/static/studio" \
    2>/dev/null || log "WARN: could not repair studio-server/static/studio permissions"
}

_rsync_forge_market_tree() {
  local src="$1"
  local dst="$2"
  local -a rsync_args=(-a)
  if [[ "${FORGE_MARKET_RSYNC_DELETE:-}" == "1" ]]; then
    _repair_studio_static_permissions "$dst"
    rsync_args+=(--delete)
  else
    log "rsync overlay (no --delete) — host-only paths under ${dst} are preserved"
  fi
  rsync "${rsync_args[@]}" \
    --exclude .git/ \
    --exclude /data/ \
    --exclude .venv/ \
    --exclude vendor/ \
    --exclude studio-ui/node_modules/ \
    --exclude desktop/node_modules/ \
    --exclude studio-server/static/studio/ \
    --exclude '__pycache__/' \
    --exclude '*.pyc' \
    "${src}/" "${dst}/"
}

# Sync a checkout and record the sha that will actually be deployed. The tree is
# rsync'd into FORGE_MARKET_ROOT with .git excluded, so that root's own .git
# keeps pointing at whatever it was before and cannot be trusted for the sha.
_sync_git_tree_or_die() {
  local root="$1"
  local label="$2"
  if [[ "${FORGE_MARKET_GIT_HARD_RESET:-0}" == "1" ]]; then
    log "hard reset ${root} before git sync (FORGE_MARKET_GIT_HARD_RESET=1)"
    git -C "$root" reset --hard
    git -C "$root" clean -fd
  fi
  if _sync_git_tree "$root"; then
    FORGE_MARKET_SYNCED_GIT_SHA="$(git -C "$root" rev-parse --short=12 HEAD 2>/dev/null || true)"
    export FORGE_MARKET_SYNCED_GIT_SHA
    return 0
  fi
  if [[ "${FORGE_MARKET_ALLOW_STALE_TREE:-0}" == "1" ]]; then
    log "WARN: ${label} git sync failed — using tree as-is (FORGE_MARKET_ALLOW_STALE_TREE=1)"
    return 0
  fi
  die "${label} git sync failed in ${root} — refusing to build a stale tree (set FORGE_MARKET_ALLOW_STALE_TREE=1 to override)"
}

sync_forge_market_checkout() {
  if [[ "${FORGE_MARKET_SKIP_GIT_SYNC:-0}" == "1" ]]; then
    log "skip git sync (FORGE_MARKET_SKIP_GIT_SYNC=1)"
    ensure_vendor_lcdl
    return 0
  fi
  ensure_vendor_lcdl
  local fallback="${FORGE_MARKET_GIT_FALLBACK_ROOT:-}"
  local git_ref="${FORGE_MARKET_GIT_REF:-}"
  local sync_src=""

  if [[ -z "$fallback" ]]; then
    for candidate in \
      "/home/administrator/Code/forge-market" \
      "$HOME/Code/forge-market" \
      "$FLEET_ROOT/../forge-market"; do
      if [[ -d "$candidate/.git" ]]; then
        fallback="$candidate"
        break
      fi
    done
  fi

  if [[ -n "$git_ref" ]]; then
    export FORGE_MARKET_RSYNC_DELETE="${FORGE_MARKET_RSYNC_DELETE:-1}"
    fallback="${fallback:-/home/administrator/Code/forge-market}"
    _ensure_git_fallback_clone "$fallback" || log "WARN: could not clone git fallback at ${fallback}"
    if [[ -d "$fallback/.git" ]]; then
      _sync_git_tree_or_die "$fallback" "forge-market fallback"
      sync_src="$fallback"
    fi
  elif [[ -d "${FORGE_MARKET_ROOT}/.git" ]]; then
    log "syncing git checkout at ${FORGE_MARKET_ROOT}"
    _sync_git_tree_or_die "${FORGE_MARKET_ROOT}" "forge-market"
    return 0
  fi

  if [[ -z "$sync_src" && -n "$fallback" && -d "$fallback/.git" ]]; then
    log "syncing fallback git checkout at ${fallback}"
    _sync_git_tree_or_die "$fallback" "forge-market fallback"
    sync_src="$fallback"
  fi

  if [[ -n "$sync_src" ]]; then
    if [[ "$(readlink -f "$sync_src" 2>/dev/null || printf '%s' "$sync_src")" == "$(readlink -f "${FORGE_MARKET_ROOT}" 2>/dev/null || printf '%s' "${FORGE_MARKET_ROOT}")" ]]; then
      log "forge-market deploy root matches git source ${sync_src}"
      return 0
    fi
    log "overlay ${FORGE_MARKET_ROOT} from git source ${sync_src}"
    mkdir -p "${FORGE_MARKET_ROOT}"
    _rsync_forge_market_tree "$sync_src" "${FORGE_MARKET_ROOT}"
    _sync_git_vendored_libraries "$sync_src" "${FORGE_MARKET_ROOT}"
    return 0
  fi

  log "forge-market root is not a git checkout — using tree as-is"
}

# Libraries forge-market commits under vendor/ (unlike forge-lcdl, which is staged
# from a sibling checkout). The tree overlay excludes vendor/, so copy these explicitly.
FORGE_MARKET_GIT_VENDORED=(forge-market-ecosystem)

_sync_git_vendored_libraries() {
  local src="$1"
  local dst="$2"
  local lib
  for lib in "${FORGE_MARKET_GIT_VENDORED[@]}"; do
    if [[ -d "${src}/vendor/${lib}" ]]; then
      log "syncing vendored ${lib} from ${src}"
      mkdir -p "${dst}/vendor/${lib}"
      rsync -a --delete --exclude '__pycache__/' --exclude '*.pyc' \
        "${src}/vendor/${lib}/" "${dst}/vendor/${lib}/"
    fi
  done
}

ensure_vendor_lcdl() {
  local vend="${FORGE_MARKET_ROOT}/vendor/forge-lcdl/src/forge_lcdl"
  if [[ -f "${vend}/__init__.py" ]]; then
    return 0
  fi
  local candidate
  for candidate in \
    "${FORGE_MARKET_ROOT}/../forge-lcdl/src" \
    "/home/administrator/Code/forge-lcdl/src" \
    "$HOME/Code/forge-lcdl/src" \
    "$FLEET_ROOT/../forge-lcdl/src"; do
    if [[ -f "${candidate}/forge_lcdl/__init__.py" ]]; then
      log "staging vendor forge-lcdl from ${candidate}"
      mkdir -p "${FORGE_MARKET_ROOT}/vendor/forge-lcdl"
      rsync -a "${candidate}/" "${FORGE_MARKET_ROOT}/vendor/forge-lcdl/src/"
      return 0
    fi
  done
  log "WARN: forge-lcdl vendor missing — market-app image may fail at runtime"
}

reconcile_postgres_password() {
  local pass="${POSTGRES_PASSWORD:-forge_market_dev}"
  [[ -n "$pass" ]] || return 0
  cd "$MARKET_STUDIO_ROOT"
  local -a files
  compose_file_args files
  log "reconcile postgres role password with compose .env"
  compose "${files[@]}" exec -T postgres \
    psql -U "${POSTGRES_USER:-forge_market}" -d postgres \
    -c "ALTER USER ${POSTGRES_USER:-forge_market} PASSWORD '${pass}';" \
    2>/dev/null || log "WARN: postgres password reconcile skipped (role may already match)"
}

_host_role() {
  local role="${FORGE_HOST_ROLE:-}"
  if [[ -z "$role" && -r /etc/forge/host-role ]]; then
    role="$(tr -d '[:space:]' </etc/forge/host-role)"
  fi
  if [[ -z "$role" ]]; then
    role="$(hostname -s 2>/dev/null || hostname || true)"
  fi
  printf '%s' "$role"
}

_mercury_dev_rollout() {
  [[ "${FORGE_MARKET_ENV}" == "dev" ]] || return 1
  local role
  role="$(_host_role)"
  [[ "$role" == "mercury" ]]
}

compose_file_args() {
  local -n out=$1
  if _mercury_dev_rollout; then
    out=(-f compose.mercury.yaml)
    return 0
  fi
  out=(-f compose.yaml)
  if [[ -n "$COMPOSE_FILES" ]]; then
    IFS=',' read -ra overlays <<<"$COMPOSE_FILES"
    for ov in "${overlays[@]}"; do
      ov="${ov#"${ov%%[![:space:]]*}"}"
      ov="${ov%"${ov##*[![:space:]]}"}"
      [[ -n "$ov" ]] || continue
      [[ -f "$ov" ]] || die "compose overlay missing: $ov"
      out+=(-f "$ov")
    done
  fi
}

_remote_postgres() {
  [[ "${FORGE_MARKET_REMOTE_POSTGRES:-0}" == "1" ]]
}

wait_postgres_ready() {
  if _remote_postgres; then
    local relay="${FORGE_MARKET_PG_RELAY_CONTAINER:-forge-market-pg-relay-dev}"
    log "waiting for Mercury pg-relay ${relay}"
    local attempt
    for attempt in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15; do
      if docker inspect "$relay" &>/dev/null && docker exec "$relay" python -c "import socket; s=socket.create_connection(('127.0.0.1',5432),2); s.close()" 2>/dev/null; then
        return 0
      fi
      sleep 2
    done
    die "pg-relay not ready after rollout start"
  fi
  local -a files
  compose_file_args files
  local pg_container="${FORGE_MARKET_PG_CONTAINER:-forge-market-postgres}"
  local pg_user="${POSTGRES_USER:-forge_market}"
  local pg_db="${POSTGRES_DB:-forge_market}"
  log "waiting for postgres health"
  local attempt
  for attempt in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15; do
    if docker inspect "$pg_container" &>/dev/null; then
      if docker exec "$pg_container" pg_isready -U "$pg_user" -d "$pg_db" 2>/dev/null; then
        return 0
      fi
    elif compose "${files[@]}" exec -T postgres \
      pg_isready -U "$pg_user" -d "$pg_db" \
      2>/dev/null; then
      return 0
    fi
    sleep 2
  done
  die "postgres not ready after rollout start"
}

build_market_app_image() {
  if [[ "${FORGE_MARKET_SKIP_BUILD:-0}" == "1" ]]; then
    log "skip docker build (FORGE_MARKET_SKIP_BUILD=1)"
    if [[ -n "${FORGE_MARKET_APP_IMAGE:-}" ]]; then
      log "using promoted image ${FORGE_MARKET_APP_IMAGE}"
      if ! docker image inspect "${FORGE_MARKET_APP_IMAGE}" &>/dev/null; then
        die "promoted image not present locally: ${FORGE_MARKET_APP_IMAGE}"
      fi
      local promoted_digest
      promoted_digest="$(docker image inspect --format='{{.Id}}' "${FORGE_MARKET_APP_IMAGE}" 2>/dev/null || true)"
      log "promoted image digest=${promoted_digest}"
    fi
    return 0
  fi
  cd "$MARKET_STUDIO_ROOT"
  if [[ -f "${FORGE_MARKET_ROOT}/studio-server/studio_server.py" ]]; then
    date -u +"%Y-%m-%dT%H:%M:%SZ" >"${FORGE_MARKET_ROOT}/.forge-deploy-stamp"
  fi
  local -a files
  compose_file_args files
  _persist_release_labels
  local git_sha12
  git_sha12="$(_resolve_git_sha12)"
  log "building market-app image (context $FORGE_MARKET_ROOT git_sha=${git_sha12:-unknown})"
  local -a build_cmd=(build market-app)
  if [[ "${FORGE_MARKET_DOCKER_BUILD_NO_CACHE:-}" == "1" ]]; then
    build_cmd=(build --no-cache market-app)
  fi
  if [[ -n "${FORGE_MARKET_GIT_SHA:-}" ]]; then
    build_cmd+=(--build-arg "FORGE_MARKET_GIT_SHA=${FORGE_MARKET_GIT_SHA}")
  fi
  if [[ -n "${FORGE_MARKET_BACKEND_VERSION:-}" ]]; then
    build_cmd+=(--build-arg "FORGE_MARKET_BACKEND_VERSION=${FORGE_MARKET_BACKEND_VERSION}")
  fi
  local reqs_hash
  reqs_hash="$(_requirements_fingerprint)"
  if [[ -n "$reqs_hash" ]]; then
    export FORGE_MARKET_REQS_HASH="$reqs_hash"
    build_cmd+=(--build-arg "FORGE_MARKET_REQS_HASH=${reqs_hash}")
  fi
  # Granite hosts may deny buildx state under ~/.docker (permission denied); classic build works.
  DOCKER_BUILDKIT="${DOCKER_BUILDKIT:-0}" COMPOSE_DOCKER_CLI_BUILD="${COMPOSE_DOCKER_CLI_BUILD:-0}" \
    compose "${files[@]}" "${build_cmd[@]}"
  local built_image="${FORGE_MARKET_APP_IMAGE:-forge-market-app:studio}"
  if [[ -n "$git_sha12" ]]; then
    local sha_tag="forge-market-app:${git_sha12}"
    log "tagging ${built_image} as ${sha_tag}"
    docker tag "$built_image" "$sha_tag"
    local image_digest
    image_digest="$(docker image inspect --format='{{.Id}}' "$sha_tag" 2>/dev/null || true)"
    log "built image ${sha_tag} digest=${image_digest}"
  fi
}

_compose_postgres_image() {
  local -a files=("$@")
  local image
  image="$(compose "${files[@]}" config --images 2>/dev/null | awk '/pgvector\/pgvector:/{print; exit}')"
  if [[ -z "$image" ]]; then
    image="$(awk '/^[[:space:]]*image:[[:space:]]*pgvector\/pgvector:/{print $2; exit}' "${MARKET_STUDIO_ROOT}/compose.yaml")"
  fi
  printf '%s' "$image"
}

start_postgres_service() {
  if _remote_postgres; then
    cd "$MARKET_STUDIO_ROOT"
    local -a files
    compose_file_args files
    log "starting Mercury pg-relay (Granite keeps DEV Postgres)"
    compose "${files[@]}" up -d pg-relay
    wait_postgres_ready
    return 0
  fi
  cd "$MARKET_STUDIO_ROOT"
  local -a files
  compose_file_args files
  local pg_container="${FORGE_MARKET_PG_CONTAINER:-forge-market-postgres}"
  local app_container="${FORGE_MARKET_APP_CONTAINER:-forge-market-app}"
  local desired_image desired_id running_id
  desired_image="$(_compose_postgres_image "${files[@]}")"
  if [[ -n "$desired_image" ]]; then
    log "pulling postgres image ${desired_image}"
    docker pull "$desired_image"
    desired_id="$(docker image inspect --format '{{.Id}}' "$desired_image")"
  fi
  if docker inspect "$pg_container" &>/dev/null; then
    running_id="$(docker inspect --format '{{.Image}}' "$pg_container")"
    if [[ -n "${desired_id:-}" && "$running_id" != "$desired_id" ]]; then
      log "recreating postgres container ${pg_container} for image change"
      if docker inspect "$app_container" &>/dev/null; then
        log "stopping market-app before postgres image recreate"
        docker stop "$app_container" 2>/dev/null || true
      fi
      compose "${files[@]}" up -d --no-deps --force-recreate postgres
    else
      log "postgres container ${pg_container} already exists — starting if stopped"
      docker start "$pg_container" 2>/dev/null || true
    fi
  else
    log "starting postgres service"
    compose "${files[@]}" up -d postgres
  fi
  wait_postgres_ready
  reconcile_postgres_password
}

_schema_migrate_enabled() {
  local raw="${FORGE_MARKET_RUN_SCHEMA_MIGRATE:-auto}"
  case "$(printf '%s' "$raw" | tr '[:upper:]' '[:lower:]')" in
    0 | false | no | off) return 1 ;;
    1 | true | yes | on | auto) return 0 ;;
    *) return 1 ;;
  esac
}

# The Dockerfile is part of the fingerprint: an ENV change there (PYTHONPATH for a
# vendored library) never reaches a source-only deploy, which keeps the old image.
_requirements_fingerprint() {
  local reqs="${FORGE_MARKET_ROOT}/studio-server/requirements.txt"
  if [[ ! -f "$reqs" ]]; then
    return 0
  fi
  local -a inputs=("$reqs")
  if [[ -f "${FORGE_MARKET_ROOT}/Dockerfile" ]]; then
    inputs+=("${FORGE_MARKET_ROOT}/Dockerfile")
  fi
  cat "${inputs[@]}" | md5sum | awk '{print $1}'
}

check_needs_image_rebuild() {
  if [[ "${FORGE_MARKET_SKIP_BUILD:-0}" == "1" ]]; then
    log "image rebuild skipped (FORGE_MARKET_SKIP_BUILD=1)"
    return 1
  fi
  local container="${FORGE_MARKET_APP_CONTAINER:-forge-market-app}"
  local current_hash target_hash
  current_hash="$(docker inspect "$container" \
    --format='{{index .Config.Labels "forge.market.reqs_hash"}}' 2>/dev/null || true)"
  target_hash="$(_requirements_fingerprint)"
  if [[ -n "$current_hash" && -n "$target_hash" && "$current_hash" == "$target_hash" ]]; then
    local container_env
    container_env="$(docker inspect "$container" --format='{{range .Config.Env}}{{println .}}{{end}}' 2>/dev/null || true)"
    if ! grep -qE '^FORGE_FLEET_BEARER_TOKEN=.+' <<<"$container_env"; then
      log "market-app missing Fleet bearer — image rebuild/restart required"
      return 0
    fi
    if grep -qE '^FORGE_FLEET_BASE_URL=.*(127\.0\.0\.1|localhost|host\.docker\.internal)' <<<"$container_env"; then
      log "market-app Fleet URL is not reachable from the container — image rebuild/restart required"
      return 0
    fi
    if [[ -n "${FORGE_MLX_BEARER:-}" ]] && ! grep -qE '^FORGE_MLX_BEARER=.+' <<<"$container_env"; then
      log "market-app missing MLX bearer — image rebuild/restart required"
      return 0
    fi
    log "reqs fingerprint unchanged (${target_hash}) — source-only deploy"
    return 1
  fi
  log "reqs fingerprint changed (${current_hash:-none} → ${target_hash:-unknown}) — image rebuild required"
  return 0
}

_studio_health_port() {
  printf '%s' "${FORGE_MARKET_STUDIO_HOST_PORT:-$(_default_studio_host_port)}"
}

# Every HTTP probe against the running studio must be bounded. A wedged
# market-app accepts the TCP connection but never answers, and a bare
# `curl -fsS` then blocks forever — the rollout stalls inside the drain /
# lifecycle guards until Fleet kills it at FLEET_FORGE_MARKET_STUDIO_ROLLOUT_TIMEOUT_SEC,
# which is exactly the state where a rollout is the only recovery path.
_studio_curl() {
  curl -fsS \
    --connect-timeout "${FORGE_MARKET_STUDIO_CURL_CONNECT_TIMEOUT_SEC:-3}" \
    --max-time "${FORGE_MARKET_STUDIO_CURL_TIMEOUT_SEC:-10}" \
    "$@"
}

precheck_schema_pending() {
  local raw="${FORGE_MARKET_RUN_SCHEMA_MIGRATE:-auto}"
  case "$(printf '%s' "$raw" | tr '[:upper:]' '[:lower:]')" in
    auto) ;;
    *) return 0 ;;
  esac
  local port pending
  port="$(_studio_health_port)"
  pending="$(_studio_curl "http://127.0.0.1:${port}/health" 2>/dev/null \
    | python3 -c 'import sys,json; d=json.load(sys.stdin); print(len(d.get("schema_online_pending") or []))' \
    2>/dev/null || echo "-1")"
  if [[ "$pending" == "0" ]]; then
    log "schema pre-check: nothing pending — skipping stop+migrate"
    export FORGE_MARKET_RUN_SCHEMA_MIGRATE=0
  elif [[ "$pending" == "-1" ]]; then
    log "schema pre-check: health unavailable — leaving migrate decision unchanged"
  else
    log "schema pre-check: ${pending} migration(s) pending"
    export FORGE_MARKET_RUN_SCHEMA_MIGRATE=1
  fi
}

pause_scheduler() {
  [[ "${FORGE_MARKET_PAUSE_SCHEDULER:-0}" == "1" ]] || return 0
  systemctl --user stop forge-market-granite-scheduler.timer 2>/dev/null || true
  log "granite scheduler paused"
}

resume_scheduler() {
  [[ "${FORGE_MARKET_PAUSE_SCHEDULER:-0}" == "1" ]] || return 0
  systemctl --user start forge-market-granite-scheduler.timer 2>/dev/null || true
  log "granite scheduler resumed"
}

_resolve_job_drain_mode() {
  local mode="${FORGE_MARKET_JOB_DRAIN_MODE:-auto}"
  case "$(printf '%s' "$mode" | tr '[:upper:]' '[:lower:]')" in
    off | pause | cancel) printf '%s' "$mode" ;;
    auto) printf '%s' "pause" ;;
    *) printf '%s' "off" ;;
  esac
}

pause_all_harvest_jobs() {
  local port timeout job_ids paused=0 elapsed=0
  port="$(_studio_health_port)"
  timeout="${FORGE_MARKET_JOB_PAUSE_TIMEOUT_SEC:-60}"
  job_ids="$(_studio_curl "http://127.0.0.1:${port}/api/prices/jobs?status=running" 2>/dev/null \
    | python3 -c 'import sys,json
jobs=json.load(sys.stdin).get("jobs",[]) if sys.stdin.readable() else []
for j in jobs:
    if str(j.get("status") or "").lower()=="running":
        print(j["job_id"])' \
    2>/dev/null || true)"
  if [[ -z "$job_ids" ]]; then
    log "no active harvest jobs"
    return 0
  fi
  while IFS= read -r jid; do
    [[ -n "$jid" ]] || continue
    _studio_curl -X POST "http://127.0.0.1:${port}/api/prices/jobs/${jid}/pause" 2>/dev/null || true
    log "pause requested: job ${jid}"
    paused=1
  done <<<"$job_ids"
  [[ "$paused" == "1" ]] || return 0
  while (( elapsed < timeout )); do
    local still_running
    still_running="$(_studio_curl "http://127.0.0.1:${port}/api/prices/jobs?status=running" 2>/dev/null \
      | python3 -c 'import sys,json
jobs=json.load(sys.stdin).get("jobs",[])
print(sum(1 for j in jobs if str(j.get("status") or "").lower()=="running"))' \
      2>/dev/null || echo 0)"
    if [[ "$still_running" == "0" ]]; then
      log "all harvest jobs paused (SQL committed)"
      return 0
    fi
    log "waiting for ${still_running} harvest job(s) to reach safe checkpoint... (${elapsed}s)"
    sleep 2
    elapsed=$((elapsed + 2))
  done
  log "WARN: pause timeout after ${timeout}s — jobs may be mid-batch"
}

cancel_harvest_subprocesses() {
  local port job_ids
  port="$(_studio_health_port)"
  job_ids="$(_studio_curl "http://127.0.0.1:${port}/api/prices/jobs?status=paused" 2>/dev/null \
    | python3 -c 'import sys,json
for j in json.load(sys.stdin).get("jobs",[]):
    if str(j.get("status") or "").lower()=="paused":
        print(j["job_id"])' \
    2>/dev/null || true)"
  while IFS= read -r jid; do
    [[ -n "$jid" ]] || continue
    _studio_curl -X POST "http://127.0.0.1:${port}/api/prices/jobs/${jid}/cancel" 2>/dev/null || true
    log "cancelled harvest subprocess: job ${jid}"
  done <<<"$job_ids"
}

resume_paused_harvest_jobs() {
  local port timeout elapsed job_ids
  port="$(_studio_health_port)"
  timeout=30
  elapsed=0
  while (( elapsed < timeout )); do
    _studio_curl "http://127.0.0.1:${port}/health" 2>/dev/null | grep -q forge-market-studio && break
    sleep 2
    elapsed=$((elapsed + 2))
  done
  job_ids="$(_studio_curl "http://127.0.0.1:${port}/api/prices/jobs?status=paused" 2>/dev/null \
    | python3 -c 'import sys,json
for j in json.load(sys.stdin).get("jobs",[]):
    if str(j.get("status") or "").lower()=="paused":
        print(j["job_id"])' \
    2>/dev/null || true)"
  while IFS= read -r jid; do
    [[ -n "$jid" ]] || continue
    _studio_curl -X POST "http://127.0.0.1:${port}/api/prices/jobs/${jid}/resume" 2>/dev/null || true
    log "resumed harvest job ${jid}"
  done <<<"$job_ids"
}

drain_enrichment_jobs() {
  local port timeout elapsed running
  port="$(_studio_health_port)"
  timeout="${FORGE_MARKET_JOB_DRAIN_TIMEOUT_SEC:-30}"
  elapsed=0
  while (( elapsed < timeout )); do
    running="$(_studio_curl "http://127.0.0.1:${port}/api/pipeline/telemetry" 2>/dev/null \
      | python3 -c 'import sys,json; d=json.load(sys.stdin); print(d.get("jobs",{}).get("market_bars_running",0))' \
      2>/dev/null || echo 0)"
    if [[ "$running" == "0" ]]; then
      return 0
    fi
    log "waiting for enrichment: ${running} running (${elapsed}s / ${timeout}s)"
    sleep 3
    elapsed=$((elapsed + 3))
  done
  log "WARN: enrichment drain timeout — will be recovered as failed on next start"
}

_lifecycle_prepare_studio() {
  local port="${FORGE_MARKET_STUDIO_HOST_PORT:-19792}"
  if ! _studio_curl -X POST "http://127.0.0.1:${port}/api/lifecycle/prepare-stop" \
    -H "Content-Type: application/json" \
    -d '{"reason":"market_studio_rollout","mode":"upgrade"}' >/dev/null 2>&1; then
    log "WARN: lifecycle prepare-stop unreachable on :${port} — studio may be wedged; continuing rollout"
  fi
}

_lifecycle_wait_studio() {
  local port timeout elapsed
  port="${FORGE_MARKET_STUDIO_HOST_PORT:-19792}"
  timeout="${FORGE_MARKET_LIFECYCLE_WAIT_SEC:-45}"
  elapsed=0
  local unreachable=0
  while (( elapsed < timeout )); do
    local body allowed
    if ! body="$(_studio_curl "http://127.0.0.1:${port}/api/lifecycle/stop-readiness" 2>/dev/null)"; then
      unreachable=$((unreachable + 1))
      # Two consecutive bounded probes with no answer means the studio is not
      # going to drain anything — stop waiting and let the restart recover it.
      if (( unreachable >= 2 )); then
        log "WARN: lifecycle stop-readiness unreachable on :${port} — studio wedged; continuing rollout"
        return 0
      fi
      log "waiting for studio lifecycle stop-readiness (${elapsed}s / ${timeout}s, probe failed)"
      sleep 3
      elapsed=$((elapsed + 3))
      continue
    fi
    unreachable=0
    allowed="$(printf '%s' "$body" \
      | python3 -c 'import sys,json; print("1" if json.load(sys.stdin).get("stop_allowed") else "0")' \
      2>/dev/null || echo 0)"
    if [[ "$allowed" == "1" ]]; then
      log "lifecycle stop-readiness clear"
      return 0
    fi
    log "waiting for studio lifecycle stop-readiness (${elapsed}s / ${timeout}s)"
    sleep 3
    elapsed=$((elapsed + 3))
  done
  log "WARN: lifecycle wait timeout — continuing rollout"
}

_apply_job_drain_guards() {
  local mode
  mode="$(_resolve_job_drain_mode)"
  _lifecycle_prepare_studio
  if [[ "$mode" == "off" ]]; then
    log "job drain mode off — skipping harvest/enrichment guards"
    _lifecycle_wait_studio
    return 0
  fi
  fleet_rollout_step "pause_jobs" "Pausing harvest jobs"
  pause_all_harvest_jobs
  if [[ "$mode" == "cancel" ]]; then
    cancel_harvest_subprocesses
  fi
  fleet_rollout_step "drain_enrichment" "Draining enrichment jobs"
  drain_enrichment_jobs
  _lifecycle_wait_studio
}

_resolve_kitchensink_root() {
  if [[ -n "${FORGE_MARKET_KITCHENSINK_ROOT:-}" && -f "${FORGE_MARKET_KITCHENSINK_ROOT}/react/ForgeRunHeader.tsx" ]]; then
    printf '%s' "$(cd "${FORGE_MARKET_KITCHENSINK_ROOT}" && pwd)"
    return 0
  fi
  local fm_root="${FORGE_MARKET_ROOT:-}"
  local fallback="${FORGE_MARKET_GIT_FALLBACK_ROOT:-}"
  local d
  for d in \
    "${fm_root}/../forgesdlc-kitchensink" \
    "${fallback}/../forgesdlc-kitchensink" \
    "/home/administrator/Code/forgesdlc-kitchensink" \
    "/home/administrator/forgesdlc-kitchensink" \
    "$HOME/Code/forgesdlc-kitchensink" \
    "$HOME/forgesdlc-kitchensink"; do
    if [[ -n "$d" && -f "${d}/react/ForgeRunHeader.tsx" ]]; then
      printf '%s' "$(cd "$d" && pwd)"
      return 0
    fi
  done
  return 1
}

_activate_node_for_ui_build() {
  if command -v npm >/dev/null 2>&1; then
    return 0
  fi
  local nvm_sh="${NVM_DIR:-$HOME/.nvm}/nvm.sh"
  if [[ -f "$nvm_sh" ]]; then
    # shellcheck source=/dev/null
    . "$nvm_sh"
    nvm use default >/dev/null 2>&1 || nvm use node >/dev/null 2>&1 || true
  fi
  if command -v npm >/dev/null 2>&1; then
    return 0
  fi
  for d in /usr/local/bin /usr/bin "${HOME}/.local/bin"; do
    if [[ -x "${d}/npm" ]]; then
      export PATH="${d}:${PATH}"
      return 0
    fi
  done
  return 1
}

# studio-ui imports new KS primitives straight from this checkout, so an existing
# clone must track origin or the vite build fails on missing files. Dirty trees
# are left alone so a developer checkout never loses local work.
_refresh_resolved_kitchensink() {
  local ks_root="$1"
  [[ "${FORGE_MARKET_KITCHENSINK_SYNC:-1}" == "1" ]] || return 0
  [[ -d "${ks_root}/.git" || -f "${ks_root}/.git" ]] || return 0
  if [[ -n "$(git -C "$ks_root" status --porcelain --untracked-files=no 2>/dev/null)" ]]; then
    log "WARN: kitchensink ${ks_root} has local changes — skipping sync (studio-ui build may miss new primitives)"
    return 0
  fi
  _sync_kitchensink_for_ui_build "$ks_root" || log "WARN: kitchensink sync failed at ${ks_root}"
}

_build_studio_ui_static() {
  local ui="${FORGE_MARKET_ROOT}/studio-ui"
  local static_index="${FORGE_MARKET_ROOT}/studio-server/static/studio/index.html"
  [[ -f "${ui}/package.json" ]] || return 0
  if [[ "${FORGE_MARKET_SKIP_UI_BUILD:-0}" == "1" ]]; then
    log "skip studio-ui build (FORGE_MARKET_SKIP_UI_BUILD=1)"
    return 0
  fi
  _activate_node_for_ui_build || true
  local resolved_ks
  if resolved_ks="$(_resolve_kitchensink_root)"; then
    _refresh_resolved_kitchensink "$resolved_ks"
  else
    for candidate in \
      "/home/administrator/Code/forgesdlc-kitchensink" \
      "/home/administrator/forgesdlc-kitchensink" \
      "$(dirname "${FORGE_MARKET_ROOT}")/forgesdlc-kitchensink"; do
      if [[ -n "$candidate" ]]; then
        _ensure_kitchensink_clone "$candidate" || true
      fi
    done
  fi
  log "building studio-ui → studio-server/static/studio/"
  local install_cmd="npm install --no-audit --no-fund"
  if [[ -f "${ui}/package-lock.json" ]]; then
    install_cmd="npm ci --no-audit --no-fund --prefer-offline"
  fi
  if command -v npm >/dev/null 2>&1; then
    (
      cd "$ui"
      eval "$install_cmd"
      npm run build
    )
  else
    local node_image="${FORGE_MARKET_UI_BUILD_IMAGE:-node:22-bookworm-slim}"
    local ks_root docker_ks_mount=()
    log "npm not on PATH — building studio-ui via docker (${node_image})"
    if ks_root="$(_resolve_kitchensink_root)"; then
      log "docker UI build: mount kitchensink ${ks_root} → /forgesdlc-kitchensink"
      docker_ks_mount=(-v "${ks_root}:/forgesdlc-kitchensink:ro")
    else
      log "WARN: forgesdlc-kitchensink/react not found — set FORGE_MARKET_KITCHENSINK_ROOT if vite build fails"
    fi
    docker run --rm \
      -v "${FORGE_MARKET_ROOT}:/work" \
      "${docker_ks_mount[@]}" \
      -w /work/studio-ui \
      "$node_image" \
      bash -lc "${install_cmd} && npm run build"
  fi
  [[ -f "$static_index" ]] || die "studio-ui build did not produce ${static_index}"
}

source_deploy() {
  local container="${FORGE_MARKET_APP_CONTAINER:-forge-market-app}"
  [[ -f "${FORGE_MARKET_ROOT}/studio-server/studio_server.py" ]] || die "forge-market root missing for source deploy"
  _build_studio_ui_static
  cd "$MARKET_STUDIO_ROOT"
  _persist_release_labels
  local -a files
  compose_file_args files
  log "source-only deploy: recreating ${container} with synced release labels"
  compose "${files[@]}" up -d --no-deps --force-recreate market-app
  log "copying src/, config/, studio-server/, lmeta/, and tools/ into ${container}"
  docker cp "${FORGE_MARKET_ROOT}/src/." "${container}:/app/src/"
  docker cp "${FORGE_MARKET_ROOT}/config/." "${container}:/app/config/"
  docker cp "${FORGE_MARKET_ROOT}/studio-server/." "${container}:/app/studio-server/"
  # Runtime-read trees outside src/: lmeta flows drive SEC ingest waves and
  # tools/ hosts the detached workers studio_server spawns. Leaving them at the
  # image's build-time copy made flow fixes silently no-op until a reqs change
  # forced an image rebuild.
  for extra in lmeta tools; do
    if [[ -d "${FORGE_MARKET_ROOT}/${extra}" ]]; then
      docker cp "${FORGE_MARKET_ROOT}/${extra}/." "${container}:/app/${extra}/"
    fi
  done
  local lib
  for lib in "${FORGE_MARKET_GIT_VENDORED[@]}"; do
    if [[ -d "${FORGE_MARKET_ROOT}/vendor/${lib}" ]]; then
      docker cp "${FORGE_MARKET_ROOT}/vendor/${lib}" "${container}:/app/vendor/"
    fi
  done
  if [[ -f "${FORGE_MARKET_ROOT}/studio-versions.toml" ]]; then
    docker cp "${FORGE_MARKET_ROOT}/studio-versions.toml" "${container}:/app/studio-versions.toml"
  fi
  log "restarting market-app process"
  docker restart "$container"
  _ensure_app_on_postgres_network
}

_resolve_migrate_image() {
  local image="${FORGE_MARKET_APP_IMAGE:-forge-market-app:studio}"
  local git_sha12
  git_sha12="$(_resolve_git_sha12)"
  if [[ -n "$git_sha12" ]]; then
    local sha_tag="forge-market-app:${git_sha12}"
    if docker image inspect "$sha_tag" &>/dev/null; then
      printf '%s' "$sha_tag"
      return 0
    fi
  fi
  if docker image inspect "$image" &>/dev/null; then
    printf '%s' "$image"
    return 0
  fi
  die "market-app image missing for schema migrate: ${image}"
}

_postgres_docker_network() {
  if _remote_postgres; then
    local relay="${FORGE_MARKET_PG_RELAY_CONTAINER:-forge-market-pg-relay-dev}"
    local network
    network="$(docker inspect "$relay" --format '{{range $name, $_ := .NetworkSettings.Networks}}{{$name}}{{end}}' 2>/dev/null || true)"
    [[ -n "$network" ]] || die "pg-relay container ${relay} has no docker network"
    printf '%s' "$network"
    return 0
  fi
  local pg_container="${FORGE_MARKET_PG_CONTAINER:-forge-market-postgres}"
  local network
  network="$(docker inspect "$pg_container" --format '{{range $name, $_ := .NetworkSettings.Networks}}{{$name}}{{end}}' 2>/dev/null || true)"
  [[ -n "$network" ]] || die "postgres container ${pg_container} has no docker network"
  printf '%s' "$network"
}

_migrate_database_url_for_run() {
  if _remote_postgres; then
    printf '%s' "${FORGE_MARKET_DATABASE_URL:-postgresql://forge_market:forge_market_dev@pg-relay:5432/forge_market}"
    return 0
  fi
  local pg_container="${FORGE_MARKET_PG_CONTAINER:-forge-market-postgres}"
  local pg_user="${POSTGRES_USER:-forge_market}"
  local pg_pass="${POSTGRES_PASSWORD:-forge_market_dev}"
  local pg_db="${POSTGRES_DB:-forge_market}"
  printf 'postgresql://%s:%s@%s:5432/%s' "$pg_user" "$pg_pass" "$pg_container" "$pg_db"
}

_record_backup_status() {
  local backup_path="${1:-}" backup_bytes="${2:-0}"
  (cd "$FLEET_ROOT" && FLEET_SERVICE_ID="${_FLEET_SERVICE_ID:-market-studio}" \
    FLEET_BACKUP_PATH="$backup_path" \
    FLEET_BACKUP_BYTES="$backup_bytes" \
    python3 - <<'PY'
import json
import os
from pathlib import Path
from fleet_server import rollout_status

sid = os.environ["FLEET_SERVICE_ID"]
path = Path.home() / ".local/state/forge-fleet/rollout-status" / f"{sid}.json"
rollout_status.patch_rollout_status(
    sid,
    {
        "backup_path": os.environ.get("FLEET_BACKUP_PATH", ""),
        "backup_bytes": int(os.environ.get("FLEET_BACKUP_BYTES", "0") or 0),
        "backup_verified": True,
    },
)
PY
  )
}

run_pre_migrate_backup() {
  if _remote_postgres; then
    log "skip backup (DEV Postgres stays on Granite; Mercury has no local database)"
    return 0
  fi
  if [[ "${FORGE_MARKET_SKIP_BACKUP:-0}" == "1" ]]; then
    log "skip backup (FORGE_MARKET_SKIP_BACKUP=1)"
    return 0
  fi
  if ! _schema_migrate_enabled; then
    log "skip backup (schema migrate disabled)"
    return 0
  fi
  fleet_rollout_step "backup" "Backing up Postgres"
  local backup_dir ts backup_path bytes
  backup_dir="${FLEET_ROLLOUT_BACKUP_DIR:-$HOME/.local/state/forge-fleet/backups/${_FLEET_SERVICE_ID:-market-studio}}"
  ts="$(date -u +%Y%m%dT%H%M%SZ)"
  backup_path="${backup_dir}/${ts}.dump"
  if ! bash "${FLEET_ROOT}/scripts/fleet-rollout-backup.sh" "$backup_path"; then
    fleet_rollout_failed "backup" "pg_dump backup failed"
    exit 1
  fi
  bytes="$(wc -c <"$backup_path" | tr -d ' ')"
  log "backup verified: ${backup_path} (${bytes} bytes)"
  _record_backup_status "$backup_path" "$bytes"
  _prune_rollout_backups_after_backup
}

_prune_rollout_backups_after_backup() {
  if [[ "${FORGE_MARKET_SKIP_BACKUP_GC:-0}" == "1" ]]; then
    log "skip rollout backup GC (FORGE_MARKET_SKIP_BACKUP_GC=1)"
    return 0
  fi
  local fleet_port="${FLEET_LOCAL_PORT:-18766}"
  local fleet_token="${FLEET_BEARER_TOKEN:-}"
  local service_id
  service_id="${_FLEET_SERVICE_ID:-market-studio}"
  if [[ -z "$fleet_token" && -f "$ENV_FILE" ]]; then
    # shellcheck disable=SC1090
    set -a && source "$ENV_FILE" && set +a
    fleet_token="${FLEET_BEARER_TOKEN:-}"
  fi
  if [[ -z "$fleet_token" ]]; then
    log "skip rollout backup GC (no FLEET_BEARER_TOKEN)"
    return 0
  fi
  local keep_count="${FLEET_ROLLOUT_BACKUP_KEEP_COUNT:-3}"
  log "rollout backup GC via Fleet (keep_count=${keep_count} service_id=${service_id})"
  curl -fsS -X POST "http://127.0.0.1:${fleet_port}/v1/admin/cleanup" \
    -H "Authorization: Bearer ${fleet_token}" \
    -H "Content-Type: application/json" \
    -d "{\"dry_run\":false,\"targets\":{\"rollout_backups\":{\"keep_count\":${keep_count},\"service_ids\":[\"${service_id}\"]}}}" \
    >/dev/null 2>&1 || log "rollout backup GC skipped (Fleet cleanup API unavailable)"
}

check_migrate_gates() {
  if ! _schema_migrate_enabled; then
    return 0
  fi
  local migrate_image migrate_db_url pg_network plan_json
  migrate_image="$(_resolve_migrate_image)"
  migrate_db_url="$(_migrate_database_url_for_run)"
  pg_network="$(_postgres_docker_network)"
  plan_json="$(docker run --rm --network "$pg_network" \
    -e "FORGE_MARKET_DATABASE_URL=${migrate_db_url}" \
    "$migrate_image" \
    python -m forge_market.db.migrate plan --json 2>/dev/null || echo '{}')"
  log "migrate plan: $(printf '%s' "$plan_json" | tr '\n' ' ' | head -c 240)"
  if [[ "${FORGE_MARKET_CONFIRM_DICTIONARY_DROPS:-}" == "1" ]]; then
    local port parity_ok
    port="$(_studio_health_port)"
    parity_ok="$(_studio_curl "http://127.0.0.1:${port}/health" 2>/dev/null \
      | python3 -c 'import sys,json; d=json.load(sys.stdin); print("true" if d.get("dictionary_parity_ok") else "false")' \
      2>/dev/null || echo "false")"
    if [[ "$parity_ok" != "true" ]]; then
      die "m059 blocked: dictionary_parity_ok is not true on /health — run tools/dictionary_parity_report.py"
    fi
    log "dictionary parity gate: ok"
  fi
}

run_postgres_schema_migrate() {
  local stop_app="${1:-1}"
  if ! _schema_migrate_enabled; then
    log "skip postgres schema migrate (FORGE_MARKET_RUN_SCHEMA_MIGRATE=${FORGE_MARKET_RUN_SCHEMA_MIGRATE:-auto})"
    return 0
  fi
  cd "$MARKET_STUDIO_ROOT"
  local -a files
  compose_file_args files
  local app_container="${FORGE_MARKET_APP_CONTAINER:-forge-market-app}"
  if [[ "$stop_app" == "1" ]]; then
    log "stopping market-app before postgres schema migrate"
    docker stop "$app_container" 2>/dev/null || true
    compose "${files[@]}" stop market-app 2>/dev/null || true
  fi
  local migrate_image migrate_db_url pg_network
  migrate_image="$(_resolve_migrate_image)"
  migrate_db_url="$(_migrate_database_url_for_run)"
  pg_network="$(_postgres_docker_network)"
  # Env-gated migrations (m036/m038/m041) only apply when the operator passes
  # the confirm var through the rollout request; never persisted to compose .env.
  local -a confirm_env=()
  local confirm_key
  for confirm_key in \
    FORGE_MARKET_CONFIRM_COVERAGE_V2_DROP \
    FORGE_MARKET_CONFIRM_BARS_V2_DROP \
    FORGE_MARKET_CONFIRM_OBS_DICTIONARY \
    FORGE_MARKET_CONFIRM_ATTR_V3_DROP \
    FORGE_MARKET_CONFIRM_DICTIONARY_DROPS \
    FORGE_MARKET_CONFIRM_LEGACY_ROLLUP_DROP \
    FORGE_MARKET_DROP_LEGACY_ROLLUPS \
    FORGE_MARKET_CONFIRM_NARRATIVE_LLM_STATUS_DICT \
    FORGE_MARKET_CONFIRM_FILINGS_FORM_DICT \
    FORGE_MARKET_CONFIRM_NARRATIVE_OBS_DICT \
    FORGE_MARKET_CONFIRM_STOCK_PRICES_TICKER_ID \
    FORGE_MARKET_CONFIRM_KPI_OBS_DICT \
    FORGE_MARKET_CONFIRM_INGEST_ARTIFACT_STATUS_DICT \
    FORGE_MARKET_CONFIRM_EXPAND_TEXT_DROPS \
    FORGE_MARKET_CONFIRM_STOCK_PRICES_TICKER_DROP \
    FORGE_MARKET_CONFIRM_KPI_OBS_TEXT_DROP \
    FORGE_MARKET_PERIOD_COMPLETION_V3; do
    if [[ -n "${!confirm_key:-}" ]]; then
      log "gated migrate confirm: ${confirm_key}=${!confirm_key}"
      confirm_env+=(-e "${confirm_key}=${!confirm_key}")
    fi
  done
  log "running postgres schema migrate (${migrate_image} on network ${pg_network})"
  local -a migrate_mounts=()
  if [[ "${FORGE_MARKET_MIGRATE_FROM_SOURCE:-1}" == "1" && -d "${FORGE_MARKET_ROOT}/src" ]]; then
    migrate_mounts+=(-v "${FORGE_MARKET_ROOT}/src:/app/src:ro")
    migrate_mounts+=(-v "${FORGE_MARKET_ROOT}/studio-server:/app/studio-server:ro")
    log "migrate from synced source tree (FORGE_MARKET_MIGRATE_FROM_SOURCE=1)"
  fi
  local migrate_out migrate_rc=0
  migrate_out="$(docker run --rm --network "$pg_network" \
    -e "PYTHONUNBUFFERED=1" \
    -e "FORGE_MARKET_DATABASE_URL=${migrate_db_url}" \
    ${confirm_env[@]+"${confirm_env[@]}"} \
    ${migrate_mounts[@]+"${migrate_mounts[@]}"} \
    "$migrate_image" \
    python -m forge_market.db.migrate upgrade 2>&1)" || migrate_rc=$?
  # Always surface the migrator output: a swallowed error cost an hour of
  # prod downtime (m085 ref_market shape, 2026-10-08) and left the app stopped.
  log "$migrate_out"
  if [[ "$migrate_rc" -ne 0 ]]; then
    if [[ "$stop_app" == "1" ]]; then
      log "schema migrate failed — restarting previous market-app container so the lane stays up"
      docker start "$app_container" >/dev/null 2>&1 || compose "${files[@]}" start market-app 2>/dev/null || true
    fi
    die "schema migrate failed (exit ${migrate_rc}): $(printf '%s' "$migrate_out" | tail -n 3 | tr '\n' ' ')"
  fi
  local synced_head=""
  if [[ -d "${FORGE_MARKET_ROOT}/src" ]]; then
    synced_head="$(docker run --rm \
      ${migrate_mounts[@]+"${migrate_mounts[@]}"} \
      "$migrate_image" \
      python -c "from forge_market.db.migrate import SCHEMA_HEAD; print(SCHEMA_HEAD)" 2>/dev/null || true)"
  fi
  if [[ -n "$synced_head" ]]; then
    migrate_applied_head="$(printf '%s' "$migrate_out" | sed -n 's/.*head=\([0-9][0-9]*\).*/\1/p' | tail -1)"
    if [[ -n "$migrate_applied_head" && "$migrate_applied_head" -lt "$synced_head" ]]; then
      if [[ "$stop_app" == "1" ]]; then
        log "migrator stale — restarting previous market-app container so the lane stays up"
        docker start "$app_container" >/dev/null 2>&1 || true
      fi
      die "migrator_stale migrator_head=${migrate_applied_head} synced_head=${synced_head}"
    fi
    log "schema_head_synced=${synced_head}"
    (cd "$FLEET_ROOT" && FLEET_SERVICE_ID="${_FLEET_SERVICE_ID:-$(_resolve_rollout_service_id)}" \
      FLEET_SCHEMA_HEAD_SYNCED="$synced_head" \
      python3 - <<'PY'
import os
from fleet_server import rollout_status

sid = os.environ["FLEET_SERVICE_ID"]
rollout_status.patch_rollout_status(sid, {"schema_head_synced": os.environ.get("FLEET_SCHEMA_HEAD_SYNCED", "")})
PY
    )
  fi
}

_ensure_app_on_postgres_network() {
  local pg_container="${FORGE_MARKET_PG_CONTAINER:-forge-market-postgres}"
  local app_container="${FORGE_MARKET_APP_CONTAINER:-forge-market-app}"
  local pg_network networks
  pg_network="$(_postgres_docker_network)"
  if ! docker inspect "$app_container" &>/dev/null; then
    return 0
  fi
  networks="$(docker inspect "$app_container" --format '{{range $name, $_ := .NetworkSettings.Networks}}{{$name}} {{end}}' 2>/dev/null || true)"
  if [[ "$networks" != *"$pg_network"* ]]; then
    log "connecting ${app_container} to postgres network ${pg_network}"
    docker network connect "$pg_network" "$app_container" 2>/dev/null || true
  fi
}

_free_studio_host_port() {
  local studio_port="${FORGE_MARKET_STUDIO_HOST_PORT:-$(_default_studio_host_port)}"
  local cid ports
  for cid in $(docker ps -aq); do
    ports="$(docker port "$cid" 2>/dev/null || true)"
    if [[ "$ports" == *"127.0.0.1:${studio_port}"* ]] || [[ "$ports" == *"0.0.0.0:${studio_port}"* ]]; then
      log "releasing studio host port ${studio_port} from container ${cid}"
      docker rm -f "$cid" 2>/dev/null || true
    fi
  done
}

start_market_app_stack() {
  cd "$MARKET_STUDIO_ROOT"
  local -a files
  compose_file_args files
  local pg_container="${FORGE_MARKET_PG_CONTAINER:-forge-market-postgres}"
  local app_container="${FORGE_MARKET_APP_CONTAINER:-forge-market-app}"
  _free_studio_host_port
  if docker inspect "$app_container" &>/dev/null; then
    log "removing existing market-app container ${app_container} for image refresh"
    docker rm -f "$app_container" 2>/dev/null || true
  fi
  if docker inspect "$pg_container" &>/dev/null; then
    log "starting market-app (reuse existing postgres ${pg_container})"
    compose "${files[@]}" up -d --no-deps market-app
  else
    log "starting forge-market-studio stack"
    compose "${files[@]}" up -d
  fi
  _ensure_app_on_postgres_network
  reconcile_postgres_password
}

deploy_compose_stack() {
  local drain_mode image_rebuild=0
  drain_mode="$(_resolve_job_drain_mode)"
  _apply_job_drain_guards
  _persist_release_labels
  start_postgres_service
  precheck_schema_pending
  run_pre_migrate_backup
  check_migrate_gates
  pause_scheduler
  if check_needs_image_rebuild; then
    image_rebuild=1
    fleet_rollout_step "build" "Building market-app image"
    build_market_app_image
    fleet_rollout_step "migrate" "Running schema migrations"
    run_postgres_schema_migrate 1
    fleet_rollout_step "restart" "Restarting market-app"
    start_market_app_stack
  else
    fleet_rollout_step "migrate" "Running schema migrations"
    # Always stop market-app before DDL — source-only deploys used to pass 0 here and
    # blocked on stock_bars_v2 ACCESS EXCLUSIVE locks while the API held connections.
    run_postgres_schema_migrate 1
    fleet_rollout_step "source_copy" "Copying source into running container"
    source_deploy
  fi
  resume_scheduler
  if [[ "$drain_mode" == "pause" ]]; then
    fleet_rollout_step "resume_jobs" "Resuming harvest jobs"
    resume_paused_harvest_jobs
  fi
}

register_fleet_service() {
  local fleet_port="${FLEET_LOCAL_PORT:-18766}"
  local fleet_token="${FLEET_BEARER_TOKEN:-}"
  local service_id service_label
  read -r service_id service_label < <(
    _rollout_python "
from fleet_server.market_studio_rollout_env import rollout_identity
import os
sid, label = rollout_identity(os.environ.get('FORGE_MARKET_ENV','prod'))
print(sid, label)
"
  )
  if [[ -z "$fleet_token" && -f "$ENV_FILE" ]]; then
    # shellcheck disable=SC1090
    set -a && source "$ENV_FILE" && set +a
    fleet_token="${FLEET_BEARER_TOKEN:-}"
  fi
  if [[ -z "$fleet_token" ]]; then
    log "skip Fleet service registration (no FLEET_BEARER_TOKEN)"
    return 0
  fi
  local cf_json
  if [[ -n "$COMPOSE_FILES" ]]; then
    cf_json="[\"$(echo "$COMPOSE_FILES" | cut -d, -f1 | xargs)\"]"
  else
    cf_json="[]"
  fi
  log "registering ${service_id} service with Fleet"
  curl -fsS -X POST "http://127.0.0.1:${fleet_port}/v1/container-services" \
    -H "Authorization: Bearer ${fleet_token}" \
    -H "Content-Type: application/json" \
    -d "{\"id\":\"${service_id}\",\"type_id\":\"forge_market_studio\",\"compose_root\":\"${MARKET_STUDIO_ROOT}\",\"compose_files\":${cf_json},\"label\":\"${service_label}\"}" \
    2>/dev/null || log "Fleet registration skipped (may already exist)"
}

_record_remote_verify_results() {
  local passed="${1:-0}"
  local checks_json="${2:-[]}"
  (cd "$FLEET_ROOT" && FLEET_SERVICE_ID="${_FLEET_SERVICE_ID:-market-studio}" \
    FLEET_VERIFY_PASSED="$passed" \
    FLEET_VERIFY_CHECKS="$checks_json" \
    python3 - <<'PY'
import json
import os
from fleet_server import rollout_status

sid = os.environ["FLEET_SERVICE_ID"]
passed = os.environ.get("FLEET_VERIFY_PASSED", "0") == "1"
checks_raw = os.environ.get("FLEET_VERIFY_CHECKS", "[]")
try:
    checks = json.loads(checks_raw)
except json.JSONDecodeError:
    checks = []
rollout_status.patch_rollout_status(
    sid,
    {
        "verify_results": {
            "passed": passed,
            "checks": checks if isinstance(checks, list) else [],
        }
    },
)
PY
  )
}

_run_remote_verify_check() {
  local check_id="$1"
  local port="$2"
  local started=$SECONDS
  local ok=0
  local detail=""
  local label="$check_id"
  case "$check_id" in
    remote.health)
      label="Health"
      local body
      body="$(_studio_curl "http://127.0.0.1:${port}/health" 2>/dev/null || true)"
      if echo "$body" | grep -q forge-market-studio; then
        ok=1
        detail="forge-market-studio"
      else
        detail="health check failed"
      fi
      ;;
    remote.schema)
      label="Schema"
      local body sv sh ch
      body="$(_studio_curl "http://127.0.0.1:${port}/health" 2>/dev/null || true)"
      if command -v jq >/dev/null 2>&1; then
        sv="$(echo "$body" | jq -r '.schema_version // empty')"
        sh="$(echo "$body" | jq -r '.schema_online_head // .schema_head // empty')"
        ch="$(echo "$body" | jq -r '.schema_head // empty')"
        if [[ -n "$sv" && -n "$sh" ]]; then
          if (( sv >= sh )) && { [[ -z "$ch" ]] || (( sv <= ch )); }; then
            ok=1
            detail="applied=${sv} online_head=${sh}"
          else
            detail="applied=${sv} online_head=${sh} head=${ch:-?}"
          fi
        else
          detail="schema fields missing"
        fi
      else
        ok=1
        detail="jq unavailable — schema not validated"
      fi
      ;;
    remote.tickers|remote.watchlists)
      label="${check_id#remote.}"
      local path="/api/tickers"
      [[ "$check_id" == "remote.watchlists" ]] && path="/api/watchlists"
      if _studio_curl "http://127.0.0.1:${port}${path}" >/dev/null 2>&1; then
        ok=1
        detail="ok"
      else
        detail="HTTP failed"
      fi
      ;;
    *)
      detail="unknown check"
      ;;
  esac
  local elapsed=$(( SECONDS - started ))
  printf '{"id":"%s","label":"%s","ok":%s,"detail":"%s","duration_ms":%s,"side":"remote"}' \
    "$check_id" "$label" "$([[ "$ok" == 1 ]] && echo true || echo false)" "$detail" "$((elapsed * 1000))"
}

run_remote_verify_suites() {
  local raw="${FORGE_MARKET_VERIFY_SUITES:-}"
  [[ -n "$raw" ]] || return 0
  local port="${FORGE_MARKET_STUDIO_HOST_PORT:-$(_default_studio_host_port)}"
  fleet_rollout_step "verify_production" "Running production checks"
  local -a checks=()
  local suite_ids
  suite_ids="$(printf '%s' "$raw" | python3 -c 'import json,sys; raw=sys.stdin.read().strip();
try:
  data=json.loads(raw)
except json.JSONDecodeError:
  data=[x.strip() for x in raw.split(",") if x.strip()]
if not isinstance(data,list): data=[]
print("\n".join(data))' 2>/dev/null || true)"
  local mapping=""
  while IFS= read -r suite_id; do
    [[ -n "$suite_id" ]] || continue
    case "$suite_id" in
      remote.health) checks+=("$(_run_remote_verify_check remote.health "$port")") ;;
      remote.schema) checks+=("$(_run_remote_verify_check remote.schema "$port")") ;;
      remote.gateway_smoke)
        checks+=("$(_run_remote_verify_check remote.tickers "$port")")
        checks+=("$(_run_remote_verify_check remote.watchlists "$port")")
        ;;
      remote.*) checks+=("$(_run_remote_verify_check "${suite_id}" "$port")") ;;
    esac
  done <<<"$suite_ids"
  if ((${#checks[@]} == 0)); then
    return 0
  fi
  local checks_json passed=1 row
  checks_json="["
  for row in "${checks[@]}"; do
    [[ "$checks_json" == "[" ]] || checks_json+=","
    checks_json+="$row"
    echo "$row" | grep -q '"ok": false' && passed=0
  done
  checks_json+="]"
  _record_remote_verify_results "$passed" "$checks_json"
  if [[ "$passed" != "1" ]]; then
    die "remote production checks failed"
  fi
}

smoke() {
  local port="${FORGE_MARKET_STUDIO_HOST_PORT:-19792}"
  local url="http://127.0.0.1:${port}/health"
  log "smoke: GET $url"
  local attempt
  for attempt in 1 2 3 4 5 6 7 8 9 10; do
    local body
    body="$(_studio_curl "$url" 2>/dev/null || true)"
    if echo "$body" | grep -q forge-market-studio; then
      if command -v jq >/dev/null 2>&1; then
        local sv sh ch
        sv="$(echo "$body" | jq -r '.schema_version // empty')"
        sh="$(echo "$body" | jq -r '.schema_online_head // .schema_head // empty')"
        ch="$(echo "$body" | jq -r '.schema_head // empty')"
        if [[ -n "$sv" && -n "$sh" ]]; then
          log "smoke schema_version=$sv schema_online_head=$sh schema_head=${ch:-?}"
          # Env-gated migrations (operator-confirmed) put the applied version
          # above the online head, up to the contract head — that is healthy.
          if (( sv < sh )); then
            die "schema version behind online head (applied=$sv online_head=$sh)"
          fi
          if [[ -n "$ch" ]] && (( sv > ch )); then
            die "schema version beyond contract head (applied=$sv head=$ch)"
          fi
        fi
        local expected_backend expected_sha live_backend live_sha
        expected_backend="$(_resolve_backend_version 2>/dev/null || true)"
        expected_sha="$(_resolve_git_sha12 2>/dev/null || true)"
        live_backend="$(echo "$body" | jq -r '.versions.backend // .environment.backend_version // empty' 2>/dev/null || true)"
        live_sha="$(echo "$body" | jq -r '.versions.git_sha // .environment.git_sha // empty' 2>/dev/null || true)"
        if [[ -n "$live_backend" && -n "$expected_backend" && "$live_backend" != "$expected_backend" ]]; then
          die "release_label_mismatch backend live=${live_backend} expected=${expected_backend}"
        fi
        if [[ -n "$live_sha" && -n "$expected_sha" ]]; then
          live_sha="${live_sha:0:12}"
          expected_sha="${expected_sha:0:12}"
          if [[ "$live_sha" != "$expected_sha" ]]; then
            die "release_label_mismatch git_sha live=${live_sha} expected=${expected_sha}"
          fi
        elif [[ -z "$live_backend" ]]; then
          log "smoke: label_unverified (health missing versions.backend)"
        fi
      fi
      return 0
    fi
    sleep 2
  done
  log "market-app logs (last 80 lines):"
  (
    cd "$MARKET_STUDIO_ROOT"
    local -a files
    compose_file_args files
    compose "${files[@]}" logs --no-color --tail=80 market-app 2>&1 | tail -80
  ) || true
  die "health check failed for $url"
}

ensure_external_volumes() {
  cd "$MARKET_STUDIO_ROOT"
  # shellcheck disable=SC1091
  [[ -f .env ]] && set -a && source .env && set +a
  local pgdata appdata
  pgdata="${FORGE_MARKET_PGDATA_VOLUME:-$(_default_pgdata_volume)}"
  appdata="${FORGE_MARKET_APPDATA_VOLUME:-$(_default_appdata_volume)}"
  for vol in "$pgdata" "$appdata"; do
    if docker volume inspect "$vol" &>/dev/null; then
      log "volume exists: $vol"
    else
      log "creating volume: $vol"
      docker volume create "$vol" >/dev/null
    fi
  done
}

clear_hosted_data_plane_pref() {
  # Hosted API containers must not keep a workstation remote pref that points at their
  # own Fleet app gateway — bootstrap granite probes would deadlock loopback /health.
  cd "$MARKET_STUDIO_ROOT"
  # shellcheck disable=SC1091
  [[ -f .env ]] && set -a && source .env && set +a
  local appdata
  appdata="${FORGE_MARKET_APPDATA_VOLUME:-$(_default_appdata_volume)}"
  if docker volume inspect "$appdata" &>/dev/null; then
    log "clearing stale operator/data-plane-pref.json from volume ${appdata}"
    docker run --rm -v "${appdata}:/data" alpine:3.20 \
      sh -c 'rm -f /data/operator/data-plane-pref.json' >/dev/null 2>&1 \
      || log "WARN: could not clear data-plane-pref from ${appdata}"
  fi
}

main() {
  trap '_on_rollout_error' ERR
  _REQUESTED_BACKEND_VERSION="${FORGE_MARKET_BACKEND_VERSION:-${_REQUESTED_BACKEND_VERSION:-}}"
  _init_rollout_status
  fleet_rollout_step "prepare" "Preparing rollout environment"
  command -v docker >/dev/null || die "docker missing"
  command -v curl >/dev/null || die "curl missing"
  ensure_env_file
  _scrub_fleet_env_skip_ui_build
  ensure_external_volumes
  ensure_paths
  ensure_vendor_lcdl
  fleet_rollout_step "sync" "Syncing forge-market checkout"
  sync_forge_market_checkout
  clear_hosted_data_plane_pref
  deploy_compose_stack
  fleet_rollout_step "register" "Registering Fleet service"
  register_fleet_service
  fleet_rollout_step "health_check" "Waiting for health"
  smoke
  run_remote_verify_suites
  fleet_rollout_step "finalize" "Finalizing rollout"
  log "rollout complete (env=${FORGE_MARKET_ENV} market studio loopback :${FORGE_MARKET_STUDIO_HOST_PORT:-$(_default_studio_host_port)})"
  export FORGE_MARKET_STUDIO_ROOT="$MARKET_STUDIO_ROOT"
  export FORGE_MARKET_STUDIO_HOST_PORT="${FORGE_MARKET_STUDIO_HOST_PORT:-$(_default_studio_host_port)}"
  bash "$FLEET_ROOT/scripts/register-market-studio-env-gateway.sh" || log "gateway registration skipped"
  if [[ "$FORGE_MARKET_ENV" == "prod" ]]; then
    log "optional Granite host edge: forge-market/scripts/granite/install-granite-edge-plane.sh"
    log "optional Granite scheduler: forge-fleet/scripts/install-granite-market-scheduler.sh"
  fi
  _purge_watchlist_symbols_if_requested
  fleet_rollout_done
}

_purge_watchlist_symbols_if_requested() {
  local symbols="${FORGE_MARKET_PURGE_SYMBOLS:-}"
  [[ -z "$symbols" ]] && return 0
  local script="${FORGE_MARKET_ROOT}/tools/purge_watchlist_symbols.py"
  [[ -f "$script" ]] || {
    log "WARN: FORGE_MARKET_PURGE_SYMBOLS set but ${script} missing — skip db purge"
    return 0
  }
  cd "$MARKET_STUDIO_ROOT"
  local -a files
  compose_file_args files
  log "purging stale watchlist symbols from postgres: ${symbols}"
  compose "${files[@]}" run --rm -T --no-deps market-app \
    python tools/purge_watchlist_symbols.py --db-only ${symbols} \
    || log "WARN: postgres symbol purge failed (see compose output)"
}

main "$@"
