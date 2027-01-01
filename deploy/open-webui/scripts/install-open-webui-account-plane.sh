#!/usr/bin/env bash
# Install systemd user units for Open WebUI web-account Chromium CDP + bridge (one profile per account).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ACCOUNTS_FILE="${1:-$ROOT/accounts.json}"
[[ -f "$ACCOUNTS_FILE" ]] || ACCOUNTS_FILE="$ROOT/accounts.example.json"
[[ -f "$ACCOUNTS_FILE" ]] || { echo "missing accounts.json" >&2; exit 1; }

UNIT_DIR="${HOME}/.config/systemd/user"
BEARER_DIR="${FORGE_OPEN_WEBUI_BEARER_DIR:-${HOME}/.config/forge-open-webui}"
mkdir -p "$UNIT_DIR"
mkdir -p "$BEARER_DIR" && chmod 700 "$BEARER_DIR"
ENSURE="${ROOT}/scripts/ensure-account-edge-cdp.sh"
BRIDGE_MODULE="forge_web_bridge"

parse_accounts() {
  python3 - "$ACCOUNTS_FILE" <<'PY'
import json
import sys
from pathlib import Path

data = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
for row in data.get("accounts") or []:
    if not isinstance(row, dict):
        continue
    slug = str(row.get("slug") or "").strip()
    if not slug:
        continue
    print(
        "\t".join(
            [
                slug,
                str(row.get("provider") or "chatgpt"),
                str(row.get("cdp_port") or ""),
                str(row.get("bridge_port") or ""),
                str(row.get("profile_dir") or f"chromium-granite-{slug}"),
                str(row.get("open_webui_model_id") or slug),
            ]
        )
    )
PY
}

while IFS=$'\t' read -r slug provider cdp_port bridge_port profile_dir model_id; do
  [[ -n "$slug" ]] || continue
  edge_unit="forge-open-webui-edge-${slug}.service"
  bridge_unit="forge-open-webui-bridge-${slug}.service"

  cat >"${UNIT_DIR}/${edge_unit}" <<EOF
[Unit]
Description=Open WebUI account Chromium CDP (${slug})
After=network-online.target

[Service]
Type=oneshot
RemainAfterExit=yes
Environment=FORGE_OPEN_WEBUI_HEADLESS=${FORGE_OPEN_WEBUI_HEADLESS:-1}
Environment=FORGE_OPEN_WEBUI_BROWSER=${FORGE_OPEN_WEBUI_BROWSER:-google-chrome}
Environment=FORGE_LCDL_SRC=${HOME}/forge-lcdl
Environment=FORGE_OPEN_WEBUI_ACCOUNT_SLUG=${slug}
Environment=FORGE_OPEN_WEBUI_CDP_PORT=${cdp_port}
Environment=FORGE_OPEN_WEBUI_PROFILE_DIR=${profile_dir}
ExecStart=${ENSURE}

[Install]
WantedBy=default.target
EOF

  # Per-account bearer (bridge binds 0.0.0.0 for Docker; bearer is required by default).
  # Generated once into a 0600 file; never printed, never committed. Paste it into the
  # Open WebUI connection for this bridge (Admin → Settings → Connections → API key).
  tenant_gw_env="${BEARER_DIR}/lenses-tenant-gateway.env"
  bearer_env="${BEARER_DIR}/bridge-${slug}.env"
  if [[ ! -s "$bearer_env" ]]; then
    umask 077
    printf 'FORGE_WEB_BRIDGE_BEARER=%s\n' "$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')" >"$bearer_env"
    umask 022
    echo "bearer created: ${bearer_env} (0600)"
  fi

  # ChatGPT bridge: point at the Gemini bridge for round-robin + rate-limit fallback.
  # Bearer is copied from the Gemini account env so the upstream call authenticates.
  if [[ "${provider}" == "chatgpt" ]]; then
    gemini_env="${BEARER_DIR}/bridge-gemini-primary.env"
    gemini_bearer=""
    if [[ -s "$gemini_env" ]]; then
      # shellcheck disable=SC1090
      gemini_bearer="$(set -a; . "$gemini_env"; set +a; printf '%s' "${FORGE_WEB_BRIDGE_BEARER:-}")"
    fi
    umask 077
    # Idempotent upsert into the ChatGPT bearer env file.
    python3 - "$bearer_env" "http://127.0.0.1:9241/v1" "$gemini_bearer" <<'PY'
