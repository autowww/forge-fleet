"""Freeze the expected audit set from enrollment and Fleet peers."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fleet_server import remote_peers
from fleet_server.db_audit.targets import load_targets, public_target


def local_node_name() -> str:
    from fleet_server.presence import local_node_id

    return local_node_id()


def freeze_expected_set(data_dir: Path) -> dict[str, Any]:
    targets = [row for row in load_targets(data_dir) if row.get("enabled", True)]
    peers = remote_peers.list_peers(data_dir).get("peers") or []
    expected_instances: list[dict[str, Any]] = []
    seen: set[str] = set()

    local_id = local_node_name()
    expected_instances.append(
        {
            "id": f"node:{local_id}",
            "kind": "instance",
            "node": local_id,
            "peer_id": "",
            "role": "local",
        }
    )
    seen.add(f"node:{local_id}")

    for peer in peers:
        peer_id = str(peer.get("id") or "").strip()
        if not peer_id:
            continue
        key = f"peer:{peer_id}"
        if key in seen:
            continue
        seen.add(key)
        expected_instances.append(
            {
                "id": key,
                "kind": "instance",
                "node": peer_id,
                "peer_id": peer_id,
                "role": "peer",
                "label": peer.get("label") or peer_id,
            }
        )

    expected_targets = []
    for row in targets:
        expected_targets.append(public_target(row))

    return {
        "cluster": "forge",
        "local_node": local_id,
        "instances": expected_instances,
        "targets": expected_targets,
        "expected_instance_ids": [item["id"] for item in expected_instances],
        "expected_target_ids": [item["id"] for item in expected_targets],
    }


def inventory_observations(
    expected: dict[str, Any],
    receipts: list[dict[str, Any]],
    targets: list[dict[str, Any]],
) -> dict[str, Any]:
    answered = {
        str(item.get("target_id") or "")
        for item in receipts
        if str(item.get("status") or "") == "ok" and str(item.get("collector") or "") == "inventory"
    }
    expected_ids = [str(item) for item in expected.get("expected_instance_ids") or []]
    missing = [item for item in expected_ids if item not in answered]
    duplicate = max(0, len(receipts) - len({(r.get("target_id"), r.get("collector")) for r in receipts}))
    uncovered = 0
    for row in targets:
        if not row.get("enabled", True):
            continue
        if row.get("adapter") not in {"pg16"} or not row.get("owner") or not row.get("workload_profile"):
            uncovered += 1
    return {
        "missing_receipts": {"state": "ok", "value": len(missing), "refs": ["inventory.expected"]},
        "duplicate_targets": {"state": "ok", "value": duplicate, "refs": ["inventory.receipts"]},
        "uncovered_targets": {"state": "ok", "value": uncovered, "refs": ["inventory.targets"]},
        "missing_ids": missing,
    }
