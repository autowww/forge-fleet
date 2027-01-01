# Database audits

**Outcome:** a Fleet operator can enroll databases, run a read-only cluster audit, and inspect deterministic findings in `/admin/` without changing the audited database.

**Dual-wiki:** edit this `.md` file; rebuild the handbook with `python3 generator/build-site.py` in **forge-fleet-website**.

## What ships in v1

- First-class **Database audits** tab in Fleet `/admin/`.
- Admin API under `/v1/admin/db-audits`.
- Pinned 69-rule catalog (`fleet_server/db_audit/catalog.md`, SHA-256 `44036d8a6c9f2e58a5a2d1394fba615bbe91044fe11eb57afa824f0861bcd7bb`).
- Cluster inventory across the local node and configured remote peers.
- PostgreSQL 16 catalog collector for `CAT-001`–`CAT-006` when an observer is enrolled.
- Findings stay proposals. There is no repair action.

Missing evidence is `UNKNOWN`, never zero. Unreachable enrolled peers stay in the `FLT-001` denominator.

## Trust boundary

- Collectors run on the Fleet host that owns the database.
- The coordinator aggregates peer receipts over Fleet HTTP. No SSH.
- API requests must not include a DSN, hostname, password, or SQL.
- Observer credentials come from a host environment variable named by `observer_secret_env`.
- Live catalog reads use `docker exec` plus fixed `psql` SELECTs against the enrolled container.
- Creating a Postgres observer role is a separate operator step and needs explicit approval.

Granite owns prod `forge-market-postgres` and DEV Postgres on loopback. Mercury reaches DEV Postgres through Granite `/pg-relay`; enroll that database once, on Granite. Mercury Open WebUI Postgres is a separate target when that stack is running.

## Enroll a target

`POST /v1/admin/db-audits/targets`

```json
{
  "id": "granite.forge_market",
  "kind": "database",
  "node": "granite",
  "adapter": "pg16",
  "profiles": ["core", "pg16", "forge"],
  "owner": "market",
  "workload_profile": "oltp",
  "container": "forge-market-postgres",
  "database": "forge_market",
  "observer_user": "fleet_auditor",
  "observer_secret_env": "FORGE_DB_AUDIT_PG_PASSWORD"
}
```

Until the observer secret and role exist, catalog rules stay `UNKNOWN` and inventory rules still run.

## Operator setup after Fleet is upgraded

These steps change Granite Postgres grants and host secrets. Do them only after an explicit approval.

1. Create a non-owner login `fleet_auditor` with `CONNECT` on the enrolled database and `SELECT` on `pg_catalog` / `information_schema`. Do not grant write, `CREATEDB`, or superuser.
2. Put the password in the Fleet host environment as `FORGE_DB_AUDIT_PG_PASSWORD`. Do not store it in `db-audit-targets.json`.
3. Restart Fleet so the process sees the new environment variable.
4. Enroll each database once, on the host that owns it. Count Granite DEV Postgres on Granite, not on Mercury.
5. Sign in to `https://granite.forgedc.net/admin/`, open **Database audits**, and run one manual cluster audit.

## Run and read

1. Open `/admin/` → **Database audits**.
2. **Run cluster audit** calls `POST /v1/admin/db-audits/runs` with `{"scope":"cluster"}`.
3. Review coverage, open P0/P1 counts, enrolled targets, and findings.
4. Export Markdown from the latest run.

Schedules stay off. First production collection is manual/shadow.

## API

| Method | Path | Purpose |
|--------|------|---------|
| GET | `/v1/admin/db-audits` | Overview: latest run, open P0/P1, enrolled count |
| GET/POST | `/v1/admin/db-audits/targets` | List or enroll targets |
| POST | `/v1/admin/db-audits/collect` | Local host collection used by the coordinator |
| GET/POST | `/v1/admin/db-audits/runs` | List runs or start a run |
| GET | `/v1/admin/db-audits/runs/{id}` | Run detail, receipts, results |
| POST | `/v1/admin/db-audits/runs/{id}/cancel` | Cancel an unsealed run |
| GET | `/v1/admin/db-audits/runs/{id}/export` | Sanitized JSON or Markdown (`format=markdown`) |
| GET | `/v1/admin/db-audits/findings` | Finding history |
| POST | `/v1/admin/db-audits/findings/{id}/disposition` | `reviewed`, `accepted_risk`, or `open` |
| GET | `/v1/admin/db-audits/catalog` | Compiled 69-rule catalog |
| GET | `/v1/remote-peers/{id}/admin/db-audits` | Peer proxy |

All of these routes require admin scope.

## Coverage matrix

See [Database audit rule coverage](db-audit-coverage.md).

## Related

- [HTTP API](../reference/01-http-api-reference.md)
- [Distributed nodes](distributed-nodes.md)
- [Granite Postgres](granite-postgres-pg-a.md)

## Schema versions

Every successful database receipt is tied to a schema version. The version is a SHA-256 of tables, columns, nullability, primary and unique keys, foreign keys and indexes. Sizes, row counts and partition children are left out, so growth does not create a version. Views, functions, triggers and check constraints are not covered.

- Results, findings and exports carry the version number and fingerprint.
- If a structural section cannot be read, the run gets no version.
- The migration number from `public.schema_migrations` is shown when the audit role can read it.
- An approved baseline makes `FLT-006` measurable: its value is the number of structural differences from the baseline.
- A `reviewed` or `accepted_risk` decision holds while the version and value stay the same. A finding is marked resolved when its rule passes.

Files are under `<data_dir>/db-audit/schemas/<target>/`. No database table is created.

| Route | Use |
|---|---|
| `GET /v1/admin/db-audits/schemas` | Versions and baselines |
| `GET /v1/admin/db-audits/schemas/diff?target=&from=&to=` | Structural changes |
| `POST /v1/admin/db-audits/schemas/approve` | `target`, `version`, `reason` |

## AI review

The catalog's `ai` field decides which findings may be reviewed. Models get numbers, fixed options and made-up fact ids. They never get table names, SQL or data. An answer that cites unknown facts or options is rejected. It cannot change a status, level, threshold or coverage.

Requests go to the Open WebUI job API. **Automatic** uses the model that is not rate limited, least busy, with the fewest recent failures and the least use in 24 hours. **Prefer ChatGPT** and **Prefer Gemini** use the other model only after a failure or limit.

Set the key in **DB audits → AI review**, or with `FORGE_LLM_OPENWEBUI_API_KEY`, which wins. The saved key is in `<data_dir>/etc/db-audit-ai.json` with mode 0600 and is never returned. Model ids can be changed with `FORGE_DB_AUDIT_GPT_MODEL` and `FORGE_DB_AUDIT_GEMINI_MODEL`.

| Route | Use |
|---|---|
| `GET /v1/admin/db-audits/ai` | Models, usage and reviews |
| `POST /v1/admin/db-audits/ai/settings` | `preference`, `api_key` |
| `POST /v1/admin/db-audits/ai/reviews` | `run_id`, `rule`, `subject`, optional `preference`, `force` |
