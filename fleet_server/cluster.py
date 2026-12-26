"""Mesh cluster view: capacity + managed services + container stats per node."""

from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fleet_server import capacity, container_layout, ecosystem, forge_llm_service, host_container_stats, managed_compose_service, remote_peers

_CLUSTER_VIEW_SCHEMA = "forge.fleet.cluster.v1"

_CLUSTER_LOCK = threading.Lock()
_CLUSTER_CACHE: dict[str, Any] = {"at": 0.0, "payload": None}
_CLUSTER_CACHE_TTL_S = 8.0
_PEER_STATS_TIMEOUT_S = 25.0


def _service_status(rec: dict[str, Any]) -> dict[str, Any] | None:
    if str(rec.get("type_id")) == "forge_llm":
        return forge_llm_service.status_for_record(rec)
    return managed_compose_service.status_for_record(rec)


def container_services_payload(data_dir: Path) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    for rec in container_layout.list_service_records(data_dir):
        row = dict(rec)
        type_id = str(rec.get("type_id") or "").strip()
        eff = container_layout.effective_type_by_id(data_dir, type_id)
        if eff is not None:
            caps = eff.get("effective_capabilities")
            if isinstance(caps, dict) and bool(caps.get("api_manage_services")):
                row["status"] = _service_status(rec)
            desc = str(eff.get("description") or "").strip()
            if desc:
                row["type_description"] = desc
        rows.append(row)
    return {
        "ok": True,
        "services": rows,
        "paths": container_layout.layout_paths_payload(data_dir),
    }


def _json_peer_payload(body: bytes, code: int) -> dict[str, Any] | None:
    if not (200 <= code < 300):
        return None
    try:
        doc = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    return doc if isinstance(doc, dict) else None


def _describe_services(services: list[Any]) -> list[dict[str, Any]]:
    described: list[dict[str, Any]] = []
    catalog = {str(comp.get("id")): comp for comp in ecosystem._COMPONENTS}
    for svc in services:
        if not isinstance(svc, dict):
            continue
        row = dict(svc)
        summary = ""
        for comp in ecosystem._COMPONENTS:
            if comp.get("builtin"):
                continue
            if ecosystem._matches(comp, row):
                summary = str(comp.get("summary") or "")
                row["ecosystem_id"] = comp.get("id")
                row["ecosystem_label"] = comp.get("label")
                break
        label = str(row.get("label") or row.get("id") or "")
        type_desc = str(row.get("type_description") or "")
        row["description"] = summary or type_desc or label
        if catalog and not row.get("description"):
            row["description"] = label
        described.append(row)
    return described


def _check(*, ok: bool, error: str | None = None, http_status: int | None = None) -> dict[str, Any]:
    row: dict[str, Any] = {
        "ok": bool(ok),
        "unknown": not bool(ok),
        "observed": bool(ok),
        "error": None if ok else (str(error) if error else "check_failed"),
    }
    if http_status is not None:
        row["http_status"] = int(http_status)
    return row


def _observed_at_iso(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=timezone.utc).isoformat()


def _presence_instances(matrix: dict[str, Any] | None, *, node_id: str | None = None) -> list[dict[str, Any]]:
    if not isinstance(matrix, dict):
        return []
    out: list[dict[str, Any]] = []
    for cell in matrix.get("cells") or []:
        if not isinstance(cell, dict):
            continue
        cell_node = str(cell.get("node_id") or "")
        if node_id and cell_node and cell_node != node_id:
            continue
        for inst in cell.get("instances") or []:
            if not isinstance(inst, dict):
                continue
            row = dict(inst)
            row["node_id"] = cell_node
            row["purpose"] = cell.get("purpose")
            out.append(row)
    return out


def _local_presence(db_path: Path | None) -> list[dict[str, Any]]:
    if db_path is None or not db_path.is_file():
        return []
    from fleet_server import presence, store

    conn = store.connect(db_path)
    try:
        matrix = presence.matrix(conn)
    finally:
        conn.close()
    local = str(matrix.get("node_id") or "")
    return _presence_instances(matrix, node_id=local or None)


