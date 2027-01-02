# One hostname for Fleet + Ollama (public edge)

If a single public URL (HTTPS) must serve **both**:

- **Forge Fleet** — `GET /v1/health`, `GET /v1/version`, jobs API, `/admin/`, …
- **Ollama** (OpenAI-style) — `GET /v1/models`, `POST /v1/chat/completions`, `GET /api/tags`, …

then **every path must be routed by URL**, not by sending all traffic to Ollama alone.

Use placeholders in runbooks — store live values in env or secrets files only:

| Placeholder | Typical env |
|-------------|-------------|
| `<FLEET_PUBLIC_BASE_URL>` | `FORGE_FLEET_BASE_URL` |
| `<FLEET_PUBLIC_HOSTNAME>` | `CADDY_SITE_ADDRESS` (hostname only) |
| `<FLEET_BEARER_TOKEN>` | `FLEET_BEARER_TOKEN` / `FORGE_FLEET_BEARER_TOKEN` |
| `<LLM_BEARER_TOKEN>` | `LLM_BEARER_TOKEN` |

## Symptom when misconfigured

- `curl -sS -o /dev/null -w '%{http_code}\n' -H 'Authorization: Bearer <LLM_BEARER_TOKEN>' https://<FLEET_PUBLIC_HOSTNAME>/v1/models` → **200**
- `curl -sS -o /dev/null -w '%{http_code}\n' -H 'Authorization: Bearer <FLEET_BEARER_TOKEN>' https://<FLEET_PUBLIC_HOSTNAME>/v1/health` → **401** with body `Unauthorized`

That pattern usually means **`/v1/health` is still hitting Ollama** (or another service that enforces the LLM gate only). Ollama does not implement Fleet’s health JSON; it rejects unknown bearer tokens on many paths.

**Fingerprint (unified installer LLM gate):** if `curl -sSI -H 'Authorization: Bearer <FLEET_BEARER_TOKEN>' https://<FLEET_PUBLIC_HOSTNAME>/v1/health` shows `content-type: text/plain` and body length **12** (`Unauthorized`), the request reached the **Ollama `handle` with `LLM_BEARER_TOKEN` checks**, not Forge Fleet (Fleet API 401s are **`application/json`** with `{"ok":false,"error":"unauthorized"}`). Fix routing on the **origin** behind Cloudflare, not the token string in certificator alone.

Cross-check: same host with the **LLM** bearer on `/v1/health` often returns **404** from Ollama; with the **Fleet** bearer, **401** `Unauthorized` plain text — same mis-route.

## Fix

1. Run the **unified** installer from the forge-fleet repo (same machine that runs Fleet and Ollama, or one that can reverse-proxy to both):

   ```bash
   cd /path/to/forge-fleet
   LAYOUT=user \
   LLM_BEARER_TOKEN='<LLM_BEARER_TOKEN>' \
   bash ./scripts/install-caddy-fleet-ollama-unified.sh --non-interactive
   ```

2. For **TLS on a real hostname** (instead of `http://0.0.0.0:18767`), set **`CADDY_SITE_ADDRESS`** to the public name so the generated site block uses automatic HTTPS (requires DNS pointing at this host and ports 80/443 reachable for ACME, unless you use your own TLS elsewhere):

   **Non-interactive** (env vars are applied exactly; no prompts):

   ```bash
   CADDY_SITE_ADDRESS=<FLEET_PUBLIC_HOSTNAME> \
   LAYOUT=user \
   LLM_BEARER_TOKEN='<LLM_BEARER_TOKEN>' \
   bash ./scripts/install-caddy-fleet-ollama-unified.sh --non-interactive
   ```

   **Interactive:** after the port questions, answer the **“CADDY_SITE_ADDRESS (TLS hostname, or empty):”** prompt with `<FLEET_PUBLIC_HOSTNAME>`, or rely on a line already saved in **`~/.config/forge-fleet/forge-fleet.env`** (`CADDY_SITE_ADDRESS=…`). Passing `CADDY_SITE_ADDRESS=…` on the command line without `--non-interactive` also works if the value is still set when the prompt runs (defaults are pre-filled).

   For HTTPS on a non-standard port:

   ```bash
   CADDY_SITE_ADDRESS='<FLEET_PUBLIC_HOSTNAME>:8443'
   ```

3. If the public site is served by **stock** `caddy.service` and a different file (e.g. `/etc/caddy/Caddyfile`), **merge** the same routing into that file, or replace it with the output of this installer. A config that only `reverse_proxy`s to `127.0.0.1:11434` will never satisfy Fleet health checks.

4. **Cloudflare Tunnel** to a local port (for example `http://127.0.0.1:18767`) only forwards bytes; **unified Caddy on that port** must still route `/v1/health` to Fleet before the LLM bearer gate. After changing the Caddyfile, run **`systemctl --user restart forge-fleet-caddy.service`** (user layout) or restart the system Caddy unit. Point the tunnel **Public Hostname** at that loopback URL in the Cloudflare Zero Trust dashboard — Fleet does not create tunnels via API.

