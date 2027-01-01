# Market Studio DEV stack on Mercury

DEV Market Studio (UI + API) runs on **Mercury**. Granite keeps PROD and the DEV Postgres subset.

**Generic provisioning:** use Fleet `POST /v1/environments` or Lenses **Publish → Environments** — see [environments.md](environments.md).

## Layout

| Item | PROD (Granite) | DEV |
|------|----------------|-----|
| App host | Granite | Mercury |
| Compose project | `forge-market-studio` | `forge-market-studio-dev` |
| App port | 19792 | 19793 |
| Postgres host | Granite | Granite |
| Postgres port | 15432 | 15433 (loopback only) |
| Gateway slug | `market-studio` | `market-studio-dev` |
| Gateway host | `granite.forgedc.net` | `mercury.forgedc.net` |
| Volumes | `forge_market_studio_*` | appdata on Mercury; pgdata on Granite |

Mercury reaches Granite DEV Postgres through the Fleet WebSocket relay `wss://granite.forgedc.net/pg-relay`. The client sends the relay secret in `X-Forge-Pg-Relay` because the public Caddy edge replaces `Authorization` with the Fleet bearer. Postgres stays bound to Granite loopback.

## Postgres relay

On Granite Fleet:

```bash
curl -fsS -X POST "$FORGE_FLEET_BASE_URL/v1/admin/forge-market-dev-pg-relay" \
  -H "Authorization: Bearer $FORGE_FLEET_BEARER_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"action":"start"}'
```

`{"action":"rotate_secret"}` returns the relay secret once. Put that value in Mercury `FORGE_PG_RELAY_SECRET`. Status never echoes the secret.

## Register DEV gateway on Mercury

```bash
FORGE_FLEET_BASE_URL=https://mercury.forgedc.net \
  ./scripts/register-market-studio-dev-gateway.sh
```

Requires the Mercury Fleet bearer.

## DEV subset

On Granite Fleet, after DEV schema matches PROD:

```bash
curl -fsS -X POST "$FORGE_FLEET_BASE_URL/v1/admin/forge-market-dev-subset" \
  -H "Authorization: Bearer $FORGE_FLEET_BEARER_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{}'
```

The copy keeps the semiconductors watchlist (including nested `eco-*` and demand lists), two years of time-series, and `studio_market_users` token rows.

## DEV rollout

POST Mercury Fleet ` /v1/admin/forge-market-studio-rollout` with `{"forge_market_env":"dev","forge_market_skip_backup":"1"}`. Mercury uses `compose.mercury.yaml` (UI+API + pg-relay sidecar, no local Postgres).

## Pre-deploy smoke

From the laptop, after DEV is healthy:

```bash
./scripts/run-predeploy-smoke.sh
```

The suite walks Studio routes in read-only mode and writes `~/.local/state/forge-market/predeploy-smoke.json`. Granite PROD promote fails until that stamp is fresh.

## Retire the Granite DEV app

After Mercury DEV `/health` returns `forge-market-studio`:

```bash
curl -fsS -X POST "$FORGE_FLEET_BASE_URL/v1/admin/forge-market-dev-retire-app" \
  -H "Authorization: Bearer $FORGE_FLEET_BEARER_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"mercury_health_url":"https://mercury.forgedc.net/v1/app-gateways/market-studio-dev/health"}'
```

This stops `forge-market-app-dev` only. Granite DEV Postgres and the relay stay up.

## Digest promotion (no rebuild)

PROD promotion still uses Granite Fleet after the DEV smoke stamp is fresh.

## App deployment status

```bash
curl -fsS "https://mercury.forgedc.net/v1/admin/app-deployments/market-studio-dev" \
  -H "Authorization: Bearer $FORGE_MERCURY_FLEET_BEARER_TOKEN"
```

## Rollout concurrency (per environment)

Fleet serializes mutating rollouts **per `container_service_id`** (`market-studio` vs `market-studio-dev`), not per host.

See also [granite-market-studio-cutover.md](granite-market-studio-cutover.md).
