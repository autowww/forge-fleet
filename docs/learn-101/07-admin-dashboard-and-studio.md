# Learn 101 — Admin dashboard and Studio

**Outcome:** you know what **`/admin/`** shows, how Studio binds Fleet, and where screenshots come from.

**Audience:** operators and Lenses users. **Time:** ~15 minutes plus optional Playwright run. **Verify:** you can open **`/admin/`** on your Fleet base URL and correlate a job row with **`GET /v1/jobs/{id}`**.

`/admin/` is the operator console for this Fleet host: host metrics, jobs, container swimlanes, Fleet Apps, capacity guardians, Forge Benchmarks, and cooperative upgrade actions. On `granite.forgedc.net` and `mercury.forgedc.net`, the browser must sign in through **`https://login.forgedc.net`**. Only **`info@autowww.org`** is accepted. The page polls **`GET /v1/admin/snapshot`** and related admin APIs with that session (never runs root shell commands from the browser). API clients still send the Fleet bearer.

## Main views

`/admin/` is a cluster console. Hash routes such as `#overview` and `#services?node=local` select the view. Observation time uses the `/v1/cluster` timestamp with a timezone. A registered peer that fails inventory stays listed; missing capacity, services, or containers are **Unknown**, never zero. Totals include reporting nodes only.

| View | What you see |
|-----|----------------|
| **Overview** | Coverage metrics, node map or list, investigations from live cluster and Local telemetry/jobs, Local resource history, and recent Local jobs |
| **Nodes** | Comparison table, per-check diagnostics, connection errors, and the Local process list |
| **Services** | Managed stacks and heartbeats as separate views. Open a service for recent jobs, mapped containers, host telemetry, link samples, and Fleet guard events. **Start** and **Stop** keep the typed confirm and `login.forgedc.net` step-up |
| **Containers** | Running inventory keyed by node plus container name. Unlinked means Fleet supplied no service ID. Types and templates remain Local editors |
| **Jobs** | Local queue totals, paginated history, and job evidence. History totals and the current page of rows are distinct |
| **Topology** | Reference placement beside live evidence, dependency links, and the presence matrix (S/W/I chips and declared auth) |
| **Capacity** | Per-host usage, Local sensors, **Space Guardian**, **Memory Guardian**, and a compact composite summary |
| **Operations** | Maintenance, peer connections, Apps catalog, and session activity. **Delete host** and **Safe cleanup** keep typed confirm and step-up |
| **Benchmarks** | Performance Intelligence studio: launch hardware and Market Studio runs, watch the live checklist, and read stage measurements |

Use **Settings…** in the scope bar (offcanvas) for connection, machine role, edge checklist, local/public routing, mesh capacity, and generated command recipes.

## Settings offcanvas

1. **Connection** — peer id, URL, bearer; **Save connection** (API only); probe and view remote dashboard.
2. **Machine** — laptop vs public server; edge hostname and Caddy port when publishing.
3. **Edge** (public server only) — Cloudflare tunnel + unified Caddy checklist; **Verify public health** via **`POST /v1/operator/verify-public-health`**.
4. **Routing** — **Auto**, **Force local**, or **Force public**; this node's local and public URLs; local reprobe interval (`GET`/`PUT /v1/route-table`). **Test local network…** runs server-side LAN vs public Fleet health probes and shows per-host readiness plus per-service routing class (local-capable vs public-hostname-only). Optional **Update routing state** writes peer path state immediately instead of waiting for the hourly reprobe (`POST /v1/route-table/network-test`).
5. **Capacity** — mesh headroom table (`GET /v1/mesh/capacity`) for CPU, RAM, and GPU/VRAM planning estimates, plus each peer's active path. The main **Capacity** tab shows those headroom numbers beside composite scores. Runs are launched on **Benchmarks**. See **[Forge Benchmarks](11-forge-benchmarks.md)**.
6. **Commands** — generated recipes tagged **web UI** / **user** / **root**; copy shell blocks only when needed.

**Manage peers…** opens the advanced peer editor (same **`PUT /v1/remote-peers/*`** API). Store the public origin in **Base URL** and an optional LAN origin in **Local URL**. When editing, leave bearer empty to keep the stored token.

Full operator path: **[Connect to remote Fleet](08-connect-remote-fleet.md)**.

## Cooperative upgrade

**Update Fleet** on `/admin/` queues **`POST /v1/admin/upgrade`** (apt signal or cooperative git dev path by install channel). **`POST /v1/admin/git-self-update`** is **deprecated** (returns **400**). Production hosts should use the apt channel — see **[Upgrade & remote operations](../operate-301/05-upgrade-release-and-remote-update.md)** and **[Migrate to apt](10-migrate-to-apt.md)**.

Forge Lenses (Studio): **Settings → Fleet** binds **`LENSES_FLEET_URL`** + **`LENSES_FLEET_TOKEN`**. **Docs Health** runs configurable **`session_step`** jobs via Fleet’s Docker host; **Test Fleet** calls **`POST /v1/admin/test-fleet`** from the **workspace server** (never directly from arbitrary browser origins).

Forge **LCDL** (governed LLM tasks/operators) stays a **separate** concern—Fleet runs containers; **`forge-lcdl`** orchestrates deterministic LLM work. See **[Forge LCDL ↔ Fleet](../reference/04-forge-lcdl-relationship.md)**.

## Forge LLM helpers

See **[Operate 301 — Troubleshooting](../operate-301/04-troubleshooting.md)** for operator-visible failure modes (**502** via Caddy, template build regressions, etc.).

## Screenshots workflow

`/admin/` marketing-quality PNGs regenerate through Playwright (details in **`[docs/assets/README.md](../assets/README.md)`**).

```bash
cd forge-fleet
npm ci
npx playwright test e2e/docs-screenshots.spec.ts
```

The harness targets **`127.0.0.1:19876`** by default—**not** the usual **`18765` / **`18766`** loop.

![Forge Fleet admin overview (representative)](../assets/admin-overview.png)

## Phrases automation uses

These collide with Cursor workspace conventions—prefer **explicit** wording in CI notes:

| Phrase | Usually means |
|--------|----------------|
| **“Update fleet”** | **`./scripts/update-fleet.sh`** (semver bump → push → install paths). With **`--remote-upgrade --publish-apt-cdn`**, remote hosts upgrade via **`POST /v1/admin/upgrade`**. |
| **“Update service”** | Local **`~/forge-fleet`** pull plus **`./update-user.sh`** / **`systemctl --user restart forge-fleet.service`**—not the semver release script unless the operator asked for that. |
| **“Update certificator”** | Certificator refresh **plus** remote **`POST /v1/admin/upgrade`**—see workspace Forge rules ordering. |

Do **not** store bearer tokens inside Markdown copies—prefer env files (**`forge-fleet.env`**, systemd drops) referenced from **[README.md](../../README.md)** and **`systemd/environment.example`**.

## Related

| Topic | Doc |
|-------|-----|
| Caddy/TLS façade | **[Caddy systemd](../build-201/03-caddy-systemd.md)** · **[Unified Granite](../build-201/04-caddy-unified-granite.md)** |
| Admin tile design | **[Maintainers · Admin KPI design](../maintainers/01-admin-status-overview-design.md)** |
| Release operations | **[Upgrade & remote self-update](../operate-301/05-upgrade-release-and-remote-update.md)** |
| Forge Benchmarks | **[Forge Benchmarks](11-forge-benchmarks.md)** |
| Capacity guardians | **[Space Guardian](../maintainers/06-space-guardian.md)** · **[Memory Guardian](../maintainers/07-memory-guardian.md)** |
