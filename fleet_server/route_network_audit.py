"""Server-side LAN vs public readiness audit for Fleet peer routing."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from fleet_server import cluster, ecosystem, remote_peers, route_table

_SCHEMA = "forge.fleet.route_network_test.v1"

# Ecosystem component id → routing policy for operator modal.
_ECOSYSTEM_POLICY: dict[str, str] = {
    "fleet": "fleet_local",
    "forge-llm": "fleet_app_gateway",
    "forge-2b": "fleet_app_gateway",
    "open-webui": "public_hostname",
    "market-studio": "fleet_app_gateway",
    "mlflow": "public_hostname",
    "agentic-dev": "fleet_local",
    "roadrunner": "fleet_local",
    "atlas": "fleet_local",
}

_PUBLIC_HOSTNAME_NOTES: dict[str, str] = {
    "open-webui": "Production UI: webui.forgedc.net (Cloudflare).",
    "mlflow": "Often exposed via dedicated public hostname (e.g. mlflow.forgedc.net).",
}


def _probe_row(url: str, timeout_s: float) -> dict[str, Any]:
    if not url:
        return {"ok": False, "error": "not_configured", "ms": None}
    t0 = time.perf_counter()
    ok, err = route_table.probe_fleet_health(url, timeout_s)
    ms = round((time.perf_counter() - t0) * 1000.0, 1)
    return {"ok": ok, "error": err or None, "ms": ms}


def _self_readiness(
    *,
    mode: str,
    local_url: str,
    public_url: str,
    local_probe: dict[str, Any],
    public_probe: dict[str, Any],
) -> tuple[str, str]:
    if mode == "public":
        return "ready_public", "Routing mode is Force public."
    if mode == "local":
        if not local_url:
            return "not_configured", "Force local but this node local URL is empty."
        if local_probe.get("ok"):
            return "ready_local", "Local Fleet health OK."
        return "local_unreachable", local_probe.get("error") or "local_unreachable"
    if not local_url:
        if public_probe.get("ok"):
            return "ready_public", "No local URL configured; public Fleet health OK."
        return "not_configured", "Set this node local URL on the Routing tab (LAN Caddy, usually :18767)."
    if local_probe.get("ok"):
        return "ready_local", "Local Fleet health OK; Auto can prefer LAN."
    if public_probe.get("ok"):
        return "local_unreachable", "Local probe failed; public health OK (fallback available)."
    return "local_unreachable", "Local and public Fleet health probes failed."


def _peer_readiness(
    *,
    mode: str,
    local_url: str,
    public_url: str,
    local_probe: dict[str, Any],
    public_probe: dict[str, Any],
    would_prefer: str,
) -> tuple[str, str]:
    if not local_url:
        return (
            "not_configured",
            "Add peer local_url in Settings → Connection (LAN Caddy origin, usually http://<lan-ip>:18767).",
        )
    if mode == "public":
        return "ready_public", "Routing mode is Force public."
    if local_probe.get("ok"):
        return "ready_local", "Local Fleet health OK; peer can route over LAN."
    if public_probe.get("ok"):
        return (
            "local_unreachable",
            f"Local probe failed ({local_probe.get('error') or '?'}); public path works.",
        )
    return "local_unreachable", "Local and public Fleet health probes failed."


def _would_prefer_peer(mode: str, local_url: str, local_probe_ok: bool, public_hold: bool) -> str:
    if mode == "local":
        return "local" if local_url else "public"
    if mode == "public" or not local_url:
        return "public"
    if public_hold:
        return "public"
    return "local" if local_probe_ok else "public"


def _apply_peer_state(
    data_dir: Path,
    peer_id: str,
    *,
    mode: str,
    local_url: str,
    local_probe: dict[str, Any],
    public_probe: dict[str, Any],
) -> None:
    if not peer_id:
        return
    if mode == "public":
        route_table.mark_public_forced(data_dir, peer_id)
        return
    if not local_url:
        route_table.update_peer_state(
            data_dir,
            peer_id,
            active_path="public",
            last_switch_reason="network_test_no_local_url",
        )
        return
    if local_probe.get("ok") and mode == "auto":
        route_table.mark_local_ok(data_dir, peer_id, reason="network_test_local_ok")
    elif local_probe.get("ok") and mode == "local":
        route_table.mark_local_ok(data_dir, peer_id, reason="network_test_force_local_ok")
    elif not local_probe.get("ok") and public_probe.get("ok"):
        route_table.mark_public_hold(
            data_dir,
            peer_id,
            str(local_probe.get("error") or "local_unreachable"),
        )
    elif not public_probe.get("ok"):
        route_table.update_peer_state(
            data_dir,
            peer_id,
            active_path="public",
            local_ok=False,
            last_switch_reason="network_test_both_failed",
            last_local_error=str(local_probe.get("error") or ""),
        )


def _policy_for_service(svc: dict[str, Any]) -> tuple[str, str, str]:
    eco_id = str(svc.get("ecosystem_id") or "")
    if not eco_id:
        tid = str(svc.get("type_id") or "")
        sid = str(svc.get("id") or "")
        for comp in ecosystem._COMPONENTS:
            if comp.get("builtin"):
                continue
            row = {"type_id": tid, "id": sid}
            if ecosystem._matches(comp, row):
                eco_id = str(comp.get("id") or "")
                break
    policy = _ECOSYSTEM_POLICY.get(eco_id, "fleet_local")
    note = _PUBLIC_HOSTNAME_NOTES.get(eco_id, "")
    if not note and policy == "fleet_app_gateway":
        note = "Reachable via Fleet /v1/app-gateways/…; LAN follows Fleet peer path."
    elif not note and policy == "fleet_local":
        note = "Fleet admin/API on peer; LAN when peer local_url works."
    return eco_id, policy, note


def _effective_path(policy: str, peer_path: str, *, local_url_set: bool) -> str:
    if policy == "public_hostname":
        return "public"
    if policy in ("fleet_local", "fleet_app_gateway", "fleet_public"):
        if not local_url_set and policy != "public_hostname":
            return "public"
        if peer_path == "local":
            return "local"
        if peer_path == "public":
            return "public"
        return "mixed"
    return "n/a"


def _collect_services(
    data_dir: Path,
    peers: list[dict[str, Any]],
    peer_paths: dict[str, str],
    peer_local_configured: dict[str, bool],
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []

    def add_node_services(
        node_label: str,
        node_id: str | None,
        peer_id: str | None,
        services: list[Any],
        *,
        peer_path: str,
        local_set: bool,
        probe_skipped: bool,
    ) -> None:
        for svc in services:
            if not isinstance(svc, dict):
                continue
            eco_id, policy, note = _policy_for_service(svc)
            sid = str(svc.get("id") or "")
            label = str(svc.get("ecosystem_label") or svc.get("label") or sid)
            eff = _effective_path(policy, peer_path, local_url_set=local_set)
            row_note = note
            if probe_skipped:
                row_note = (row_note + " " if row_note else "") + "(peer unreachable; skipped live check.)"
            elif policy == "public_hostname":
                eff = "public"
            rows.append(
                {
                    "node_id": node_id,
                    "node_label": node_label,
                    "peer_id": peer_id,
                    "service_id": sid,
                    "label": label,
                    "ecosystem_id": eco_id or None,
                    "policy": policy,
                    "effective_path": eff,
                    "note": row_note.strip(),
                    "probe_skipped": probe_skipped,
                }
            )

    local_svc = cluster.container_services_payload(data_dir)
    local_cap = cluster.capacity.capacity_payload(data_dir)
    local_path = peer_paths.get("__self__", "public")
    local_set = bool(route_table.load_table(data_dir).get("self", {}).get("local_url"))
    add_node_services(
        "Local",
        str(local_cap.get("node_id") or ""),
        None,
        cluster._describe_services(local_svc.get("services") or []),
        peer_path=local_path,
        local_set=local_set,
        probe_skipped=False,
    )

    for peer in peers:
        pid = str(peer.get("id") or "")
        label = str(peer.get("label") or pid)
        code, body, _ = remote_peers.proxy_get(data_dir, pid, "/v1/container-services", timeout_s=12.0)
        doc = None
        if 200 <= code < 300:
            try:
                import json

                doc = json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                doc = None
        probe_skipped = doc is None or not doc.get("ok")
        services = cluster._describe_services(doc.get("services") or []) if isinstance(doc, dict) else []
        ppath = peer_paths.get(pid, "public")
        add_node_services(
            label,
            None,
            pid,
            services,
            peer_path=ppath,
            local_set=bool(peer_local_configured.get(pid)),
            probe_skipped=probe_skipped,
        )
    return rows


def run_network_test(data_dir: Path, *, apply_state: bool = True) -> dict[str, Any]:
    table = route_table.load_table(data_dir)
    mode = str(table.get("mode") or "auto")
    timeout_s = float(table.get("local_timeout_s") or 2.0)
    self_doc = table.get("self") if isinstance(table.get("self"), dict) else {}
    self_local = route_table.peer_local_url({"local_url": self_doc.get("local_url")})
    self_public = route_table.peer_public_url({"base_url": self_doc.get("public_url")})

    self_local_probe = _probe_row(self_local, timeout_s)
    self_public_probe = _probe_row(self_public, timeout_s) if self_public else _probe_row(
        "", timeout_s
    )

    self_ready, self_detail = _self_readiness(
        mode=mode,
        local_url=self_local,
        public_url=self_public,
        local_probe=self_local_probe,
        public_probe=self_public_probe,
    )

    peers_raw = [
        remote_peers.get_peer(data_dir, str(p.get("id") or ""))
        for p in remote_peers.list_peers(data_dir).get("peers") or []
        if isinstance(p, dict)
    ]
    peers_raw = [p for p in peers_raw if p]
    peer_rows: list[dict[str, Any]] = []
    peer_paths: dict[str, str] = {}
    peer_local_configured: dict[str, bool] = {}

    counts = {
        "peers_ready_local": 0,
        "peers_public_only": 0,
        "peers_not_configured": 0,
    }

    for peer in peers_raw:
        pid = str(peer.get("id") or "")
        label = str(peer.get("label") or pid)
        local_url = route_table.peer_local_url(peer)
        public_url = route_table.peer_public_url(peer)
        peer_local_configured[pid] = bool(local_url)
        local_probe = _probe_row(local_url, timeout_s)
        public_probe = _probe_row(public_url, timeout_s)
        st = route_table.peer_state(data_dir, pid)
        public_hold = bool(st.get("public_hold"))
        would_prefer = _would_prefer_peer(
            mode, local_url, bool(local_probe.get("ok")), public_hold
        )
        readiness, detail = _peer_readiness(
            mode=mode,
            local_url=local_url,
            public_url=public_url,
            local_probe=local_probe,
            public_probe=public_probe,
            would_prefer=would_prefer,
        )
        if readiness == "ready_local":
            counts["peers_ready_local"] += 1
        elif readiness == "not_configured":
            counts["peers_not_configured"] += 1
        else:
            counts["peers_public_only"] += 1

        active = st.get("active_path") or route_table.choose_origin(data_dir, peer).get("path") or "public"
        peer_paths[pid] = would_prefer if mode == "auto" else (mode if local_url or mode != "local" else "public")

        if apply_state:
            _apply_peer_state(
                data_dir,
                pid,
                mode=mode,
                local_url=local_url,
                local_probe=local_probe,
                public_probe=public_probe,
            )

        peer_rows.append(
            {
                "id": pid,
                "label": label,
                "local_url": local_url,
                "public_url": public_url,
                "probes": {"local": local_probe, "public": public_probe},
                "current_active_path": active,
                "would_prefer": would_prefer,
                "readiness": readiness,
                "detail": detail,
            }
        )

    self_path = "public"
    if mode == "local" and self_local:
        self_path = "local"
    elif mode == "auto" and self_local and self_local_probe.get("ok"):
        self_path = "local"
    elif mode == "public":
        self_path = "public"
    peer_paths["__self__"] = self_path

    services = _collect_services(data_dir, peers_raw, peer_paths, peer_local_configured)
    svc_local = sum(1 for s in services if s.get("effective_path") == "local")
    svc_public = sum(1 for s in services if s.get("policy") == "public_hostname")
    svc_mixed = sum(1 for s in services if s.get("effective_path") == "mixed")

    return {
        "ok": True,
        "schema": _SCHEMA,
        "tested_at": time.time(),
        "apply_state": apply_state,
        "summary": {
            "mode": mode,
            "peers_ready_local": counts["peers_ready_local"],
            "peers_public_only": counts["peers_public_only"],
            "peers_not_configured": counts["peers_not_configured"],
            "services_local_capable": svc_local,
            "services_public_required": svc_public,
            "services_mixed": svc_mixed,
        },
        "self": {
            "local_url": self_local,
            "public_url": self_public,
            "local_configured": bool(self_local),
            "probes": {"local": self_local_probe, "public": self_public_probe},
            "readiness": self_ready,
            "detail": self_detail,
            "would_prefer": self_path,
        },
        "peers": peer_rows,
        "services": services,
    }