# fleet-deployer (next-gen)

Standalone deploy control plane inside Fleet. It inventories opted-in apps, queues multi-host plans, and blocks breaking combinations. Existing Market Studio, LLM, and managed-service rollout routes stay the live path until an app is migrated into the deployer catalog.

## Independence

- Catalog file: `$FLEET_DATA_DIR/etc/fleet-deployer/apps.json`.
- Seed catalog contains only `dummy-deployer`.
- `market-studio` is not in the catalog. `POST /v1/fleet-deployer/plans` for that id returns `app_not_migrated`.
- fleet-deployer does not call `POST /v1/admin/forge-market-studio-rollout` or `POST /v1/managed-services/{id}/rollout`.
- Market Studio Settings and Fleet contract 3 stay unchanged.

## Auth

Initiators use dedicated tokens, not `FLEET_BEARER_TOKEN`.

| Scope | Allows |
|-------|--------|
| `deploy:read` | health, inventory, compatibility, catalog, plan status, logs |
| `deploy:plan` | create and cancel plans |
| `deploy:execute` | execute and rollback |
| `deploy:confirm` | typed confirm for a held plan |
| `deploy:admin` | replace the catalog |

Issue tokens with the Fleet admin bearer or locally:

```bash
land-fleet deployer token issue --label studio-bot --scopes deploy:read,deploy:plan,deploy:execute,deploy:confirm
```

The Fleet admin bearer can list, issue, and revoke deployer tokens (`/v1/fleet-deployer/tokens`). It cannot create or execute plans. That returns **403** `deployer_scope_required`.

## Inventory

`GET /v1/fleet-deployer/inventory` joins:

- deployer catalog
- `GET /v1/container-types` / `etc/containers/types.json`
- `etc/services/*.json`
- install channel
- runtime or health version probes

Migrated apps have `migrated: true`. Live Market/LLM services appear as `migrated: false` with compose roots taken from `etc/services` when present. Inventory does not invent a compose root.

`?peers=1` also fetches peer inventories through `remote-peers`.

## Compatibility

`GET /v1/fleet-deployer/compatibility` returns `compatible`, `provider_stale`, `breaking_change`, or `unknown`.

- Missing version probe → `unknown` (blocks execute).
- Consumer deploy while provider is below `requires[]` → `provider_stale`.
- Provider deploy that leaves a live consumer outside its range → `breaking_change`.

Held plans need `POST /v1/fleet-deployer/plans/{id}/confirm` with `{"confirm":"CONFIRM BREAKING DEPLOY"}`.

## Queue and execute

1. `POST /v1/fleet-deployer/plans` with `{"apps":[{"app_id":"dummy-deployer","desired_version":"1.2.3","git_sha":"abc1234"}]}`.
2. Steps run Fleet channel preflight, then providers, then consumers.
3. `POST .../execute` runs the channel executor: `git`, `compose`, `apt`, `systemd_user`, or `fleet_app_zip`.
4. Apt executor refuses a git install channel (`apt_channel_required`) and does not `git pull`.
5. Backup stays off unless the catalog row sets `backup.enabled`.
6. Failure stops the queue. `POST .../rollback` restores the previous runtime stamp.

Dummy execute writes `$FLEET_DATA_DIR/fleet-deployer/runtime/<app_id>/state.json`. Production channel executors exist for later migrations; this release does not add production apps to the catalog.

## Migration playbook (one app at a time)

1. Keep the current rollout route live.
2. Add one catalog row with channel, health, version probe, and `requires[]`.
3. Issue an initiator token.
4. Dry-run inventory and compatibility.
5. Create a plan, confirm if held, execute on fleet-deployer.
6. Only then retire the old route for that app.

Market Studio migration is a later program.

## Process preserved

Git remains the code carrier. Fleet HTTP is the operator path. No SSH. No source bundles. Drain/health and SHA gates stay on the executor. Apt hosts stay on apt.
