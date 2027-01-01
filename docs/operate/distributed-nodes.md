# Distributed Fleet nodes (operator map)

**Outcome:** you can name which machine runs jobs, which machine holds Market Postgres, and how a laptop reaches Granite without SSH — using Fleet HTTP and app gateways only.

**Dual-wiki:** edit this `.md` file; rebuild the handbook with `python3 generator/build-site.py` in **forge-fleet-website**.

## What is shipped today

| Layer | Behavior |
|-------|----------|
| **Job execution** | Each Fleet host runs `docker_argv` (and related) jobs **on that host only**. There is no automatic cross-node job forward or placement in production yet. |
| **Federated admin** | A Fleet node can register **remote peers** in `{FLEET_DATA_DIR}/etc/remote-peers.json` and proxy admin calls (`snapshot`, `telemetry`, `jobs`, `capacity`). Peer traffic uses the node routing table: Auto prefers an optional `local_url`, falls back to public `base_url` on transport failure, and reprobes local about hourly. See [Connect to remote Fleet](../learn-101/08-connect-remote-fleet.md). |
| **Market data plane** | **Granite** (or another public Fleet host) runs managed compose for Market Studio: Postgres + `market-app`. Analyst laptops use **thin client** Market Studio (`:9792`) and relay research `/api/*` through a Fleet **app gateway** (`/v1/app-gateways/{id}/…`). |
| **Environments** | DEV and PROD Market stacks are separate gateways and compose roots — [Fleet environments](environments.md), [Granite Market Studio environments](granite-market-studio-environments.md). |

**Not shipped:** mesh job placement, reservation ledger enforcement, or stateful failover across nodes. Design and future phases live in **ff-fleet-mesh-pdca** ([design index](../design/README.md)); treat that program as roadmap, not current operator steps.

## Topology (typical Forge workspace)

```text
Operator laptop
  ├── forge-fleet-user (:18766)     jobs + local admin; remote-peers → Granite
  ├── forge-market-studio (:9792)   UI + harvest edge; relays data APIs to gateway
  └── IB Gateway / Edge CDP         laptop-edge routes only (no Granite relay)

Granite (public Fleet host)
  ├── Fleet API (:18766 behind Caddy/Cloudflare)
  ├── remote-peers.json             optional reverse registrations
  ├── /v1/app-gateways/market-studio  → loopback PROD market-app
  ├── /pg-relay                       → DEV Postgres on 127.0.0.1:15433
  └── Postgres (forge_market)       PROD rows + DEV subset

Mercury (public Fleet host)
  ├── /v1/app-gateways/market-studio-dev → DEV UI+API
  ├── /v1/app-gateways/market-bars-yahoo → Yahoo GET plugin
  ├── /v1/app-gateways/market-bars-tradingview → TradingView GET plugin
  └── pg-relay client                 → Granite /pg-relay
```

Trust boundary for Granite mutations: [Granite operator boundary](../design/granite-operator-boundary.md) — deploy, migrate, rollout, and cutover via Fleet HTTP; no routine SSH.

Next-gen multi-app deploys: [fleet-deployer](fleet-deployer.md). Existing Market Studio rollout stays on `POST /v1/admin/forge-market-studio-rollout` until that app is migrated.

## Node roles (vocabulary)

| Role | Typical host | Fleet surfaces |
|------|----------------|----------------|
| **Laptop cockpit** | Developer workstation | Local jobs, local admin, peer editor, Market thin client |
| **Coordinator / public Fleet** | Granite | Public `/v1/health`, app gateways, container services, Market rollout APIs |
| **Remote peer** | Any second Fleet with bearer | Listed in `remote-peers.json`; probed with `POST /v1/remote-peers/{id}/probe` |

Machine role (laptop vs server) is also captured in admin **Settings → Machine** and drives Edge vs Connection checklists — [Admin dashboard](../learn-101/07-admin-dashboard-and-studio.md).

## Configuration artifacts

| Artifact | Location | Purpose |
|----------|----------|---------|
| `etc/remote-peers.json` | `FLEET_DATA_DIR` | Peer id, public `base_url`, optional `local_url`, `bearer_token` (secrets not returned on GET) |
| `etc/route-table.json` | `FLEET_DATA_DIR` | Node mode (`auto` / `local` / `public`), advertised self URLs, probe interval. Mode 600. |
| `etc/route-state.json` | `FLEET_DATA_DIR` | Per-peer active path, last local probe, and public-hold after a local transport failure |
| `etc/services/*.json` | `FLEET_DATA_DIR` | Managed compose (Market Studio, forge_llm, …) |
| App gateway registry | Fleet SQLite + `PUT /v1/app-gateways/{id}` | Loopback upstream for HTTPS edge (`register_edge_route` migration step) |
| Market data-plane pref | Laptop `data/operator/data-plane-pref.json` | `gateway_url`, `environment_label` when remote |

Software routing stays on configured HTTP origins. Fleet does not discover LAN addresses, and it does not change DNS, tunnels, or Caddy binds. App gateways stay loopback-only on the same host.

**Auto** tries a peer `local_url` when `{local}/v1/health` returns Fleet `service=forge-fleet`. A connect error, timeout, or other failure before an HTTP response switches that peer to `base_url` and holds public until a later local probe succeeds. HTTP responses such as 401, 403, 404, or 5xx stay on the origin that answered. **Force local** uses only `local_url`. **Force public** uses only `base_url`.

Products keep the endpoints they already call. A product that opts in may call authenticated `GET /v1/route-hints`, probe a suggested local origin, and switch only after `/v1/health` succeeds.

API tables: [HTTP API reference](../reference/01-http-api-reference.md) (`/v1/remote-peers/*`, `/v1/route-table`, `/v1/route-hints`, `/v1/app-gateways/*`, `/v1/mesh/capacity`, `/v1/environments`).

## Operator paths

1. **Join laptop to Granite admin** — [08-connect-remote-fleet.md](../learn-101/08-connect-remote-fleet.md) (`land-fleet join` or Settings → Connection).
2. **Point Market Studio at Granite** — Settings → Granite environment; gateway URL shape in [environments.md](environments.md).
3. **Deploy or upgrade Market on Granite** — [granite-market-studio-cutover.md](granite-market-studio-cutover.md), `POST /v1/admin/forge-market-studio-rollout` (from Market Studio operator plane when configured).
4. **Publish Fleet on the server** — apt channel [09-operator-apt-install.md](../learn-101/09-operator-apt-install.md), edge [04-caddy-unified-granite.md](../build-201/04-caddy-unified-granite.md).

## Related

| Topic | Doc |
|-------|-----|
| Migration API + edge route | [09-migration-api.md](../build-201/09-migration-api.md) |
| Granite edge scheduler | [granite-market-edge-plane.md](granite-market-edge-plane.md) |
| ADR: environments | [adr-fleet-environments.md](../adr/adr-fleet-environments.md) |
| Maintainer architecture map | [03-architecture.md](../operate-301/03-architecture.md) |
