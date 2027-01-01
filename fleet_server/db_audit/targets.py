"""Enrolled DB-audit targets. Secret values never leave the host environment."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,95}$")
_TOKEN_RE = re.compile(r"^[A-Za-z0-9_.-]{1,96}$")
ADAPTERS = frozenset({"pg16", "unsupported"})
PROFILES = frozenset({"core", "pg16", "forge", "stream", "ml", "rag"})
FORBIDDEN_KEYS = frozenset(
    {
        "dsn",
        "database_url",
        "url",
        "host",
        "hostname",
        "password",
        "secret",
        "sql",
        "conninfo",
    }
)


def targets_path(data_dir: Path) -> Path:
    return data_dir / "etc" / "db-audit-targets.json"


def _require(test: bool, message: str) -> None:
    if not test:
        raise ValueError(message)


def reject_forbidden_fields(payload: dict[str, Any]) -> None:
    lowered = {str(key).strip().lower() for key in payload}
    bad = sorted(lowered & FORBIDDEN_KEYS)
    _require(not bad, "forbidden_field:" + ",".join(bad))


def normalize_target(raw: dict[str, Any]) -> dict[str, Any]:
    _require(isinstance(raw, dict), "invalid_target")
    reject_forbidden_fields(raw)
    target_id = str(raw.get("id") or "").strip()
    _require(bool(_ID_RE.match(target_id)), "invalid_target_id")
    kind = str(raw.get("kind") or "database").strip()
    _require(kind in {"cluster", "instance", "database", "group"}, "invalid_kind")
    adapter = str(raw.get("adapter") or "pg16").strip()
    _require(adapter in ADAPTERS, "invalid_adapter")
    profiles = raw.get("profiles") or ["core"]
    _require(isinstance(profiles, list) and profiles, "invalid_profiles")
    clean_profiles = []
    for item in profiles:
        name = str(item).strip()
        _require(name in PROFILES, "invalid_profile")
        if name not in clean_profiles:
            clean_profiles.append(name)
    _require("core" in clean_profiles, "core_profile_required")
    peer_id = str(raw.get("peer_id") or "").strip()
    if peer_id:
        _require(bool(_TOKEN_RE.match(peer_id)), "invalid_peer_id")
    container = str(raw.get("container") or "").strip()
    database = str(raw.get("database") or "").strip()
    observer_user = str(raw.get("observer_user") or "").strip()
    secret_env = str(raw.get("observer_secret_env") or "").strip()
    if secret_env:
        _require(bool(re.fullmatch(r"[A-Z][A-Z0-9_]{1,63}", secret_env)), "invalid_secret_env")
    return {
        "id": target_id,
        "kind": kind,
        "cluster": str(raw.get("cluster") or "forge").strip() or "forge",
        "node": str(raw.get("node") or "").strip(),
        "peer_id": peer_id,
        "instance": str(raw.get("instance") or container or target_id).strip(),
        "database": database,
        "adapter": adapter,
        "profiles": clean_profiles,
        "owner": str(raw.get("owner") or "").strip(),
        "workload_profile": str(raw.get("workload_profile") or "").strip(),
        "container": container,
        "observer_user": observer_user,
        "observer_secret_env": secret_env,
        "maintenance": bool(raw.get("maintenance")),
        "enabled": bool(raw.get("enabled", True)),
    }


def load_targets(data_dir: Path) -> list[dict[str, Any]]:
    path = targets_path(data_dir)
    if not path.is_file():
        return []
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    rows = doc.get("targets") if isinstance(doc, dict) else doc
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in rows or []:
        if not isinstance(raw, dict):
            continue
        try:
            row = normalize_target(raw)
        except ValueError:
            continue
        if row["id"] in seen:
            continue
        seen.add(row["id"])
        out.append(row)
    return out


def save_targets(data_dir: Path, rows: list[dict[str, Any]]) -> None:
    path = targets_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"targets": rows}, indent=2) + "\n", encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass


def upsert_target(data_dir: Path, raw: dict[str, Any]) -> dict[str, Any]:
    row = normalize_target(raw)
    rows = [item for item in load_targets(data_dir) if item["id"] != row["id"]]
    rows.append(row)
    rows.sort(key=lambda item: item["id"])
    save_targets(data_dir, rows)
    return row


def public_target(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "kind": row["kind"],
        "cluster": row["cluster"],
        "node": row["node"],
        "peer_id": row["peer_id"],
        "instance": row["instance"],
        "database": row["database"],
        "adapter": row["adapter"],
        "profiles": list(row["profiles"]),
        "owner": row["owner"],
        "workload_profile": row["workload_profile"],
        "container": row["container"],
        "observer_user": row["observer_user"],
        "observer_secret_configured": bool(row.get("observer_secret_env")),
        "maintenance": row["maintenance"],
        "enabled": row["enabled"],
        "local": not bool(row["peer_id"]),
    }
