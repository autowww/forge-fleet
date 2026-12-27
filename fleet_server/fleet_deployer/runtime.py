"""Local runtime stamps used by dummy executors and version probes."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fleet_server.fleet_deployer.paths import runtime_dir


def read_runtime(data_dir: Path, app_id: str) -> dict[str, Any]:
    root = runtime_dir(data_dir, app_id)
    path = root / "state.json"
    if not path.is_file():
        return {"app_id": app_id, "version": None, "git_sha": None, "healthy": False}
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"app_id": app_id, "version": None, "git_sha": None, "healthy": False}
    if not isinstance(doc, dict):
        return {"app_id": app_id, "version": None, "git_sha": None, "healthy": False}
    return {
        "app_id": app_id,
        "version": doc.get("version"),
        "git_sha": doc.get("git_sha"),
        "healthy": bool(doc.get("healthy")),
        "previous_version": doc.get("previous_version"),
        "previous_sha": doc.get("previous_sha"),
        "channel": doc.get("channel"),
    }


def write_runtime(
    data_dir: Path,
    app_id: str,
    *,
    version: str,
    git_sha: str,
    channel: str,
    healthy: bool = True,
) -> dict[str, Any]:
    prev = read_runtime(data_dir, app_id)
    root = runtime_dir(data_dir, app_id)
    root.mkdir(parents=True, exist_ok=True)
    doc = {
        "app_id": app_id,
        "version": version,
        "git_sha": git_sha,
        "healthy": healthy,
        "previous_version": prev.get("version"),
        "previous_sha": prev.get("git_sha"),
        "channel": channel,
    }
    (root / "state.json").write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    return doc


def restore_runtime(data_dir: Path, app_id: str) -> dict[str, Any]:
    prev = read_runtime(data_dir, app_id)
    version = str(prev.get("previous_version") or "")
    sha = str(prev.get("previous_sha") or "")
    if not version:
        return {"ok": False, "error": "no_previous_runtime", "app_id": app_id}
    return {
        "ok": True,
        **write_runtime(
            data_dir,
            app_id,
            version=version,
            git_sha=sha or version,
            channel=str(prev.get("channel") or "compose"),
        ),
    }
