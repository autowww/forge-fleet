"""Join opted-in catalog rows with live Fleet container/app schema."""

from __future__ import annotations

import json
import socket
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from fleet_server import container_layout, fleet_apps, install_channel
from fleet_server.fleet_deployer.catalog import catalog_ids, load_catalog
from fleet_server.fleet_deployer.runtime import read_runtime

UNMIGRATED_HINTS = (
    ("market-studio", "forge_market_studio"),
    ("market-studio-dev", "forge_market_studio"),
    ("forge-llm", "forge_llm"),
    ("default", "forge_llm"),
)


def _hostname() -> str:
    try:
        return socket.gethostname().split(".")[0].lower()
    except OSError:
        return "local"


def _probe_health(url: str) -> dict[str, Any]:
    if not url:
        return {"ok": None, "status": "unprobed"}
    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=3) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            code = int(getattr(resp, "status", 200) or 200)
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return {"ok": False, "status": "unreachable"}
    body: dict[str, Any] = {}
    try:
        parsed = json.loads(raw) if raw else {}
        if isinstance(parsed, dict):
            body = parsed
    except json.JSONDecodeError:
        body = {}
    return {"ok": code < 400, "status": "ok" if code < 400 else "error", "http_status": code, "body": body}


def _service_index(data_dir: Path) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for rec in container_layout.list_service_records(data_dir):
        sid = str(rec.get("id") or "").strip()
        if sid:
            out[sid] = rec
    return out


def _version_for_app(data_dir: Path, app: dict[str, Any], health: dict[str, Any]) -> tuple[str | None, str | None]:
    probe = app.get("version_probe")
    if probe == "runtime":
        rt = read_runtime(data_dir, app["app_id"])
        ver = rt.get("version")
        sha = rt.get("git_sha")
        return (str(ver) if ver else None, str(sha) if sha else None)
    if probe == "health":
        body = health.get("body") if isinstance(health.get("body"), dict) else {}
        versions = body.get("versions") if isinstance(body.get("versions"), dict) else {}
        ver = body.get("version") or versions.get("backend") or versions.get("package")
        sha = body.get("git_sha") or versions.get("git_sha")
        return (str(ver) if ver else None, str(sha) if sha else None)
    if probe == "install_channel":
        payload = install_channel.install_channel_payload(data_dir)
        ver = payload.get("apt_user_version") or payload.get("apt_system_version")
        return (str(ver) if ver else None, None)
    if probe == "fleet_app":
        for row in fleet_apps.list_installed(data_dir):
            if str(row.get("id") or "") == app["app_id"]:
                ver = row.get("version")
                return (str(ver) if ver else None, None)
        return (None, None)
    return (None, None)


def _migrated_row(data_dir: Path, app: dict[str, Any], services: dict[str, dict[str, Any]], types_doc: dict[str, Any]) -> dict[str, Any]:
    health = _probe_health(str(app.get("health_url") or ""))
    if app.get("version_probe") == "runtime":
        rt = read_runtime(data_dir, app["app_id"])
        if health.get("ok") is None:
            health = {"ok": bool(rt.get("healthy")), "status": "runtime"}
    version, sha = _version_for_app(data_dir, app, health)
    sid = str(app.get("container_service_id") or "")
    rec = services.get(sid) if sid else None
    type_id = str(app.get("type_id") or (rec or {}).get("type_id") or "")
    type_ids = {str(t.get("id") or "") for t in (types_doc.get("types") or []) if isinstance(t, dict)}
    return {
        "app_id": app["app_id"],
        "migrated": True,
        "host": app.get("host"),
        "environment": app.get("environment"),
        "runtime_kind": app.get("runtime_kind"),
        "deploy_channel": app.get("deploy_channel"),
        "version": version,
        "git_sha": sha,
        "health": {k: v for k, v in health.items() if k != "body"},
        "type_id": type_id or None,
        "type_known": (type_id in type_ids) if type_id else None,
        "container_service_id": sid or None,
        "compose_root": (rec or {}).get("compose_root") if rec else None,
        "compose_files": (rec or {}).get("compose_files") if rec else None,
        "unit": app.get("unit") or None,
    }


def _unmigrated_rows(data_dir: Path, migrated: set[str], services: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for sid, rec in services.items():
        if sid in migrated:
            continue
        seen.add(sid)
        rows.append(
            {
                "app_id": sid,
                "migrated": False,
                "host": "local",
                "runtime_kind": "compose",
                "deploy_channel": None,
                "version": None,
                "git_sha": None,
                "health": {"ok": None, "status": "unmanaged_by_deployer"},
                "type_id": rec.get("type_id"),
                "container_service_id": sid,
                "compose_root": rec.get("compose_root"),
                "compose_files": rec.get("compose_files"),
            }
        )
    for sid, type_id in UNMIGRATED_HINTS:
        if sid in migrated or sid in seen:
            continue
        rows.append(
            {
                "app_id": sid,
                "migrated": False,
                "host": "local",
                "runtime_kind": "compose",
                "deploy_channel": None,
                "version": None,
                "health": {"ok": None, "status": "not_in_catalog"},
                "type_id": type_id,
                "container_service_id": sid,
                "compose_root": None,
            }
        )
    return rows


def inventory_payload(data_dir: Path, *, include_peers: bool = False) -> dict[str, Any]:
    catalog = load_catalog(data_dir)
    types_doc = container_layout.load_types(data_dir)
    services = _service_index(data_dir)
    migrated = catalog_ids(data_dir)
    apps = [_migrated_row(data_dir, app, services, types_doc) for app in catalog["apps"]]
    apps.extend(_unmigrated_rows(data_dir, migrated, services))
    channel = install_channel.install_channel_payload(data_dir)
    payload: dict[str, Any] = {
        "ok": True,
        "host": _hostname(),
        "install_channel": channel.get("install_channel"),
        "container_types": [
            {"id": t.get("id"), "category_id": t.get("category_id"), "container_class": t.get("container_class")}
            for t in (types_doc.get("types") or [])
            if isinstance(t, dict)
        ],
        "apps": apps,
    }
    if include_peers:
        payload["peers"] = _peer_inventories(data_dir)
    return payload


def _peer_inventories(data_dir: Path) -> list[dict[str, Any]]:
    from fleet_server import remote_peers

    out: list[dict[str, Any]] = []
    listed = remote_peers.list_peers(data_dir)
    peers = listed.get("peers") if isinstance(listed, dict) else listed
    if not isinstance(peers, list):
        return out
    for peer in peers:
        if not isinstance(peer, dict):
            continue
        pid = str(peer.get("id") or "")
        if not pid:
            continue
        code, raw, _ctype = remote_peers.proxy_get(data_dir, pid, "/v1/fleet-deployer/inventory")
        row: dict[str, Any] = {"peer_id": pid, "http_status": code}
        try:
            body = json.loads(raw.decode("utf-8")) if raw else {}
        except (UnicodeDecodeError, json.JSONDecodeError):
            body = {}
        if isinstance(body, dict) and body.get("ok"):
            row["inventory"] = body
        else:
            row["error"] = "peer_inventory_failed"
        out.append(row)
    return out
