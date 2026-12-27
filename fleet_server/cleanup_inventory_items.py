"""Assemble item-level cleanup inventory rows for Storage review dialogs."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fleet_server import docker_inventory, migrations as fleet_migrations, workspace_bundle


def job_workspace_inventory(data_dir: Path, db_path: Path, *, max_age_days: float = 7.0) -> dict[str, Any]:
    listed = workspace_bundle.list_stale_workspaces(
        data_dir, db_path, max_age_seconds=max_age_days * 86400.0
    )
    items = listed.get("items") or []
    stale = [row for row in items if row.get("stale")]
    return {
        "path": str(data_dir / "job-workspaces"),
        "bytes": int(listed.get("bytes") or 0),
        "max_age_days": max_age_days,
        "items": items,
        "candidates": stale,
        "candidate_count": len(stale),
        "candidate_bytes": sum(int(r.get("bytes") or 0) for r in stale),
    }


def attach_item_lists(data_dir: Path, db_path: Path, inventory: dict[str, Any]) -> dict[str, Any]:
    scratch = fleet_migrations.gc_stale_migration_scratch(data_dir, db_path, dry_run=True)
    inventory["migration_scratch"] = {
        "would_purge": len(scratch.get("purged") or []),
        "would_free_bytes": scratch.get("bytes_freed", 0),
        "kept": len(scratch.get("kept") or []),
        "purged": scratch.get("purged") or [],
        "kept_items": scratch.get("kept") or [],
    }
    inventory["job_workspaces"] = job_workspace_inventory(data_dir, db_path)
    docker_items = docker_inventory.cached_inventory(until_hours=168.0, unused_all=True)
    inventory["docker_images"] = docker_items.get("images") or {"ok": False, "candidates": []}
    inventory["docker_builder_cache"] = docker_items.get("builder") or {"ok": False, "candidates": []}
    return inventory
