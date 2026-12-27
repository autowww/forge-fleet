# Security

Forge Fleet is an **operator-controlled orchestrator**. It can run **arbitrary container images**, read/write **`FLEET_DATA_DIR`**, and (when configured) mutate git checkouts for self-update. Treat bearer tokens and host access accordingly.

## Threat model (high level)

| Risk | What breaks | Mitigation |
| --- | --- | --- |
| **Bearer / token leak** | Remote job submission, snapshot exfil | Short TTL secrets, rotation, **no** tokens in CI logs; use **mTLS** or **IP allow lists** where practical |
| **Docker socket / daemon** | Host compromise via privileged workloads | Restrict who gets API tokens; use **rootless** / **gVisor** / VM boundaries per org policy |
| **Host filesystem via data dir** | SQLite + template trees tampered | File permissions on **`FLEET_DATA_DIR`**; separate disk for prod |
| **Workspace archive traversal / symlink** | Unexpected writes on extract | Keep Fleet patched; avoid untrusted job creators (**[Workspace upload](../build-201/01-workspace-upload.md)**) |
| **Template image trust** | Supply-chain pull/build of malicious layers | Vet Dockerfiles; pin digests where possible (**[Templates](../build-201/02-container-templates.md)**) |
| **Managed services exposure** | Long-lived compose stacks on same host | Network policy + firewall; least privilege |
| **Logs / backups** | Secrets in tarball or DB dumps | Encrypt backups; redact **`Authorization`** headers in proxies |
| **`/admin/` exposure** | Browser-accessible job metadata | Unified Caddy installer sets **loopback-only** `/admin*` (default `FLEET_CADDY_ADMIN_LOOPBACK_ONLY=1`); use **local Fleet Remote tab** or SSH tunnel for remote dashboards |

**Trust boundary (prose):** callers on the **trusted** side of your API perimeter may cause **Fleet** to invoke **Docker** on **this host**. Anyone who can enqueue **`docker_argv`** jobs should be cleared to run arbitrary containers *subject to your Docker policy*—that is **not** a multi-tenant safe boundary by default.

```blueprint-diagram
key: network
alt: High-level trust zones around Fleet
title: Fleet perimeter trust zones
summary: How external callers reach Fleet through TLS and Caddy before workloads run on the host.
node: Clients
detail: Trusted callers submit jobs and read API responses from outside the host.
more: Anyone who can reach this path with a valid bearer token can schedule docker_argv workloads; treat tokens as root-equivalent on the host.
node: TLS
detail: Encrypts traffic at the public network perimeter.
more: Production setups terminate HTTPS at a reverse proxy; Fleet itself does not serve TLS on the public name.
node: Caddy
detail: Terminates HTTPS and forwards HTTP to Fleet on loopback.
more: Restrict network ACLs on the proxy and bind Fleet to loopback so only the proxy can reach the API port.
node: Fleet loopback
detail: Token-protected orchestrator that accepts /v1 jobs on a local bind address.
more: /admin/ is served without bearer by design; safety depends on who can reach the bind address on the network.
node: Docker socket
detail: Fleet invokes docker or podman on behalf of authenticated callers.
more: Socket access is the execution boundary: scheduled images run with whatever privileges your Docker policy grants.
node: Containers
detail: Isolated workloads Fleet starts from caller-submitted job definitions.
more: Images can read and write FLEET_DATA_DIR and, when configured, may receive injected host metrics env including the Fleet bearer.
caption: External callers cross TLS to Caddy; Fleet controls Docker on the host.
fallback_ascii: |
  Clients -> TLS -> Caddy -> Fleet loopback -> Docker socket -> Containers
```

## Authentication

- **`FLEET_BEARER_TOKEN`** protects **`/v1/*`** JSON when the server listens beyond loopback (unless **no token** is configured — development only). **`FLEET_ENFORCE_BEARER`** forces bearer checks even on loopback.
- **Admin HTML** (`/admin/`) is served **without** bearer by design; on public hosts use unified Caddy **loopback-only** `/admin*` and view remote Fleet via the **Remote** tab on a trusted local Fleet instance.
- **`/v1/admin/*`** on public hosts should use **client bearer** at the edge (installer default: no Caddy bearer injection on `/v1/admin/*`).
- **Workspace-worker** endpoints use **`X-Workspace-Worker-Token`**, not the admin bearer.
- **Request guard** (`FLEET_GUARD_MODE=observe|enforce`) rate-limits by route class per client address per minute: **read 300** (Fleet JSON), **proxy 1200** (product UI under `/v1/app-gateways/<id>/…`), **mutate 120**, **heavy 6**, **public 60**. It blocks repeat auth failures, supports siege mode, and audits to **`security_events`**. Scoped inbound tokens live in **`etc/inbound-tokens.json`** (`land-fleet token issue`).
- **fleet-deployer** uses dedicated initiator scopes (`deploy:read`, `deploy:plan`, `deploy:execute`, `deploy:confirm`, `deploy:admin`). The Fleet admin bearer does **not** imply those scopes. Deployer mutations with only the admin bearer return **403** `deployer_scope_required` and do not quarantine the admin bearer. Token issue/revoke stays an admin-bearer operation. See [fleet-deployer](../operate/fleet-deployer.md).
- **Signed sessions** — `POST /v1/auth/session` mints `X-Fleet-Session` + `X-Fleet-Sig` (HMAC) for high-volume clients; set **`FLEET_BEARER_DIRECT=mint-only`** to require sessions for non-mint `/v1/*` calls.
- **Public health** — unauthenticated `GET /v1/health` returns only `{ok, service, ready}`; upgrade scripts and peers should send the Fleet bearer for the full body.
- **Matrix agent** — optional `#fleet-security` alerts via **`FLEET_SECURITY_MATRIX_*`** env vars; reply `unblock <source>` or `mute 1h` in the room.

## Reverse proxy and TLS

Typical production setups terminate HTTPS at **Caddy** or another proxy and forward HTTP to Fleet. Ensure **network ACLs** restrict who can hit Fleet’s port; TLS on the public name is handled by the proxy, not Fleet itself.

## Docker socket and workload power

Fleet runs **`docker`** (or **`podman`**) commands on behalf of callers. Anyone who can **`POST /v1/jobs`** with an effective token can schedule workloads—**treat API tokens as root-equivalent on that host** for many practical purposes.

## Token injection into jobs

When **`FLEET_INJECT_HOST_METRICS_ENV_IN_DOCKER`** is enabled, the **Fleet bearer** may be copied into container environments for **`GET /v1/health`** access. Malicious workloads or log pipelines can exfiltrate it—keep this flag off unless you accept the risk.

## Workspace uploads

Tarballs are extracted under **`FLEET_DATA_DIR`** with path guards (**`workspace_bundle.py`**). Manifests (**`.forge_workspace_manifest.json`**) add digest checks. Residual risk remains for logical bugs—verify Fleet versions and avoid running untrusted job creators.

## Template package upload

**`PUT .../container-templates/{id}/package`** writes into **`etc/containers`** trees and can trigger **docker build** with network access depending on Dockerfiles. Restrict callers and vet packages.

## Self-update

**`git pull` plus install scripts** can change the running service and scripts on disk. Protect **`FLEET_GIT_ROOT`** permissions and bearer tokens; system installs may intentionally refuse button-style updates and require host-shell **`sudo`**.

## Logging

Do not paste bearer tokens or workspace-worker tokens into public logs or screenshots.

## See also

- **[Configuration & environment](../reference/03-configuration-and-env.md)** — environment knobs  
- **[HTTP API reference](../reference/01-http-api-reference.md)** — auth matrix
