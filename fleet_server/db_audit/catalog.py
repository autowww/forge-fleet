"""Compile the pinned Markdown rule catalog into a typed registry."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any

CATALOG_SHA256 = "44036d8a6c9f2e58a5a2d1394fba615bbe91044fe11eb57afa824f0861bcd7bb"
TAGS = frozenset({"core", "pg16", "forge", "stream", "ml", "rag"})
SOURCES = frozenset({"INV", "CAT", "STAT", "HIST", "HA", "PLAN", "TEST", "REG", "LAB"})
FIELDS = (
    "id",
    "level",
    "subject",
    "source",
    "metric",
    "predicate",
    "measure",
    "proposal",
    "verify",
    "ai",
)
OPS = {
    ">": lambda value, threshold: value > threshold,
    ">=": lambda value, threshold: value >= threshold,
    "<": lambda value, threshold: value < threshold,
}


def catalog_path() -> Path:
    return Path(__file__).resolve().parent / "catalog.md"


def catalog_digest(path: Path | None = None) -> str:
    target = path or catalog_path()
    return hashlib.sha256(target.read_bytes()).hexdigest()


def _require(test: bool, message: str) -> None:
    if not test:
        raise ValueError(message)


def _token(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,96}", value) is not None


def load_registry(path: Path | None = None) -> dict[str, dict[str, Any]]:
    target = path or catalog_path()
    digest = catalog_digest(target)
    _require(digest == CATALOG_SHA256, "catalog_digest_mismatch")
    rules: dict[str, dict[str, Any]] = {}
    metrics: set[str] = set()
    tag: str | None = None
    for line in target.read_text(encoding="utf-8").splitlines():
        if line.startswith("## "):
            tag = line.split()[1]
        if not line.startswith("|") or tag not in TAGS:
            continue
        if line.startswith(("| ID |", "|---")):
            continue
        parts = [item.strip() for item in line.strip("|").split("|")]
        _require(len(parts) == len(FIELDS) and all(parts), "incomplete catalog row")
        row = dict(zip(FIELDS, parts, strict=True))
        row["profile"] = tag
        rule_id = row["id"]
        _require(re.fullmatch(r"[A-Z]+-[0-9]{3}", rule_id) is not None and rule_id not in rules, "invalid/duplicate rule")
        _require(row["metric"] not in metrics and _token(row["metric"]) and _token(row["subject"]), "bad metric/subject")
        _require(row["source"] in SOURCES and row["level"] in {"P0", "P1", "P2", "P3"}, "bad source/level")
        _require(
            row["ai"] in {"never", "decision", "conflict"} and (row["level"] != "P0" or row["ai"] == "never"),
            "bad routing",
        )
        match = re.fullmatch(r"(>=|>|<) ([0-9]+)", row["predicate"])
        _require(match is not None and int(match.group(2)) >= (0 if match.group(1) == ">" else 1), "invalid predicate")
        row["op"] = match.group(1)
        row["threshold"] = int(match.group(2))
        metrics.add(row["metric"])
        rules[rule_id] = row
    _require(len(rules) == 69 and {row["profile"] for row in rules.values()} == TAGS, "catalog v1.0.0 count or profile drift")
    return rules


def public_catalog() -> dict[str, Any]:
    rules = load_registry()
    rows = []
    for rule_id in sorted(rules):
        row = rules[rule_id]
        rows.append(
            {
                "id": row["id"],
                "profile": row["profile"],
                "level": row["level"],
                "subject": row["subject"],
                "source": row["source"],
                "metric": row["metric"],
                "predicate": row["predicate"],
                "measure": row["measure"],
                "proposal": row["proposal"],
                "verify": row["verify"],
                "ai": row["ai"],
            }
        )
    return {
        "ok": True,
        "version": "1.0.0",
        "catalog_sha256": CATALOG_SHA256,
        "rule_count": len(rows),
        "rules": rows,
    }