def _local_node(data_dir: Path, *, use_cache: bool, db_path: Path | None = None) -> dict[str, Any]:
    cap = capacity.capacity_payload(data_dir)
    svc = container_services_payload(data_dir)
    stats = host_container_stats.container_stats_payload(use_cache=use_cache)
    partial_errors: list[str] = []
    if not stats.get("ok"):
        err = str(stats.get("docker_ps_error") or "container_stats_failed")
        partial_errors.append(err)
    from fleet_server import route_table

    table = route_table.load_table(data_dir)
    self_urls = table.get("self") if isinstance(table.get("self"), dict) else {}
    mode = str(table.get("mode") or "auto")
    local_url = str(self_urls.get("local_url") or "")
    public_url = str(self_urls.get("public_url") or "")
    active = "public"
    if mode == "local" and local_url:
        active = "local"
    elif mode == "auto" and local_url:
        active = "local"
    services = svc.get("services") if isinstance(svc.get("services"), list) else []
    probed = time.time()
    stats_ok = bool(stats.get("ok"))
    stats_err = None if stats_ok else str(stats.get("docker_ps_error") or "container_stats_failed")
    checks = {
        "capacity": _check(ok=True),
        "services": _check(ok=True),
        "containers": _check(ok=stats_ok, error=stats_err),
        "presence": _check(ok=True),
    }
    container_stats = dict(stats) if isinstance(stats, dict) else {"ok": False}
    if not stats_ok:
        container_stats["unknown"] = True
        container_stats["containers"] = None
    return {
        "scope": "local",
        "peer_id": None,
        "label": "Local",
        "ok": len(partial_errors) == 0,
        "probed_at": probed,
        "observed_at": probed,
        "observed_at_iso": _observed_at_iso(probed),
        "node_id": cap.get("node_id"),
        "role": cap.get("role"),
        "capacity": cap.get("capacity"),
        "degraded": cap.get("degraded"),
        "services": _describe_services(services),
        "presence": _local_presence(db_path),
        "container_stats": container_stats,
        "errors": partial_errors,
        "checks": checks,
        "inventory_unknown": not stats_ok,
        "route_mode": mode,
        "local_url": local_url,
        "public_url": public_url,
        "active_path": active,
    }


def _peer_node(data_dir: Path, peer: dict[str, Any], *, use_cache: bool) -> dict[str, Any]:
    pid = str(peer.get("id") or "")
    label = str(peer.get("label") or pid)
    probed = time.time()
    row: dict[str, Any] = {
        "scope": "peer",
        "peer_id": pid,
        "label": label,
        "ok": False,
        "probed_at": probed,
        "observed_at": probed,
        "observed_at_iso": _observed_at_iso(probed),
        "errors": [],
        "checks": {},
    }
    refresh_q = "" if use_cache else "?refresh=1"
    code, body, _ = remote_peers.proxy_get(data_dir, pid, "/v1/capacity")
    cap_doc = _json_peer_payload(body, code)
    if cap_doc and cap_doc.get("ok"):
        row["capacity"] = cap_doc.get("capacity")
        row["node_id"] = cap_doc.get("node_id")
        row["role"] = cap_doc.get("role")
        row["degraded"] = cap_doc.get("degraded")
        row["checks"]["capacity"] = _check(ok=True, http_status=code)
    else:
        err = cap_doc.get("error") if isinstance(cap_doc, dict) else None
        msg = err or f"capacity_http_{code}"
        row["errors"].append(msg)
        row["capacity"] = None
        row["checks"]["capacity"] = _check(ok=False, error=msg, http_status=code)

    code2, body2, _ = remote_peers.proxy_get(data_dir, pid, "/v1/container-services")
    svc_doc = _json_peer_payload(body2, code2)
    if svc_doc and svc_doc.get("ok"):
        raw_services = svc_doc.get("services") if isinstance(svc_doc.get("services"), list) else []
        row["services"] = _describe_services(raw_services)
        row["checks"]["services"] = _check(ok=True, http_status=code2)
    else:
        err = svc_doc.get("error") if isinstance(svc_doc, dict) else None
        msg = err or f"container_services_http_{code2}"
        row["services"] = None
        row["errors"].append(msg)
        row["checks"]["services"] = _check(ok=False, error=msg, http_status=code2)

    code_p, body_p, _ = remote_peers.proxy_get(data_dir, pid, "/v1/presence")
    presence_doc = _json_peer_payload(body_p, code_p)
    if presence_doc:
        row["presence"] = _presence_instances(presence_doc)
        row["checks"]["presence"] = _check(ok=True, http_status=code_p)
    else:
        row["presence"] = None
        row["checks"]["presence"] = _check(
            ok=False,
            error=f"presence_http_{code_p}",
            http_status=code_p,
        )

    stats_path = f"/v1/host/container-stats{refresh_q}"
    code3, body3, _ = remote_peers.proxy_get(
        data_dir,
        pid,
        stats_path,
        timeout_s=_PEER_STATS_TIMEOUT_S,
    )
    stats_doc = _json_peer_payload(body3, code3)
    if stats_doc and stats_doc.get("ok"):
        row["container_stats"] = stats_doc
        row["checks"]["containers"] = _check(ok=True, http_status=code3)
    elif stats_doc:
        err = str(stats_doc.get("docker_ps_error") or f"container_stats_http_{code3}")
        row["container_stats"] = {"ok": False, "unknown": True, "containers": None, "docker_ps_error": err}
        row["errors"].append(err)
        row["checks"]["containers"] = _check(ok=False, error=err, http_status=code3)
    else:
        err = f"container_stats_http_{code3}"
        row["container_stats"] = {"ok": False, "unknown": True, "containers": None}
        row["errors"].append(err)
        row["checks"]["containers"] = _check(ok=False, error=err, http_status=code3)

    from fleet_server import route_table

    row.update(route_table.peer_view(data_dir, peer))
    row["ok"] = len(row["errors"]) == 0
    row["inventory_unknown"] = not (
        row["checks"].get("capacity", {}).get("ok")
        and row["checks"].get("services", {}).get("ok")
        and row["checks"].get("containers", {}).get("ok")
    )
    if row["errors"]:
        row["error"] = row["errors"][0]
    return row


