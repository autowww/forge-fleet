"""Schema version binding, two-sample rules and the optional AI opinion."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from fleet_server import store
from fleet_server.db_audit import ai_review
from fleet_server.db_audit.collect_pg16 import CATALOG_SQL, apply_history, collect_catalog, observations_from_catalog
from fleet_server.db_audit.http import dispatch
from fleet_server.db_audit.persist import list_findings
from fleet_server.db_audit.runs import start_run
from fleet_server.db_audit.targets import upsert_target

TARGET = "granite.forge_market"
SECTIONS = {k: "ok" for k in ("parents", "columns", "fks", "keys", "fk_named", "indexes", "unvalidated")}


def _index(name: str, definition: str = "btree (ticker)", **extra: Any) -> dict[str, Any]:
    row = {
        "schema": "public", "table": "secret_orders", "name": name, "valid": True, "unique": False, "replident": False,
        "constraint": False, "attached": False, "bytes": 8192, "scans": 3, "cols": definition, "signature": definition,
    }
    return {**row, **extra}


def _snapshot(**extra: Any) -> dict[str, Any]:
    snap = {
        "fk_export": "oid",
        "sections": dict(SECTIONS),
        "parents": [{"schema": "public", "table": "secret_orders", "kind": "r", "bytes": 100, "live_estimate": 5}],
        "children": [],
        "columns": [{"schema": "public", "table": "secret_orders", "name": "ticker", "type": "text", "not_null": True}],
        "fks": [],
        "keys": [{"schema": "public", "table": "secret_orders", "type": "PK", "name": "pk", "cols": ["ticker"]}],
        "indexes": [_index("ix_a"), _index("ix_b")],
        "unvalidated": [],
        "sample": {"invalid_indexes": [], "index_builds": 0, "deadlocks": 4, "reset": 1, "at": 10_000},
        "observer_excess": 0,
        "ledger": {"state": "denied"},
        **extra,
    }
    snap["observations"] = observations_from_catalog(snap)
    return snap


@pytest.fixture()
def env(tmp_path: Path):
    upsert_target(
        tmp_path,
        {"id": TARGET, "kind": "database", "adapter": "pg16", "profiles": ["core", "pg16"], "owner": "m", "workload_profile": "oltp"},
    )
    db = tmp_path / "fleet.sqlite"
    store.connect(db).close()

    def run(snapshot: dict[str, Any]) -> dict[str, Any]:
        return start_run(tmp_path, db, {"scope": "local"}, collector=lambda _t: copy.deepcopy(snapshot))

    def call(method: str, path: str, body: dict | None = None, query: str = "") -> tuple[int, dict]:
        return dispatch(method, "/v1/admin/db-audits" + path, data_dir=tmp_path, db_path=db, body=body, query=query)

    return tmp_path, db, run, call


def _row(detail: dict[str, Any], rule: str, subject: str = TARGET) -> dict[str, Any]:
    return next(r for r in detail["results"] if r["rule"] == rule and r["subject"] == subject)


def test_growth_keeps_version_and_structure_change_makes_a_new_one(env) -> None:
    _dir, _db, run, call = env
    first = run(_snapshot())
    grown = _snapshot()
    grown["parents"][0].update(bytes=9_000_000, live_estimate=99)
    grown["indexes"][0]["scans"] = 500
    assert _row(run(grown), "CAT-010")["schema_version"] == _row(first, "CAT-010")["schema_version"]
    changed = _snapshot()
    changed["columns"][0]["not_null"] = False
    third = run(changed)
    assert _row(third, "CAT-010")["schema_version"]["seq"] == 2
    assert third["run"]["summary"]["schema_versions"][TARGET]["changed"] is True
    assert "schema_shape" not in json.dumps(third["receipts"])
    code, diff = call("GET", "/schemas/diff", query=f"target={TARGET}&from=1&to=2")
    assert code == 200 and diff["count"] == 1
    assert diff["changes"][0]["detail"] == "ticker: text not null to text"
    # Going back to a known structure returns to its version.
    assert _row(run(_snapshot()), "CAT-010")["schema_version"]["seq"] == 1


def test_missing_section_is_not_bound_to_a_version(env) -> None:
    _dir, _db, run, _call = env
    snap = _snapshot()
    snap["sections"]["indexes"] = "denied"
    snap["observations"] = observations_from_catalog(snap)
    detail = run(snap)
    assert detail["run"]["summary"]["schema_versions"] == {}
    assert _row(detail, "CAT-010")["status"] == "UNKNOWN"


def test_approved_baseline_drives_drift_rule(env) -> None:
    _dir, _db, run, call = env
    assert not [r for r in run(_snapshot())["results"] if r["rule"] == "FLT-006"]
    assert call("POST", "/schemas/approve", {"target": TARGET, "version": 1})[1]["error"] == "reason_required"
    assert call("POST", "/schemas/approve", {"target": "../x", "version": 1, "reason": "r"})[0] == 400
    assert call("POST", "/schemas/approve", {"target": TARGET, "version": 1, "reason": "release"})[0] == 200
    subject = f"baseline.{TARGET}"
    assert _row(run(_snapshot()), "FLT-006", subject)["status"] == "PASS"
    row = _row(run(_snapshot(indexes=[_index("ix_a")])), "FLT-006", subject)
    assert (row["status"], row["value"]) == ("FINDING", 1)


def test_decision_holds_per_version_and_pass_resolves(env) -> None:
    _dir, db, run, call = env
    fid = f"CAT-010:{TARGET}"

    def status() -> str:
        conn = store.connect(db)
        try:
            return next(f["status"] for f in list_findings(conn) if f["id"] == fid)
        finally:
            conn.close()

    run(_snapshot())
    assert call("POST", f"/findings/{fid.replace(':', '%3A')}/disposition", {"decision": "accepted_risk", "reason": "ok"})[0] == 200
    run(_snapshot())
    assert status() == "accepted_risk"
    changed = _snapshot()
    changed["columns"][0]["type"] = "varchar"
    run(changed)
    assert status() == "open"
    run(_snapshot(indexes=[_index("ix_a")]))
    assert status() == "resolved"


def test_two_sample_rules() -> None:
    now = {"invalid_indexes": ["public.x"], "index_builds": 0, "deadlocks": 9, "reset": 1, "at": 10_000}
    obs: dict[str, Any] = {}
    apply_history(obs, now, [])
    assert obs["invalid_indexes"]["reason"] == obs["deadlock_delta"]["reason"] == "needs_second_sample"
    recent = {**now, "at": 9_900}
    older = {**now, "deadlocks": 7, "at": 5_000}
    apply_history(obs, now, [recent, older])
    assert obs["invalid_indexes"]["value"] == 1 and obs["deadlock_delta"]["value"] == 2
    apply_history(obs, now, [{**older, "reset": 2}])
    assert obs["deadlock_delta"]["state"] == "unknown"
    apply_history(obs, {**now, "index_builds": 1}, [older])
    assert obs["invalid_indexes"]["reason"] == "index_build_running"


def test_duplicate_index_exclusions_and_deadline() -> None:
    rows = [_index("a"), _index("b", unique=True), _index("c", constraint=True), _index("d", attached=True), _index("e", valid=False)]
    assert observations_from_catalog(_snapshot(indexes=rows))["equivalent_indexes"]["value"] == 0
    pending = _snapshot(unvalidated=[{"schema": "public", "table": "t", "name": "c", "type": "f"}])
    assert pending["observations"]["stale_unvalidated"]["reason"] == "deadline_not_declared"


def test_nested_partitions_roll_up() -> None:
    def child(parent: str, name: str) -> dict[str, Any]:
        return {"parent_schema": "public", "parent_table": parent, "schema": "public", "table": name, "bytes": 1}

    good = _snapshot(children=[child("secret_orders", "p1"), child("p1", "p1a")])
    assert good["observations"]["rollup_mismatches"]["value"] == 0
    assert _snapshot(children=[child("gone", "p1")])["observations"]["rollup_mismatches"]["value"] == 2


def test_children_query_skips_partition_indexes() -> None:
    # pg_inherits also links partition indexes to their parent index; those are not tables.
    assert "cc.relkind IN ('r', 'p', 'f')" in CATALOG_SQL["children"]


def test_collector_records_denied_sections() -> None:
    names = {sql: name for name, sql in CATALOG_SQL.items()}
    rows = {
        "version": [["160004"]],
        "parents": [["public", "schema_migrations", "r", "1", "10"]],
        "columns": [["public", "schema_migrations", "version", "integer", "1"]],
        "indexes": [["public", "schema_migrations", "ix", "1", "1", "0", "0", "0", "0", "5", "6", "CREATE INDEX ix ON t USING btree (a)"]],
        "index_builds": [["0"]],
        "deadlocks": [["1", "2", "3"]],
        "observer": [["0", "0", "0"]],
    }

    def query(sql: str) -> list[list[str]]:
        name = names[sql]
        if name == "ledger":
            raise RuntimeError("permission denied for table schema_migrations")
        return rows.get(name, [])

    target = upsert_target.__globals__["normalize_target"]({"id": "x"})
    snap = collect_catalog(target, query)
    assert snap["ledger"] == {"state": "denied"}
    assert snap["indexes"][0]["cols"] == "btree (a)"
    assert snap["columns"][0]["not_null"] is True
    assert snap["observer_excess"] == 0


def _answer(messages: list[dict[str, str]], **extra: Any) -> str:
    packet = json.loads(messages[1]["content"])
    doc = {
        "case": packet["case"], "choice": "A", "refs": ["F1"], "alternative": "B",
        "rationale": "Usage is not proven yet.", "uncertainty": "One sample only.", "next_check": "V2", **extra,
    }
    return "```json\n" + json.dumps(doc) + "\n```"


def test_ai_packet_has_no_names_and_falls_back(env) -> None:
    data_dir, _db, run, call = env
    detail = run(_snapshot())
    result = _row(detail, "CAT-010")
    seen: list[str] = []

    def chat(model: str, messages: list[dict[str, str]]) -> str:
        seen.append(model)
        assert "secret_orders" not in json.dumps(messages) and "ix_a" not in json.dumps(messages) and TARGET not in json.dumps(messages)
        if "chatgpt" in model:
            raise ai_review.Limited(900)
        return _answer(messages)

    kw = {"run_id": detail["run"]["id"], "chat": chat, "wait": True}
    review = ai_review.start_review(data_dir, result, preference="gpt", **kw)
    assert review["state"] == "done" and review["provider"] == "gemini" and len(seen) == 2
    assert review["schema_version"]["seq"] == 1
    # Same facts on the same version reuse the answer, and the limited model is now avoided.
    assert ai_review.start_review(data_dir, result, **kw)["id"] == review["id"]
    assert ai_review.public_state(data_dir)["next"] == "gemini"
    with pytest.raises(ValueError, match="not_reviewable"):
        ai_review.start_review(data_dir, {**result, "ai_route": "never"}, **kw)
    body = {"run_id": detail["run"]["id"], "rule": "CAT-010", "subject": TARGET, "force": True}
    assert call("POST", "/ai/reviews", body)[1]["error"] == "ai_not_configured"


def test_ai_rejects_invented_evidence(env) -> None:
    data_dir, _db, run, _call = env
    detail = run(_snapshot())
    review = ai_review.start_review(
        data_dir, _row(detail, "CAT-010"), run_id="r", wait=True, chat=lambda _m, msg: _answer(msg, refs=["F99"])
    )
    assert review["state"] == "failed" and "advice" not in review
    assert [a["outcome"] for a in review["attempts"]] == ["invalid"] * 4


def test_balancing_and_settings_keep_the_key_private(env) -> None:
    data_dir, _db, _run, call = env
    idle = {"used_24h": 0, "failed_1h": 0, "running": 0, "cooldown_until": 0.0, "last_used": 0.0}
    assert ai_review.provider_order("auto", {"gpt": {**idle, "used_24h": 3}, "gemini": idle})[0] == "gemini"
    assert ai_review.provider_order("gpt", {"gpt": {**idle, "used_24h": 3}, "gemini": idle})[0] == "gpt"
    assert call("POST", "/ai/settings", {"preference": "other"})[0] == 400
    code, state = call("POST", "/ai/settings", {"preference": "gemini", "api_key": "sk-test-value"})
    assert code == 200 and state["configured"] and state["preference"] == "gemini"
    assert "sk-test-value" not in json.dumps(state)
    assert (data_dir / "etc" / "db-audit-ai.json").stat().st_mode & 0o077 == 0