import sys
from pathlib import Path
path = Path(sys.argv[1])
upstream = sys.argv[2]
bearer = sys.argv[3]
wanted = {
    "FORGE_WEB_BRIDGE_GEMINI_UPSTREAM": upstream,
    "FORGE_WEB_BRIDGE_PACING_S": "4",
    "FORGE_WEB_BRIDGE_GEMINI_PACING_S": "3",
}
if bearer:
    wanted["FORGE_WEB_BRIDGE_GEMINI_UPSTREAM_BEARER"] = bearer
lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
keys = set(wanted)
kept = [ln for ln in lines if ln.split("=", 1)[0] not in keys]
kept.extend(f"{k}={v}" for k, v in wanted.items())
path.write_text("\n".join(kept) + "\n", encoding="utf-8")
PY
    umask 022
  fi

  cat >"${UNIT_DIR}/${bridge_unit}" <<EOF
[Unit]
Description=Open WebUI web bridge (${slug} / ${provider})
After=network-online.target forge-open-webui-edge-${slug}.service
Requires=forge-open-webui-edge-${slug}.service

[Service]
Type=simple
Restart=on-failure
RestartSec=5
EnvironmentFile=${bearer_env}
EnvironmentFile=-${tenant_gw_env}
Environment=FORGE_WEB_BRIDGE_REQUIRE_BEARER=1
Environment=FORGE_WEB_BRIDGE_MAX_QUEUE=${FORGE_WEB_BRIDGE_MAX_QUEUE:-4}
Environment=FORGE_WEB_BRIDGE_TIMEOUT_S=${FORGE_WEB_BRIDGE_TIMEOUT_S:-180}
Environment=FORGE_WEB_BRIDGE_PACING_S=${FORGE_WEB_BRIDGE_PACING_S:-4}
Environment=FORGE_WEB_BRIDGE_PROVIDER=${provider}
Environment=FORGE_WEB_BRIDGE_CDP_URL=http://127.0.0.1:${cdp_port}
# 0.0.0.0 so forge-open-webui (Docker) can reach bridges via host.docker.internal
Environment=FORGE_WEB_BRIDGE_LISTEN_HOST=${FORGE_WEB_BRIDGE_LISTEN_HOST:-0.0.0.0}
Environment=FORGE_WEB_BRIDGE_LISTEN_PORT=${bridge_port}
Environment=FORGE_WEB_BRIDGE_MODEL_ID=${model_id}
Environment=PYTHONPATH=${HOME}/forge-lcdl/src
WorkingDirectory=${ROOT}/bridge
ExecStart=${HOME}/.local/share/forge-fleet/.venv/bin/python3 -m ${BRIDGE_MODULE}
# Fallback when fleet venv missing:
# ExecStart=python3 -m ${BRIDGE_MODULE}

[Install]
WantedBy=default.target
EOF

  systemctl --user enable "forge-open-webui-edge-${slug}.service" "forge-open-webui-bridge-${slug}.service"
  echo "installed: ${slug} cdp=${cdp_port} bridge=${bridge_port}"
done < <(parse_accounts)

systemctl --user daemon-reload
echo "Headless Granite: FORGE_OPEN_WEBUI_HEADLESS=1 (default). Sign in via Fleet CDP stream (no host GUI)."
echo "Optional: pack signed-in profile on laptop — scripts/pack-open-webui-edge-profile.sh"
