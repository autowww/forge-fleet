"""Route metadata for request guard (scope, rate class, auth)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

RouteClass = Literal["read", "mutate", "heavy", "public", "proxy", "upload"]
Scope = Literal[
    "public",
    "admin",
    "read:capacity",
    "read:profile",
    "read:telemetry",
    "read:links",
    "mesh:advise",
    "workspace",
    "deploy:read",
    "deploy:plan",
    "deploy:execute",
    "deploy:confirm",
    "deploy:admin",
]


@dataclass(frozen=True)
class RouteSpec:
    pattern: re.Pattern[str]
    methods: frozenset[str]
    scope: Scope
    route_class: RouteClass
    name: str


def _p(regex: str) -> re.Pattern[str]:
    return re.compile("^" + regex + "$")


# Prefix routes registered before the catch-all unknown handler.
ROUTE_SPECS: tuple[RouteSpec, ...] = (
    RouteSpec(_p("/v1/health"), frozenset({"GET"}), "public", "public", "health"),
    RouteSpec(_p("/pg-relay"), frozenset({"GET"}), "public", "proxy", "pg_relay_ws"),
    RouteSpec(_p("/v1/admin/forge-market-dev-pg-relay"), frozenset({"GET"}), "admin", "read", "admin_pg_relay_status"),
    RouteSpec(_p("/v1/admin/forge-market-dev-pg-relay"), frozenset({"POST"}), "admin", "mutate", "admin_pg_relay_mutate"),
    RouteSpec(_p("/v1/admin/forge-market-dev-subset"), frozenset({"POST"}), "admin", "heavy", "admin_dev_subset"),
    RouteSpec(_p("/v1/admin/forge-market-dev-retire-app"), frozenset({"POST"}), "admin", "mutate", "admin_dev_retire_app"),
    RouteSpec(_p("/v1/host/link-probe"), frozenset({"GET"}), "read:links", "heavy", "link_probe"),
    RouteSpec(_p("/v1/auth/session"), frozenset({"POST"}), "public", "mutate", "auth_session"),
    RouteSpec(_p("/v1/auth/sessions"), frozenset({"GET"}), "admin", "read", "auth_sessions_list"),
    RouteSpec(_p("/v1/auth/session/[^/]+"), frozenset({"DELETE"}), "admin", "mutate", "auth_session_delete"),
    RouteSpec(_p("/v1/host/profile"), frozenset({"GET"}), "read:profile", "read", "host_profile_get"),
    RouteSpec(_p("/v1/host/profile/benchmark"), frozenset({"POST"}), "admin", "heavy", "host_profile_bench"),
    RouteSpec(_p("/v1/host/profile/fmsbench"), frozenset({"POST"}), "admin", "heavy", "host_profile_fmsbench"),
    RouteSpec(_p("/v1/host/profile/fmsbench/cleanup"), frozenset({"POST"}), "admin", "mutate", "host_profile_fmsbench_cleanup"),
    RouteSpec(_p("/v1/remote-peers/[^/]+/host/profile/fmsbench/cleanup"), frozenset({"POST"}), "admin", "mutate", "remote_fmsbench_cleanup"),
    RouteSpec(_p("/v1/mesh/benchmarks/score"), frozenset({"GET"}), "read:profile", "read", "mesh_benchmarks_score"),
    RouteSpec(_p("/v1/mesh/benchmarks"), frozenset({"GET"}), "read:profile", "read", "mesh_benchmarks"),
    RouteSpec(_p("/v1/mesh/benchmarks/run"), frozenset({"POST"}), "admin", "heavy", "mesh_benchmarks_run"),
    RouteSpec(_p("/v1/capacity"), frozenset({"GET"}), "read:capacity", "read", "capacity"),
    RouteSpec(_p("/v1/host/container-stats"), frozenset({"GET"}), "read:capacity", "read", "host_container_stats"),
    RouteSpec(_p("/v1/cluster"), frozenset({"GET"}), "read:capacity", "read", "cluster_view"),
    RouteSpec(_p("/v1/remote-peers/[^/]+/presence"), frozenset({"GET"}), "admin", "read", "remote_peer_presence"),
    RouteSpec(
        _p("/v1/remote-peers/[^/]+/admin/security/events"),
        frozenset({"GET"}),
        "admin",
        "read",
        "remote_peer_security_events",
    ),
    RouteSpec(
        _p("/v1/remote-peers/[^/]+/admin/cleanup-inventory"),
        frozenset({"GET"}),
        "admin",
        "read",
        "remote_peer_cleanup_inventory",
    ),
    RouteSpec(
        _p("/v1/remote-peers/[^/]+/admin/cleanup"),
        frozenset({"POST"}),
        "admin",
        "mutate",
        "remote_peer_cleanup",
    ),
    RouteSpec(_p("/v1/mesh/capacity"), frozenset({"GET"}), "read:capacity", "read", "mesh_capacity"),
    RouteSpec(
        _p("/v1/remote-peers/[^/]+/container-stats"),
        frozenset({"GET"}),
        "admin",
        "proxy",
        "remote_peer_container_stats",
    ),
    RouteSpec(
        _p("/v1/remote-peers/[^/]+/container-services"),
        frozenset({"GET"}),
        "admin",
        "proxy",
        "remote_peer_container_services",
    ),
    RouteSpec(
        _p("/v1/remote-peers/[^/]+/container-services/[^/]+/start"),
        frozenset({"POST"}),
        "admin",
        "proxy",
        "remote_peer_container_service_start",
    ),
    RouteSpec(
        _p("/v1/remote-peers/[^/]+/container-services/[^/]+/stop"),
        frozenset({"POST"}),
        "admin",
        "proxy",
        "remote_peer_container_service_stop",
    ),
    RouteSpec(_p("/v1/mesh/links"), frozenset({"GET"}), "read:links", "read", "mesh_links"),
    RouteSpec(
        _p("/v1/mesh/offload/advise"),
        frozenset({"POST"}),
        "mesh:advise",
        "mutate",
        "mesh_offload_advise",
    ),
    RouteSpec(
        _p("/v1/admin/snapshot"),
        frozenset({"GET"}),
        "admin",
        "read",
        "admin_snapshot",
    ),
    RouteSpec(
        _p("/v1/remote-peers/[^/]+/snapshot"),
        frozenset({"GET"}),
        "admin",
        "read",
        "remote_peer_snapshot",
    ),
    RouteSpec(
        _p("/v1/admin/security/events"),
        frozenset({"GET"}),
        "admin",
        "read",
        "security_events",
    ),
    RouteSpec(
        _p("/v1/admin/security/blocks"),
        frozenset({"GET", "POST"}),
        "admin",
        "mutate",
        "security_blocks",
    ),
    RouteSpec(
        _p("/v1/admin/security/agent"),
        frozenset({"GET"}),
        "admin",
        "read",
        "security_agent_status",
    ),
    RouteSpec(
        _p("/v1/admin/security/agent/test"),
        frozenset({"POST"}),
        "admin",
        "mutate",
        "security_agent_test",
    ),
    RouteSpec(_p("/v1/jobs"), frozenset({"POST"}), "admin", "mutate", "jobs_create"),
    # binary archive uploads (job workspace, migration data bundles, container-template packages): their own class so the
    # guard's body cap is the workspace upload limit, not the 1 MiB JSON cap (2026-11-06)
    RouteSpec(_p("/v1/jobs/[^/]+/workspace"), frozenset({"PUT"}), "admin", "upload", "jobs_workspace_upload"),
    RouteSpec(_p("/v1/migrations/[^/]+/data-bundle"), frozenset({"PUT"}), "admin", "upload", "migration_bundle_upload"),
    RouteSpec(_p("/v1/migrations/[^/]+/data-bundle/chunks/\\d+"), frozenset({"PUT"}), "admin", "upload", "migration_bundle_chunk_upload"),
    RouteSpec(_p("/v1/container-templates/[^/]+/package"), frozenset({"PUT"}), "admin", "upload", "container_template_package_upload"),
    RouteSpec(_p("/v1/admin/cursor-cli"), frozenset({"POST"}), "admin", "heavy", "admin_cursor_cli"),
    RouteSpec(_p("/v1/admin/temp-jobs"), frozenset({"POST"}), "admin", "mutate", "admin_temp_jobs_submit"),
    RouteSpec(_p("/v1/admin/temp-jobs/[^/]+/result"), frozenset({"GET"}), "admin", "read", "admin_temp_jobs_result"),
    RouteSpec(_p("/v1/admin/temp-jobs/[^/]+"), frozenset({"GET"}), "admin", "read", "admin_temp_jobs_status"),
    RouteSpec(_p("/v1/admin/agentic-dev-task"), frozenset({"POST"}), "admin", "heavy", "admin_agentic_dev_submit"),
    RouteSpec(_p("/v1/admin/code-review-task"), frozenset({"POST"}), "admin", "heavy", "admin_code_review_submit"),
    RouteSpec(_p("/v1/admin/agentic-dev-task/[^/]+/credential"), frozenset({"POST"}), "admin", "mutate", "admin_agentic_dev_credential"),
    RouteSpec(_p("/v1/admin/agentic-dev-task/[^/]+"), frozenset({"GET"}), "admin", "read", "admin_agentic_dev_get"),
    RouteSpec(_p("/v1/admin/agentic-dev/capacity"), frozenset({"GET"}), "admin", "read", "admin_agentic_dev_capacity"),
    RouteSpec(_p("/v1/admin/agentic-dev/branch-gc"), frozenset({"POST"}), "admin", "mutate", "admin_agentic_dev_branch_gc"),
    RouteSpec(_p("/v1/admin/agentic-dev/pending-credentials"), frozenset({"GET"}), "admin", "read", "admin_agentic_dev_pending"),
    RouteSpec(_p("/v1/admin/forge-agents-roadrunner-rollout"), frozenset({"POST"}), "admin", "heavy", "admin_forge_agents_rollout"),
    RouteSpec(_p("/v1/admin/forge-agents-roadrunner-rollout-log"), frozenset({"GET"}), "admin", "read", "admin_forge_agents_rollout_log"),
    RouteSpec(_p("/v1/admin/cursor-cli/status"), frozenset({"GET"}), "admin", "read", "admin_cursor_cli_status"),
    RouteSpec(_p("/v1/admin/ecosystem-gates"), frozenset({"GET"}), "admin", "read", "admin_ecosystem_gates"),
    RouteSpec(_p("/v1/admin/ecosystem-gates"), frozenset({"POST"}), "admin", "mutate", "admin_ecosystem_gates_enqueue"),
    RouteSpec(_p("/v1/admin/ecosystem-store/pull"), frozenset({"POST"}), "admin", "mutate", "admin_ecosystem_store_pull"),
    RouteSpec(_p("/v1/admin/ecosystem-store/cluster"), frozenset({"POST"}), "admin", "mutate", "admin_ecosystem_store_cluster"),
    RouteSpec(
        _p("/v1/remote-peers/[^/]+/admin/ecosystem-gates"),
        frozenset({"GET"}),
        "admin",
        "read",
        "remote_peer_ecosystem_gates",
    ),
    RouteSpec(
        _p("/v1/remote-peers/[^/]+/admin/ecosystem-gates"),
        frozenset({"POST"}),
        "admin",
        "mutate",
        "remote_peer_ecosystem_gates_enqueue",
    ),
    RouteSpec(_p("/v1/admin/git-identity"), frozenset({"GET"}), "admin", "read", "admin_git_identity"),
    RouteSpec(_p("/v1/admin/upgrade"), frozenset({"POST"}), "admin", "heavy", "admin_upgrade"),
    RouteSpec(_p("/v1/admin/guardian"), frozenset({"GET"}), "admin", "read", "admin_guardian"),
    RouteSpec(_p("/v1/admin/guardian/digest"), frozenset({"GET"}), "admin", "read", "admin_guardian_digest"),
    RouteSpec(_p("/v1/admin/guardian/digest/ack"), frozenset({"POST"}), "admin", "mutate", "admin_guardian_digest_ack"),
    RouteSpec(_p("/v1/admin/guardian/fixtures"), frozenset({"POST"}), "admin", "mutate", "admin_guardian_fixtures"),
    RouteSpec(
        _p("/v1/admin/guardian/findings/[^/]+/decision"),
        frozenset({"POST"}),
        "admin",
        "mutate",
        "admin_guardian_decision",
    ),
    RouteSpec(
        _p("/v1/remote-peers/[^/]+/admin/guardian"),
        frozenset({"GET"}),
        "admin",
        "read",
        "remote_peer_guardian",
    ),
    RouteSpec(
        _p("/v1/remote-peers/[^/]+/admin/guardian/findings/[^/]+/decision"),
        frozenset({"POST"}),
        "admin",
        "mutate",
        "remote_peer_guardian_decision",
    ),
    RouteSpec(
        _p("/v1/remote-peers/[^/]+/admin/upgrade"),
        frozenset({"POST"}),
        "admin",
        "heavy",
        "remote_peer_upgrade",
    ),
    RouteSpec(
        _p("/v1/remote-peers/[^/]+/admin/upgrade/status"),
        frozenset({"GET"}),
        "admin",
        "read",
        "remote_peer_upgrade_status",
    ),
    RouteSpec(
        _p("/v1/remote-peers/[^/]+/lifecycle/resume"),
        frozenset({"POST"}),
        "admin",
        "mutate",
        "remote_peer_lifecycle_resume",
    ),
    RouteSpec(
        _p("/v1/operator/ui-settings"),
        frozenset({"GET", "PUT"}),
        "admin",
        "read",
        "operator_ui_settings",
    ),
    RouteSpec(_p("/v1/admin/step-up"), frozenset({"POST"}), "admin", "mutate", "admin_step_up"),
    RouteSpec(_p("/v1/route-table"), frozenset({"GET", "PUT"}), "admin", "read", "route_table"),
    RouteSpec(
        _p("/v1/route-table/network-test"),
        frozenset({"POST"}),
        "admin",
        "read",
        "route_table_network_test",
    ),
    RouteSpec(_p("/v1/route-hints"), frozenset({"GET"}), "read:capacity", "read", "route_hints"),
    RouteSpec(
        _p("/v1/operator/dashboard-browser-bearer"),
        frozenset({"PUT"}),
        "admin",
        "mutate",
        "operator_dashboard_browser_bearer",
    ),
    RouteSpec(
        _p("/v1/admin/edge-cache/sync"),
        frozenset({"POST"}),
        "admin",
        "mutate",
        "edge_cache_sync",
    ),
    RouteSpec(_p("/v1/fleet-deployer/health"), frozenset({"GET"}), "deploy:read", "read", "deployer_health"),
    RouteSpec(_p("/v1/fleet-deployer/inventory"), frozenset({"GET"}), "deploy:read", "read", "deployer_inventory"),
    RouteSpec(
        _p("/v1/fleet-deployer/compatibility"),
        frozenset({"GET"}),
        "deploy:read",
        "read",
        "deployer_compatibility",
    ),
    RouteSpec(_p("/v1/fleet-deployer/catalog"), frozenset({"GET"}), "deploy:read", "read", "deployer_catalog_get"),
    RouteSpec(_p("/v1/fleet-deployer/catalog"), frozenset({"PUT"}), "deploy:admin", "mutate", "deployer_catalog_put"),
    RouteSpec(_p("/v1/fleet-deployer/plans"), frozenset({"GET"}), "deploy:read", "read", "deployer_plans_list"),
    RouteSpec(_p("/v1/fleet-deployer/plans"), frozenset({"POST"}), "deploy:plan", "mutate", "deployer_plans_create"),
    RouteSpec(
        _p("/v1/fleet-deployer/plans/[^/]+"),
        frozenset({"GET"}),
        "deploy:read",
        "read",
        "deployer_plan_get",
    ),
    RouteSpec(
        _p("/v1/fleet-deployer/plans/[^/]+/log"),
        frozenset({"GET"}),
        "deploy:read",
        "read",
        "deployer_plan_log",
    ),
    RouteSpec(
        _p("/v1/fleet-deployer/plans/[^/]+/confirm"),
        frozenset({"POST"}),
        "deploy:confirm",
        "mutate",
        "deployer_plan_confirm",
    ),
    RouteSpec(
        _p("/v1/fleet-deployer/plans/[^/]+/execute"),
        frozenset({"POST"}),
        "deploy:execute",
        "mutate",
        "deployer_plan_execute",
    ),
    RouteSpec(
        _p("/v1/fleet-deployer/plans/[^/]+/cancel"),
        frozenset({"POST"}),
        "deploy:plan",
        "mutate",
        "deployer_plan_cancel",
    ),
    RouteSpec(
        _p("/v1/fleet-deployer/plans/[^/]+/rollback"),
        frozenset({"POST"}),
        "deploy:execute",
        "mutate",
        "deployer_plan_rollback",
    ),
    RouteSpec(_p("/v1/fleet-deployer/tokens"), frozenset({"GET"}), "admin", "read", "deployer_tokens_list"),
    RouteSpec(_p("/v1/fleet-deployer/tokens"), frozenset({"POST"}), "admin", "mutate", "deployer_tokens_issue"),
    RouteSpec(
        _p("/v1/fleet-deployer/tokens/[^/]+"),
        frozenset({"DELETE"}),
        "admin",
        "mutate",
        "deployer_tokens_revoke",
    ),
    RouteSpec(
        _p("/v1/fleet-deployer/runtime/[^/]+"),
        frozenset({"GET"}),
        "deploy:read",
        "read",
        "deployer_runtime",
    ),
    RouteSpec(
        _p("/v1/services/[^/]+/vision"),
        frozenset({"GET"}),
        "read:profile",
        "read",
        "service_vision",
    ),
    RouteSpec(_p("/v1/admin/db-audits"), frozenset({"GET"}), "admin", "read", "admin_db_audits"),
    RouteSpec(_p("/v1/admin/db-audits/targets"), frozenset({"GET"}), "admin", "read", "admin_db_audits_targets"),
    RouteSpec(_p("/v1/admin/db-audits/targets"), frozenset({"POST"}), "admin", "mutate", "admin_db_audits_enroll"),
    RouteSpec(_p("/v1/admin/db-audits/collect"), frozenset({"POST"}), "admin", "heavy", "admin_db_audits_collect"),
    RouteSpec(_p("/v1/admin/db-audits/runs"), frozenset({"GET"}), "admin", "read", "admin_db_audits_runs"),
    RouteSpec(_p("/v1/admin/db-audits/runs"), frozenset({"POST"}), "admin", "heavy", "admin_db_audits_start"),
    RouteSpec(_p("/v1/admin/db-audits/runs/[^/]+"), frozenset({"GET"}), "admin", "read", "admin_db_audits_run"),
    RouteSpec(
        _p("/v1/admin/db-audits/runs/[^/]+/export"),
        frozenset({"GET"}),
        "admin",
        "read",
        "admin_db_audits_export",
    ),
    RouteSpec(
        _p("/v1/admin/db-audits/runs/[^/]+/cancel"),
        frozenset({"POST"}),
        "admin",
        "mutate",
        "admin_db_audits_cancel",
    ),
    RouteSpec(_p("/v1/admin/db-audits/findings"), frozenset({"GET"}), "admin", "read", "admin_db_audits_findings"),
    RouteSpec(
        _p("/v1/admin/db-audits/findings/[^/]+/disposition"),
        frozenset({"POST"}),
        "admin",
        "mutate",
        "admin_db_audits_disposition",
    ),
    RouteSpec(_p("/v1/admin/db-audits/catalog"), frozenset({"GET"}), "admin", "read", "admin_db_audits_catalog"),
    RouteSpec(
        _p("/v1/remote-peers/[^/]+/admin/db-audits"),
        frozenset({"GET"}),
        "admin",
        "read",
        "remote_peer_db_audits",
    ),
    RouteSpec(
        _p("/v1/remote-peers/[^/]+/admin/db-audits/.+"),
        frozenset({"GET"}),
        "admin",
        "read",
        "remote_peer_db_audits_sub",
    ),
    RouteSpec(_p("/v1/fleet-apps/catalog"), frozenset({"GET"}), "admin", "read", "fleet_apps_catalog"),
    RouteSpec(_p("/v1/fleet-apps/installed"), frozenset({"GET"}), "admin", "read", "fleet_apps_installed"),
    RouteSpec(_p("/v1/fleet-apps/install"), frozenset({"POST"}), "admin", "mutate", "fleet_apps_install"),
    RouteSpec(_p("/v1/fleet-apps/upgrade"), frozenset({"POST"}), "admin", "mutate", "fleet_apps_upgrade"),
    RouteSpec(
        _p("/v1/fleet-apps/install-local"),
        frozenset({"POST"}),
        "admin",
        "upload",
        "fleet_apps_install_local",
    ),
    RouteSpec(
        _p("/v1/fleet-apps/[^/]+/about"),
        frozenset({"GET"}),
        "admin",
        "read",
        "fleet_apps_about",
    ),
    RouteSpec(_p("/v1/fleet-apps/[^/]+/ui"), frozenset({"GET"}), "admin", "read", "fleet_apps_ui"),
    RouteSpec(
        _p("/v1/fleet-apps/[^/]+/data/[^/]+"),
        frozenset({"GET"}),
        "admin",
        "read",
        "fleet_apps_data",
    ),
    RouteSpec(
        _p("/v1/fleet-apps/[^/]+/actions/[^/]+"),
        frozenset({"POST"}),
        "admin",
        "mutate",
        "fleet_apps_action",
    ),
    RouteSpec(_p("/v1/fleet-apps/[^/]+"), frozenset({"DELETE"}), "admin", "mutate", "fleet_apps_uninstall"),
    RouteSpec(
        _p("/v1/remote-peers/[^/]+/fleet-apps/[^/]+/about"),
        frozenset({"GET"}),
        "admin",
        "read",
        "remote_peer_fleet_apps_about",
    ),
)


# Product UI served through Fleet (`/v1/app-gateways/<id>/api/...`). Not the gateway catalog.
_GATEWAY_PROXY = re.compile(r"^/v1/app-gateways/[^/]+/.+")


def match_route(path: str, method: str) -> RouteSpec | None:
    m = method.upper()
    for spec in ROUTE_SPECS:
        if m in spec.methods and spec.pattern.match(path):
            return spec
    return None


def route_class_for_path(path: str, method: str, default: RouteClass = "read") -> RouteClass:
    bare = path.split("?", 1)[0]
    if _GATEWAY_PROXY.match(bare):
        return "proxy"
    spec = match_route(path, method)
    if spec is not None:
        return spec.route_class
    if path.startswith("/v1/"):
        if method.upper() in {"POST", "PUT", "DELETE", "PATCH"}:
            return "mutate"
        return default
    return default


def scope_for_path(path: str, method: str) -> Scope:
    spec = match_route(path, method)
    if spec is not None:
        return spec.scope
    if path.startswith("/v1/fleet-deployer/tokens"):
        return "admin"
    if path.startswith("/v1/fleet-deployer"):
        if method.upper() in {"POST", "PUT", "DELETE", "PATCH"}:
            return "deploy:plan"
        return "deploy:read"
    if path.startswith("/v1/admin/"):
        return "admin"
    if path.startswith("/v1/fleet-apps"):
        return "admin"
    if path.startswith("/v1/"):
        return "read:capacity"
    return "public"
