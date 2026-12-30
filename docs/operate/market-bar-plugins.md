# Market bar GET plugins on Mercury

Yahoo and TradingView bar fetch run as two small GET plugins on Mercury. IBKR Gateway stays a Mercury host process; the IBGW plugin fronts it on loopback `19813`. Granite stays the bar store.

## Services

| Service | Host port | Gateway |
|---|---|---|
| `market-bars-yahoo` | 19811 | `/v1/app-gateways/market-bars-yahoo` |
| `market-bars-tradingview` | 19812 | `/v1/app-gateways/market-bars-tradingview` |
| `ibgw` | 19813 | `/v1/app-gateways/ibgw` |
| `ibgw-ingest` | 19814 on Granite | `/v1/app-gateways/ibgw-ingest` |

Compose file: [`deploy/market-bar-plugins/compose.mercury.yaml`](../../deploy/market-bar-plugins/compose.mercury.yaml).

Code reaches Mercury through git. The TradingView session file is Fleet configuration.

## Register gateways

```bash
FORGE_FLEET_BASE_URL=https://mercury.forgedc.net \
  ./scripts/register-market-bar-plugin-gateways.sh
FORGE_FLEET_BASE_URL=https://mercury.forgedc.net \
  ./scripts/register-ibgw-plugin-gateway.sh
```

Requires the Mercury Fleet bearer. Inspect and start the services through Fleet HTTP. No SSH.

## Harvest client

Yahoo and TradingView URLs may be set on the harvest caller. IBGW is different: only Granite `market-app` holds

- `FORGE_MARKET_PLUGIN_IBGW_URL=https://mercury.forgedc.net/v1/app-gateways/ibgw`
- `FORGE_MARKET_IBGW_PLUGIN_BEARER` (the Mercury Fleet bearer from Granite's `mercury` remote peer; Granite's own Fleet bearer is rejected)

Market Studio relays live IBKR routes to Granite. Granite requires a Google session for `info@autowww.org` before it calls Mercury. The laptop does not receive the IBGW URL or bearer.

IBGW is a Mercury host service, not a compose container. Register it with `register-ibgw-plugin-gateway.sh`. Unauthenticated Fleet calls are denied. Gateway `4001` is loopback-only. The IBGW plugin checkout must initialize its `common/` submodule before the host unit starts.

IBGW ingest is a Granite host PROCESS service. Register it with `register-ibgw-ingest-plugin-gateway.sh`. Market Studio starts jobs and reads telemetry through Granite. The plugin writes Postgres and cold storage.

Do not roll these services out until the operator asks.