5. **Bearer:** the Caddyfile holds no Fleet token. Clients send `Authorization: Bearer`, and it must match **`FLEET_BEARER_TOKEN`** on the **forge-fleet** process (`~/.config/forge-fleet/forge-fleet.env` or your unit). Keep **`FLEET_ENFORCE_BEARER=1`** there: Caddy connects from loopback, which Fleet would otherwise treat as trusted.

## Routing order (generated)

1. **`handle /v1/health*`**, **`handle /v1/version*`** → Fleet upstream.
2. **Ollama paths** — `/v1/chat/completions*`, `/v1/completions*`, `/v1/models*`, `/v1/embeddings*`, `/v1/llm/*`, `/api/*` — optional `LLM_BEARER_TOKEN` check at the edge; `Authorization` stripped before proxy to Ollama unless `OLLAMA_UPSTREAM_REINJECT_BEARER=1`.
3. **`handle /admin*`** (when `FLEET_CADDY_ADMIN_LOOPBACK_ONLY=1`, default) — **403** for non-loopback `remote_ip`. Cloudflare Tunnel traffic arrives from loopback, so Fleet's own admin login protects the page on a public hostname.
4. **Catch-all** → Fleet (`/v1/admin`, `/v1/jobs`, app-gateways, …).

Caddy never adds a Fleet token. Earlier versions did, which replaced whatever the client sent and made anonymous requests act as the Fleet admin. Anonymous callers now get **401** (or **404** on paths the request guard does not list) on `/v1/*`, except the minimal `/v1/health` reply and routes with their own login, such as Market Studio.

**Client address:** requests from the local tunnel pass Cloudflare's `CF-Connecting-IP` to Fleet as `X-Forwarded-For`, so rate limits and lockouts apply per client. The header is ignored from any other peer.

Preview the file without changing anything: `./scripts/install-caddy-fleet-ollama-unified.sh --print-config`. To turn off the `/admin*` address check, set `FLEET_CADDY_ADMIN_LOOPBACK_ONLY=0`.

## Admin lock verification (public host)

```bash
BASE=<FLEET_PUBLIC_BASE_URL>
curl -sS -o /dev/null -w 'admin HTML=%{http_code}\n' "$BASE/admin/"
curl -sS -o /dev/null -w 'admin snapshot no auth=%{http_code}\n' "$BASE/v1/admin/snapshot"
curl -sS -o /dev/null -w 'admin snapshot with bearer=%{http_code}\n' \
  -H "Authorization: Bearer $FORGE_FLEET_BEARER_TOKEN" "$BASE/v1/admin/snapshot"
```

Expect **302** to the login page through a tunnel (**403** from another LAN host), then **401** and **200**. View the remote host from a laptop via local Fleet **`/admin/` → Connect…** or **Remote scope** (`PUT /v1/remote-peers/<id>` with base URL + bearer).

## Quick verification (after deploy)

Replace `BASE`, tokens, and paths to match your host.

```bash
BASE=<FLEET_PUBLIC_BASE_URL>
curl -sS -o /dev/null -w 'LLM models=%{http_code}\n' -H "Authorization: Bearer <LLM_BEARER_TOKEN>" "$BASE/v1/models"
curl -sS -o /dev/null -w 'Fleet health=%{http_code}\n' -H "Authorization: Bearer <FLEET_BEARER_TOKEN>" "$BASE/v1/health"
```

Without a token, `/v1/health` returns a minimal **200** and other Fleet `/v1/*` paths return **401** or **404**, never **200**:

```bash
curl -sS -o /dev/null -w 'anonymous cluster=%{http_code}\n' "$BASE/v1/cluster"
```

## Cloudflare edge cache (orchestrator node)

On the **public server** Fleet host, open **Settings → Edge → Cloudflare edge cache**. Enable **Orchestrate** on that node, set zone id and API token (Zone → Cache Rules → Edit), then **Save** and **Sync to Cloudflare**. Fleet upserts zone rules so authenticated `GET` responses with `Cloudflare-CDN-Cache-Control` may be cached at the edge; unauthenticated `GET` bypasses cache. `/v1/health` and other hard-bypass paths never receive the edge header.

Container apps on loopback register paths with `PUT http://127.0.0.1:<fleet-port>/v1/app-gateways/<service_id>/edge-cache` using the Fleet bearer or the gateway app bearer. Verify with `CF-Cache-Status: HIT` on a repeated authenticated GET after enabling a route TTL.

## Related

- `03-caddy-systemd.md` — user vs system layout, linger, logs.
- `scripts/install-caddy-fleet-ollama-unified.sh` — generator and env vars (`CADDY_SITE_ADDRESS`, `LLM_BEARER_TOKEN`, …).
- `scripts/update-fleet-unified-caddy.sh` — `git pull` then non-interactive unified install.
- **[Learn 101 — Connect to remote Fleet](../learn-101/08-connect-remote-fleet.md)** — laptop operator path.
