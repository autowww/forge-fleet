"""Opt-in fleet-deployer catalog. Unlisted apps stay on existing rollout routes."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from fleet_server.fleet_deployer.paths import catalog_file, etc_dir

APP_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
CHANNELS = frozenset({"apt", "git", "compose", "systemd_user", "fleet_app_zip"})
RUNTIME_KINDS = frozenset({"compose", "systemd_user", "apt", "git", "fleet_app_zip"})
PROBES = frozenset({"runtime", "health", "install_channel", "fleet_app"})
FORBIDDEN_APP_IDS = frozenset({"market-studio", "market-studio-dev"})

_DEFAULT_CATALOG = Path(__file__).with_name("default_catalog.json")


def _read_json(path: Path) -> dict[str, Any]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("catalog_not_object")
    return raw


def default_catalog() -> dict[str, Any]:
    return _read_json(_DEFAULT_CATALOG)


def validate_app(row: dict[str, Any]) -> dict[str, Any]:
    app_id = str(row.get("app_id") or "").strip()
    if not APP_ID_RE.match(app_id):
        raise ValueError("invalid_app_id")
    if app_id in FORBIDDEN_APP_IDS:
        raise ValueError("app_not_migrated")
    channel = str(row.get("deploy_channel") or "").strip()
    kind = str(row.get("runtime_kind") or "").strip()
    probe = str(row.get("version_probe") or "").strip()
    if channel not in CHANNELS:
        raise ValueError("invalid_deploy_channel")
    if kind not in RUNTIME_KINDS:
        raise ValueError("invalid_runtime_kind")
    if probe not in PROBES:
        raise ValueError("invalid_version_probe")
    host = str(row.get("host") or "").strip()
    if not host:
        raise ValueError("host_required")
    requires = row.get("requires") or []
    if not isinstance(requires, list):
        raise ValueError("invalid_requires")
    clean_req: list[dict[str, str]] = []
    for item in requires:
        if not isinstance(item, dict):
            raise ValueError("invalid_requires")
        rid = str(item.get("app_id") or "").strip()
        rng = str(item.get("range") or "").strip()
        if not rid or not rng:
            raise ValueError("invalid_requires")
        clean_req.append({"app_id": rid, "range": rng})
    backup = row.get("backup") if isinstance(row.get("backup"), dict) else {}
    out = {
        "app_id": app_id,
        "host": host,
        "environment": str(row.get("environment") or "").strip(),
        "runtime_kind": kind,
        "deploy_channel": channel,
        "version_probe": probe,
        "requires": clean_req,
        "backup": {"enabled": bool(backup.get("enabled"))},
        "health_url": str(row.get("health_url") or "").strip(),
        "type_id": str(row.get("type_id") or "").strip(),
        "container_service_id": str(row.get("container_service_id") or "").strip(),
        "unit": str(row.get("unit") or "").strip(),
        "git_remote": str(row.get("git_remote") or "").strip(),
        "apt_package": str(row.get("apt_package") or "").strip(),
        "image": str(row.get("image") or "").strip(),
        "notes": str(row.get("notes") or "").strip(),
    }
    life = row.get("lifecycle")
    if isinstance(life, dict):
        out["lifecycle"] = {
            "prepare_url": str(life.get("prepare_url") or "").strip(),
            "readiness_url": str(life.get("readiness_url") or "").strip(),
        }
    return out


def validate_catalog(doc: dict[str, Any]) -> dict[str, Any]:
    if int(doc.get("schema_version") or 0) != 1:
        raise ValueError("unsupported_schema_version")
    apps_in = doc.get("apps")
    if not isinstance(apps_in, list):
        raise ValueError("apps_required")
    apps = [validate_app(row) for row in apps_in if isinstance(row, dict)]
    ids = [a["app_id"] for a in apps]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate_app_id")
    if any(app_id in FORBIDDEN_APP_IDS for app_id in ids):
        raise ValueError("app_not_migrated")
    return {"schema_version": 1, "apps": apps}


def seed_catalog(data_dir: Path) -> dict[str, Any]:
    path = catalog_file(data_dir)
    if path.is_file():
        return load_catalog(data_dir)
    etc_dir(data_dir).mkdir(parents=True, exist_ok=True)
    doc = validate_catalog(default_catalog())
    path.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    return doc


def load_catalog(data_dir: Path) -> dict[str, Any]:
    path = catalog_file(data_dir)
    if not path.is_file():
        return seed_catalog(data_dir)
    return validate_catalog(_read_json(path))


def save_catalog(data_dir: Path, doc: dict[str, Any]) -> dict[str, Any]:
    clean = validate_catalog(doc)
    etc_dir(data_dir).mkdir(parents=True, exist_ok=True)
    catalog_file(data_dir).write_text(json.dumps(clean, indent=2) + "\n", encoding="utf-8")
    return clean


def app_by_id(data_dir: Path, app_id: str) -> dict[str, Any] | None:
    sid = str(app_id or "").strip()
    for row in load_catalog(data_dir)["apps"]:
        if row["app_id"] == sid:
            return row
    return None


def catalog_ids(data_dir: Path) -> set[str]:
    return {row["app_id"] for row in load_catalog(data_dir)["apps"]}
