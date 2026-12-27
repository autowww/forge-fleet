"""Per-app fleet-deployer slots, independent of existing rollout slots."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fleet_server.fleet_deployer.paths import slots_dir


def _path(data_dir: Path, app_id: str) -> Path:
    return slots_dir(data_dir) / f"{app_id}.json"


def read_slot(data_dir: Path, app_id: str) -> dict[str, Any]:
    path = _path(data_dir, app_id)
    if not path.is_file():
        return {"held": False, "app_id": app_id}
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"held": False, "app_id": app_id}
    if not isinstance(doc, dict):
        return {"held": False, "app_id": app_id}
    return {"held": True, "app_id": app_id, **doc}


def try_acquire(data_dir: Path, app_id: str, plan_id: str) -> dict[str, Any]:
    current = read_slot(data_dir, app_id)
    if current.get("held") and current.get("plan_id") != plan_id:
        return {"ok": False, "error": "slot_held", "app_id": app_id, "plan_id": current.get("plan_id")}
    slots_dir(data_dir).mkdir(parents=True, exist_ok=True)
    doc = {
        "plan_id": plan_id,
        "acquired_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    _path(data_dir, app_id).write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    return {"ok": True, "app_id": app_id, "plan_id": plan_id}


def release(data_dir: Path, app_id: str, plan_id: str) -> None:
    current = read_slot(data_dir, app_id)
    if current.get("held") and current.get("plan_id") not in (None, plan_id):
        return
    path = _path(data_dir, app_id)
    if path.is_file():
        path.unlink()
