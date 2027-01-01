"""Inventory, collector mapping, run lifecycle, and HTTP dispatch."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from fleet_server import store
from fleet_server.db_audit.collect_pg16 import observations_from_catalog
from fleet_server.db_audit.http import dispatch
from fleet_server.db_audit.inventory import freeze_expected_set, inventory_observations
from fleet_server.db_audit.runs import start_run
from fleet_server.db_audit.targets import upsert_target


def _enroll(data_dir: Path, target_id: str, **extra: object) -> None:
    row = {
        "id": target_id,
        "kind": "database",
        "adapter": "pg16",
        "profiles": ["core", "pg16"],
        "owner": "market",
        "workload_profile": "oltp",
        "container": "forge-market-postgres",
        "database": "forge_market",
        "observer_user": "fleet_auditor",
        "observer_secret_env": "FORGE_DB_AUDIT_PG_PASSWORD",
    }
    row.update(extra)
    upsert_target(data_dir, row)


def test_enroll_rejects_dsn(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="forbidden_field"):
        upsert_target(tmp_path, {"id": "granite.forge_market", "dsn": "postgres://x"})


def test_inventory_keeps_unreachable_peers(tmp_path: Path) -> None:
    peers = {
        "peers": [
            {"id": "mercury", "label": "Mercury", "base_url": "https://mercury.example", "bearer_token": "x"},
            {"id": "venus", "label": "Venus", "base_url": "https://venus.example", "bearer_token": "x"},
            {"id": "atlas", "label": "Atlas", "base_url": "https://atlas.example", "bearer_token": "x"},
        ]
    }
    (tmp_path / "etc").mkdir()
    (tmp_path / "etc" / "remote-peers.json").write_text(json.dumps(peers), encoding="utf-8")
    expected = freeze_expected_set(tmp_path)
    assert len(expected["expected_instance_ids"]) == 4
    receipts = [
        {"target_id": expected["expected_instance_ids"][0], "collector": "inventory", "status": "ok"},
        {"target_id": "peer:mercury", "collector": "inventory", "status": "ok"},
    ]
    obs = inventory_observations(expected, receipts, [])
    assert obs["missing_receipts"]["value"] == 2
    assert "peer:venus" in obs["missing_ids"]
    assert obs["missing_receipts"]["value"] != 0


def test_catalog_observations_from_fixture() -> None:
    snapshot = {
        "fk_export": "oid",
        "parents": [
            {"schema": "public", "table": f"t{i}", "bytes": 1000, "live_estimate": 10} for i in range(20)
        ],
        "children": [],
        "columns": [
            {"schema": "public", "table": f"t{i}", "name": "id", "type": "bigint"} for i in range(19)
        ]
        + [{"schema": "public", "table": "t19", "name": "updated_at", "type": "text"}],
        "fks": [{"oid": 11, "schema": "public", "table": "t1"}],
    }
    snapshot["parents"][0]["bytes"] = 20_000_000
    snapshot["parents"][0]["live_estimate"] = 0
    obs = observations_from_catalog(snapshot)
    assert obs["missing_shapes"]["value"] == 0
    assert obs["fk_tuple_excess"]["state"] == "na"
    assert obs["text_clock_candidates"]["value"] == 1
    assert obs["zero_estimate_large"]["value"] == 1
    assert obs["top10_share_bp"]["state"] == "ok"


def test_denied_collector_is_unknown_not_pass(tmp_path: Path) -> None:
    _enroll(tmp_path, "granite.forge_market")
    db = tmp_path / "fleet.sqlite"
    store.connect(db).close()

    def denied(_target: dict) -> dict:
        raise RuntimeError("denied")

    detail = start_run(tmp_path, db, {"scope": "local"}, collector=denied)
    cat = [row for row in detail["results"] if row["rule"] == "CAT-001"]
    assert cat and cat[0]["status"] == "UNKNOWN"
    assert cat[0]["reason"] == "not_collected"
    inst = [row for row in detail["results"] if row["rule"] == "FLT-007"]
    assert inst and inst[0]["status"] == "FINDING"


def test_run_rejects_dsn_body(tmp_path: Path) -> None:
    db = tmp_path / "fleet.sqlite"
    store.connect(db).close()
    with pytest.raises(ValueError, match="forbidden_field"):
        start_run(tmp_path, db, {"scope": "local", "dsn": "postgres://x"})


def test_peer_timeout_marks_partial(tmp_path: Path) -> None:
    (tmp_path / "etc").mkdir()
    (tmp_path / "etc" / "remote-peers.json").write_text(
        json.dumps({"peers": [{"id": "mercury", "base_url": "https://mercury.example", "bearer_token": "x"}]}),
        encoding="utf-8",
    )
    db = tmp_path / "fleet.sqlite"
    store.connect(db).close()

    def timeout(_peer_id: str) -> dict:
        raise TimeoutError("timeout")

    detail = start_run(tmp_path, db, {"scope": "cluster"}, peer_collect=timeout)
    assert detail["run"]["state"] == "partial"
    missing = detail["run"]["summary"]["missing_ids"]
    assert "peer:mercury" in missing
    flt = [row for row in detail["results"] if row["rule"] == "FLT-001"]
    assert flt and flt[0]["status"] == "FINDING"
    assert flt[0]["value"] >= 1


def test_http_overview_and_catalog(tmp_path: Path) -> None:
    db = tmp_path / "fleet.sqlite"
    store.connect(db).close()
    code, payload = dispatch("GET", "/v1/admin/db-audits/catalog", data_dir=tmp_path, db_path=db)
    assert code == 200
    assert payload["rule_count"] == 69
    code, payload = dispatch("GET", "/v1/admin/db-audits", data_dir=tmp_path, db_path=db)
    assert code == 200
    assert payload["ok"] is True