def cluster_payload(
    data_dir: Path,
    *,
    use_cache: bool = True,
    cache_ttl_s: float = _CLUSTER_CACHE_TTL_S,
    db_path: Path | None = None,
) -> dict[str, Any]:
    now = time.time()
    if use_cache:
        with _CLUSTER_LOCK:
            cached = _CLUSTER_CACHE.get("payload")
            cached_at = float(_CLUSTER_CACHE.get("at") or 0.0)
            if isinstance(cached, dict) and (now - cached_at) < cache_ttl_s:
                out = json.loads(json.dumps(cached))
                out["cached"] = True
                out["cache_age_s"] = round(now - cached_at, 1)
                return out

    nodes: list[dict[str, Any]] = [_local_node(data_dir, use_cache=use_cache, db_path=db_path)]
    listed = remote_peers.list_peers(data_dir)
    for peer in listed.get("peers") or []:
        if not isinstance(peer, dict):
            continue
        full = remote_peers.get_peer(data_dir, str(peer.get("id") or ""))
        if full is None:
            continue
        nodes.append(_peer_node(data_dir, full, use_cache=use_cache))

    payload = {
        "ok": True,
        "schema_version": _CLUSTER_VIEW_SCHEMA,
        "observed_at": now,
        "observed_at_iso": _observed_at_iso(now),
        "cache_ttl_s": cache_ttl_s,
        "cached": False,
        "nodes": nodes,
        "ecosystem": ecosystem.ecosystem_view(nodes),
    }
    with _CLUSTER_LOCK:
        _CLUSTER_CACHE["at"] = now
        _CLUSTER_CACHE["payload"] = json.loads(json.dumps(payload))
    return payload


def job_matches_service(job: dict[str, Any], service_id: str, container_names: list[str] | None = None) -> bool:
    """True when a job preview or detail names this service or one of its containers."""
    sid = str(service_id or "").strip().lower()
    if not sid or not isinstance(job, dict):
        return False
    meta = job.get("meta") if isinstance(job.get("meta"), dict) else {}
    if str(meta.get("rollout_service_id") or "").strip().lower() == sid:
        return True
    hay = " ".join(
        str(job.get(key) or "")
        for key in ("workload_title", "argv_preview", "kind", "id")
    ).lower()
    if sid in hay:
        return True
    for name in container_names or []:
        token = str(name or "").strip().lower()
        if token and token in hay:
            return True
    return False


def reset_cluster_cache() -> None:
    """Clear cluster cache (tests only)."""
    global _CLUSTER_CACHE
    _CLUSTER_CACHE = {"at": 0.0, "payload": None}