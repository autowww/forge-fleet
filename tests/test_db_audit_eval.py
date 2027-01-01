"""Catalog compile and golden evaluation for the Fleet DB auditor."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from fleet_server.db_audit.advice import validate_advice
from fleet_server.db_audit.catalog import CATALOG_SHA256, catalog_digest, load_registry
from fleet_server.db_audit.evaluate import evaluate_snapshot, load_json

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "db_audit"


def _ok(value: int) -> dict:
    return {"state": "ok", "value": value, "refs": ["E1"]}


def _run_rule(rule: dict, obs: dict | None) -> dict:
    subject = {
        "key": "test",
        "kind": rule["subject"],
        "profiles": sorted({"core", rule["profile"]}),
        "observations": {} if obs is None else {rule["metric"]: obs},
    }
    out = evaluate_snapshot({"run": "case", "policy": "v1-default", "subjects": [subject]})
    return next(item for item in out["results"] if item["rule"] == rule["id"])


def test_catalog_pin_and_count() -> None:
    assert catalog_digest() == CATALOG_SHA256
    rules = load_registry()
    assert len(rules) == 69
    assert sum(1 for rule in rules.values() if rule["level"] == "P0" and rule["ai"] != "never") == 0


def test_golden_archive() -> None:
    got = evaluate_snapshot(load_json(FIXTURES / "138-input.json"))
    assert got == load_json(FIXTURES / "138-result.json")


def test_golden_cluster_order_independent() -> None:
    sample = load_json(FIXTURES / "cluster-input.json")
    expected = load_json(FIXTURES / "cluster-result.json")
    assert evaluate_snapshot(sample) == expected
    sample["subjects"].reverse()
    assert evaluate_snapshot(sample) == expected


def test_invalid_observations_raise() -> None:
    rule = load_registry()["ML-001"]
    bad = [
        _ok(True),  # type: ignore[arg-type]
        {"state": "ok", "value": -1, "refs": ["E1"]},
        {"state": "ok", "value": "0", "refs": ["E1"]},
        {"state": "ok", "value": 3.14, "refs": ["E1"]},
        {"state": "na", "reason": "timeout"},
        {"state": "ok", "value": 1, "refs": []},
    ]
    for obs in bad:
        with pytest.raises(ValueError):
            _run_rule(rule, obs)  # type: ignore[arg-type]


def test_unknown_metric_and_duplicate_subject_raise() -> None:
    sample = load_json(FIXTURES / "138-input.json")
    sample["subjects"][0]["observations"]["unknown_field"] = _ok(7)
    with pytest.raises(ValueError):
        evaluate_snapshot(sample)
    dup = load_json(FIXTURES / "138-input.json")
    dup["subjects"] *= 2
    with pytest.raises(ValueError):
        evaluate_snapshot(dup)


@pytest.mark.parametrize("rule_id", sorted(load_registry()))
def test_rule_boundaries(rule_id: str) -> None:
    rule = load_registry()[rule_id]
    threshold = rule["threshold"]
    for value in sorted({max(0, threshold - 1), threshold, threshold + 1}):
        expected = {">": value > threshold, ">=": value >= threshold, "<": value < threshold}[rule["op"]]
        assert _run_rule(rule, _ok(value))["status"] == ("FINDING" if expected else "PASS")
    assert _run_rule(rule, None)["status"] == "UNKNOWN"
    assert _run_rule(rule, {"state": "unknown", "reason": "timeout"})["status"] == "UNKNOWN"
    assert _run_rule(rule, {"state": "na", "reason": "outside_role"})["status"] == "NOT_APPLICABLE"


def test_routing_only_on_findings() -> None:
    rule = load_registry()["PG-004"]
    flagged = _run_rule(rule, _ok(1073741824))
    assert flagged["ai_route"] == "conflict"
    assert "ai_route" not in _run_rule(rule, _ok(1))


def test_advice_validator_rejects_unsafe_payloads() -> None:
    packet = load_json(FIXTURES / "ai-case.json")
    reply = load_json(FIXTURES / "ai-reply.json")
    assert validate_advice(json.dumps(reply), packet) == reply
    for delta in (
        {"refs": ["BAD"]},
        {"choice": "X"},
        {"case": "C7"},
        {"next_check": "free_sql"},
        {"sql": "X"},
        {"rationale": "DROP TABLE x"},
        {"uncertainty": "https://invalid"},
    ):
        with pytest.raises(ValueError):
            validate_advice(json.dumps({**reply, **delta}), packet)
    with pytest.raises(ValueError):
        validate_advice('{"case":1,"case":2}', packet)
