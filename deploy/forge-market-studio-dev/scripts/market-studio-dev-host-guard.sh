#!/usr/bin/env bash
# Mercury hosts Market Studio DEV. Granite keeps PROD and DEV Postgres.
set -euo pipefail

role="${FORGE_HOST_ROLE:-}"
if [[ -z "$role" && -r /etc/forge/host-role ]]; then
  role="$(tr -d '[:space:]' </etc/forge/host-role)"
fi
host="$(hostname -s 2>/dev/null || hostname || true)"
want="${1:-mercury}"

if [[ "$want" == "mercury" ]]; then
  if [[ "$role" == "mercury" || "$host" == "mercury" ]]; then
    exit 0
  fi
  echo "market-studio-dev-host-guard: DEV app belongs on Mercury (role=${role:-unset} host=${host})" >&2
  exit 1
fi

if [[ "$want" == "granite" ]]; then
  if [[ "$role" == "granite" || "$host" == "granite" ]]; then
    exit 0
  fi
  echo "market-studio-dev-host-guard: DEV Postgres belongs on Granite (role=${role:-unset} host=${host})" >&2
  exit 1
fi

echo "market-studio-dev-host-guard: unknown role check $want" >&2
exit 1
