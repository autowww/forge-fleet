"""Deterministic evaluator for normalized, prequalified observations."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

from fleet_server.db_audit.catalog import CATALOG_SHA256, OPS, TAGS, _require, _token, load_registry

NA_REASONS = frozenset(
    {
        "disabled_by_policy",
        "outside_role",
        "not_configured_by_design",
        "outside_supported_population",
        "maintenance",
    }
)


def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for key, value in pairs:
        _require(key not in obj, "duplicate JSON key")
        obj[key] = value
    return obj


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_object)


def evaluate_snapshot(doc: dict[str, Any], *, catalog_path: Path | None = None) -> dict[str, Any]:
    rules = load_registry(catalog_path)
    _require(isinstance(doc, dict) and set(doc) == {"run", "policy", "subjects"}, "invalid run or unsupported policy")
    _require(doc["policy"] == "v1-default" and _token(doc["run"]), "invalid run or unsupported policy")
    _require(isinstance(doc["subjects"], list) and doc["subjects"], "no subjects")
    seen: set[str] = set()
    rows: list[dict[str, Any]] = []
    for subject in doc["subjects"]:
        _require(
            isinstance(subject, dict) and set(subject) == {"key", "kind", "profiles", "observations"},
            "subject fields",
        )
        key = subject["key"]
        kind = subject["kind"]
        tags = subject["profiles"]
        observations = subject["observations"]
        _require(_token(key) and key not in seen and _token(kind), "invalid or duplicate subject")
        seen.add(key)
        _require(isinstance(tags, list) and set(tags) <= TAGS and "core" in tags and isinstance(observations, dict), "profiles or observations")
        applicable = [rule for rule in rules.values() if rule["subject"] == kind and rule["profile"] in tags]
        _require(applicable and set(observations) <= {rule["metric"] for rule in applicable}, "unknown subject or metric")
        for rule in applicable:
            row: dict[str, Any] = {
                "subject": key,
                "rule": rule["id"],
                "level": rule["level"],
                "metric": rule["metric"],
                "predicate": rule["predicate"],
                "source": rule["source"],
            }
            obs = observations.get(rule["metric"])
            if obs is None:
                row.update(status="UNKNOWN", reason="not_collected")
            else:
                _require(isinstance(obs, dict) and obs.get("state") in {"ok", "na", "unknown"}, "state")
                if obs["state"] == "ok":
                    value = obs.get("value")
                    refs = obs.get("refs")
                    _require(set(obs) == {"state", "value", "refs"} and type(value) is int and 0 <= value < 2**63, "observation integer")
                    _require(isinstance(refs, list) and refs and all(_token(item) for item in refs), "evidence references")
                    flag = OPS[rule["op"]](value, rule["threshold"])
                    row.update(status="FINDING" if flag else "PASS", value=value, refs=sorted(set(refs)))
                    if flag:
                        row.update(proposal=rule["proposal"], verify=rule["verify"], ai_route=rule["ai"])
                else:
                    _require(set(obs) == {"state", "reason"} and _token(obs["reason"]), "missing reason")
                    if obs["state"] == "na":
                        _require(obs["reason"] in NA_REASONS, "N/A requires positive justification")
                    row.update(
                        status="NOT_APPLICABLE" if obs["state"] == "na" else "UNKNOWN",
                        reason=obs["reason"],
                    )
            rows.append(row)
    rows.sort(key=lambda item: (item["level"], item["rule"], item["subject"]))
    counts = Counter(item["status"] for item in rows)
    numerator = counts["PASS"] + counts["FINDING"]
    denominator = numerator + counts["UNKNOWN"]
    return {
        "run": doc["run"],
        "policy": doc["policy"],
        "catalog_sha256": CATALOG_SHA256,
        "coverage_scope": "supplied subjects only",
        "coverage_bp": (10000 * numerator // denominator) if denominator else None,
        "counts": {status: counts[status] for status in ("FINDING", "PASS", "UNKNOWN", "NOT_APPLICABLE")},
        "results": rows,
    }
