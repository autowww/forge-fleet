"""Unit tests for Docker cleanup inventory and reviewed image deletes."""

from __future__ import annotations

import json

from fleet_server import cleanup, docker_inventory


def _runner(mapping: dict[str, tuple[bool, str]]):
    def run(args: list[str], timeout: float = 120.0) -> tuple[bool, str]:
        key = " ".join(args)
        for prefix, result in mapping.items():
            if key.startswith(prefix) or prefix in key:
                return result
        return False, f"unexpected:{key}"

    return run


def test_list_docker_images_marks_running_and_dangling() -> None:
    images = "\n".join(
        [
            json.dumps(
                {
                    "ID": "sha256:aaaaaaaaaaaa1111",
                    "Repository": "<none>",
                    "Tag": "<none>",
                    "CreatedAt": "2020-01-01 00:00:00 +0000 UTC",
                    "Size": "10MB",
                }
            ),
            json.dumps(
                {
                    "ID": "sha256:bbbbbbbbbbbb2222",
                    "Repository": "forge-market-app",
                    "Tag": "prod",
                    "CreatedAt": "2020-01-01 00:00:00 +0000 UTC",
                    "Size": "20MB",
                }
            ),
        ]
    )
    containers = json.dumps(
        {
            "ImageID": "sha256:bbbbbbbbbbbb2222",
            "Image": "forge-market-app:prod",
            "CreatedAt": "2026-01-02 00:00:00 +0000 UTC",
            "Names": "forge-market-app",
            "State": "running",
        }
    )
    run = _runner(
        {
            "image ls": (True, images),
            "ps -a": (True, containers),
        }
    )
    out = docker_inventory.list_docker_images(until_hours=168, unused_all=True, run=run)
    assert out["ok"] is True
    by_id = {row["short_id"]: row for row in out["images"]}
    dangling = by_id["aaaaaaaaaaaa"]
    running = by_id["bbbbbbbbbbbb"]
    assert dangling["purge_candidate"] is True
    assert dangling["last_container_used_unknown"] is True
    assert running["purge_candidate"] is False
    assert running["keep_reason"] == "used_by_running_container"
    assert running["last_container_used_at"] is not None
    assert [c["id"] for c in out["candidates"]] == [dangling["id"]]


def test_remove_images_requires_ids() -> None:
    out = docker_inventory.remove_images_by_ids([])
    assert out["ok"] is False
    assert out["error"] == "reviewed_image_ids_required"


def test_remove_images_skips_running() -> None:
    containers = json.dumps(
        {
            "ImageID": "sha256:bbbbbbbbbbbb2222",
            "CreatedAt": "2026-01-02 00:00:00 +0000 UTC",
            "Names": "forge-market-app",
            "State": "running",
        }
    )
    calls: list[list[str]] = []

    def run(args: list[str], timeout: float = 120.0) -> tuple[bool, str]:
        calls.append(args)
        if args[:2] == ["ps", "-a"]:
            return True, containers
        if args[:2] == ["image", "rm"]:
            return True, "deleted"
        return False, "unexpected"

    out = docker_inventory.remove_images_by_ids(["sha256:bbbbbbbbbbbb2222"], run=run)
    assert out["skipped"]
    assert not any(c[:2] == ["image", "rm"] for c in calls)


def test_unused_apply_requires_reviewed_ids(tmp_path) -> None:
    out = cleanup.run_cleanup(
        tmp_path,
        tmp_path / "fleet.sqlite",
        {"dry_run": False, "targets": {"docker_images_unused": {"until_hours": 72}}},
    )
    assert out["ok"] is False
    assert out["error"] == "reviewed_image_ids_required"


def test_tier1_no_longer_auto_prunes_unused_images() -> None:
    from fleet_server import space_policy

    assert "docker_images_unused" not in space_policy.tier1_cleanup_targets()
