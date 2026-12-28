"""Fleet host storage report using shared Market Studio categories."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fleet_server import cleanup, space_guardian


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _store(
    store_id: str,
    *,
    label: str,
    locator: str,
    bytes_val: int | None,
    records: int | None = None,
    byte_confidence: str = "measured",
) -> dict[str, Any]:
    return {
        "id": store_id,
        "category_id": "host_runtime",
        "label": label,
        "locator": locator,
        "bytes": bytes_val,
        "records": records,
        "byte_confidence": byte_confidence,
        "children": [],
    }


def storage_report(data_dir: Path, db_path: Path) -> dict[str, Any]:
    inventory = cleanup.inventory(data_dir, db_path)
    space = space_guardian.space_status(data_dir, db_path)
    stores: list[dict[str, Any]] = []

    backups = inventory.get("rollout_backups") or {}
    stores.append(
        _store(
            "rollout_backups",
            label="Rollout backups",
            locator=str(backups.get("backup_root") or data_dir / "backups"),
            bytes_val=int(backups.get("total_bytes") or 0),
            records=int(backups.get("total_files") or 0),
        )
    )
    workspaces = inventory.get("job_workspaces") or {}
    stores.append(
        _store(
            "job_workspaces",
            label="Job workspaces",
            locator=str(workspaces.get("path") or data_dir / "job-workspaces"),
            bytes_val=int(workspaces.get("bytes") or 0),
        )
    )
    scratch = inventory.get("migration_scratch") or {}
    stores.append(
        _store(
            "migration_scratch",
            label="Migration scratch",
            locator=str(data_dir / "migration-bundles"),
            bytes_val=int(scratch.get("would_free_bytes") or 0),
            records=int(scratch.get("kept") or 0),
        )
    )

    docker = inventory.get("docker") or {}
    docker_bytes = _docker_bytes(docker)
    stores.append(
        _store(
            "docker",
            label="Docker runtime",
            locator="docker system df",
            bytes_val=docker_bytes,
            byte_confidence="measured" if docker_bytes is not None else "records_only",
        )
    )

    pressure = space.get("pressure") or inventory.get("pressure") or {}
    mounts = list(pressure.get("mounts") or [])
    if mounts and isinstance(mounts[0], dict):
        mount = mounts[0]
        used_gb = mount.get("used_gb")
        used_bytes = int(float(used_gb) * 1024 * 1024 * 1024) if isinstance(used_gb, (int, float)) else None
        stores.append(
            _store(
                "host_root",
                label="Host disk",
                locator=str(mount.get("mount") or "/"),
                bytes_val=used_bytes,
                byte_confidence="estimated" if used_bytes is not None else "unavailable",
            )
        )

    measured = [row for row in stores if isinstance(row.get("bytes"), int) and row["id"] != "host_root"]
    category_bytes = sum(int(row["bytes"]) for row in measured)
    return {
        "ok": True,
        "system_id": "forge-fleet",
        "host": "local",
        "computed_at": _utc_now(),
        "categories": [
            {
                "id": "host_runtime",
                "label": "Host runtime",
                "bytes": category_bytes,
                "records": None,
                "byte_confidence": "measured",
            }
        ],
        "stores": stores,
        "specifics": {
            "under_pressure": bool(pressure.get("under_pressure")),
            "mounts": mounts,
            "guardian_enabled": space.get("guardian_enabled"),
        },
    }


def _docker_bytes(docker: dict[str, Any]) -> int | None:
    lines = docker.get("lines")
    if not isinstance(lines, list) or not lines:
        return None
    # docker system df lines are human-readable; keep records_only unless a size field exists.
    for key in ("total_bytes", "bytes", "size_bytes"):
        raw = docker.get(key)
        if isinstance(raw, int):
            return raw
    return None
