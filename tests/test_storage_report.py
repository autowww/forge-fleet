"""Fleet storage-report maps cleanup inventory into host_runtime."""

from __future__ import annotations

from pathlib import Path

from fleet_server.storage_report import storage_report


def test_storage_report_shape(tmp_path: Path) -> None:
    data_dir = tmp_path / "fleet"
    data_dir.mkdir()
    db_path = tmp_path / "fleet.db"
    db_path.write_bytes(b"")
    report = storage_report(data_dir, db_path)
    assert report["ok"] is True
    assert report["system_id"] == "forge-fleet"
    assert report["categories"][0]["id"] == "host_runtime"
    store_ids = {row["id"] for row in report["stores"]}
    assert "rollout_backups" in store_ids
    assert "job_workspaces" in store_ids
