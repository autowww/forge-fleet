"""Versioned schema identity for audited databases.

A version is the SHA-256 of the normalized structure: tables, columns, nullability, keys,
foreign keys and indexes. Sizes, row counts, OIDs and partition children are left out, so
routine growth never creates a new version. Files live under ``<data_dir>/db-audit/``.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from pathlib import Path
from typing import Any

from fleet_server.db_audit.targets import _ID_RE

_LOCK = threading.Lock()
STRUCTURAL = ("parents", "columns", "fks", "keys", "fk_named", "indexes")


def write_json(path: Path, doc: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(doc, sort_keys=True), encoding="utf-8")
    tmp.chmod(0o600)
    tmp.replace(path)


def build_shape(snapshot: dict[str, Any]) -> dict[str, Any] | None:
    """Normalized structure, or None when a structural section was not collected."""
    sections = snapshot.get("sections") or {}
    if any(sections.get(name) != "ok" for name in STRUCTURAL):
        return None
    tables: dict[str, dict[str, Any]] = {}
    for row in snapshot["parents"]:
        tables[f"{row['schema']}.{row['table']}"] = {
            "kind": row.get("kind") or "r", "cols": {}, "pk": [], "uks": [], "fks": [], "idx": [],
        }
    for col in snapshot["columns"]:
        table = tables.get(f"{col['schema']}.{col['table']}")
        if table is not None:
            table["cols"][col["name"]] = str(col["type"]) + (" not null" if col.get("not_null") else "")
    for key in snapshot["keys"]:
        table = tables.get(f"{key['schema']}.{key['table']}")
        if table is None:
            continue
        if key["type"] == "PK":
            table["pk"] = list(key["cols"])
        else:
            table["uks"].append(",".join(key["cols"]))
    for fk in snapshot["fks"]:
        table = tables.get(f"{fk['schema']}.{fk['table']}")
        if table is not None:
            table["fks"].append(
                f"{','.join(fk.get('cols') or [])} -> {fk['foreign_schema']}.{fk['foreign_table']}"
                f"({','.join(fk.get('foreign_cols') or [])})"
            )
    for index in snapshot["indexes"]:
        table = tables.get(f"{index['schema']}.{index['table']}")
        if table is not None and not index["constraint"]:
            table["idx"].append(("unique " if index["unique"] else "") + index["cols"] + " #" + index["signature"][:12])
    for table in tables.values():
        for part in ("uks", "fks", "idx"):
            table[part].sort()
    return {"format": 1, "tables": tables}


def fingerprint(shape: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(shape, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def diff_shapes(old: dict[str, Any], new: dict[str, Any]) -> list[dict[str, str]]:
    """Object differences. A whole added or removed table counts once."""
    out: list[dict[str, str]] = []
    a, b = old["tables"], new["tables"]

    def add(op: str, kind: str, table: str, detail: str = "") -> None:
        out.append({"op": op, "kind": kind, "table": table, "detail": detail})

    for name in sorted(set(a) | set(b)):
        if name not in a:
            add("added", "table", name)
            continue
        if name not in b:
            add("removed", "table", name)
            continue
        left, right = a[name], b[name]
        if left["kind"] != right["kind"]:
            add("changed", "table", name, f"kind {left['kind']} to {right['kind']}")
        for col in sorted(set(left["cols"]) | set(right["cols"])):
            was, now = left["cols"].get(col), right["cols"].get(col)
            if was == now:
                continue
            if was is None:
                add("added", "column", name, f"{col} {now}")
            elif now is None:
                add("removed", "column", name, f"{col} {was}")
            else:
                add("changed", "column", name, f"{col}: {was} to {now}")
        if left["pk"] != right["pk"]:
            add("changed", "primary key", name, f"{', '.join(left['pk']) or 'none'} to {', '.join(right['pk']) or 'none'}")
        for part, label in (("uks", "unique key"), ("fks", "foreign key"), ("idx", "index")):
            for op, rows in (("removed", _minus(left[part], right[part])), ("added", _minus(right[part], left[part]))):
                for row in rows:
                    add(op, label, name, row.split(" #")[0])
    return out


def _minus(a: list[str], b: list[str]) -> list[str]:
    """Multiset difference, so a second identical index still shows up."""
    rest = list(b)
    out = []
    for item in a:
        if item in rest:
            rest.remove(item)
        else:
            out.append(item)
    return out


def _dir(data_dir: Path, target_id: str) -> Path:
    if not _ID_RE.match(target_id):
        raise ValueError("invalid_target_id")
    return data_dir / "db-audit" / "schemas" / target_id


def load_registry(data_dir: Path, target_id: str) -> dict[str, Any]:
    path = _dir(data_dir, target_id) / "versions.json"
    if not path.is_file():
        return {"target": target_id, "current": None, "approved": None, "versions": []}
    return json.loads(path.read_text(encoding="utf-8"))


def list_registries(data_dir: Path) -> list[dict[str, Any]]:
    root = data_dir / "db-audit" / "schemas"
    if not root.is_dir():
        return []
    return [load_registry(data_dir, item.name) for item in sorted(root.iterdir()) if (item / "versions.json").is_file()]


def load_shape(data_dir: Path, target_id: str, seq: int) -> dict[str, Any]:
    row = next((item for item in load_registry(data_dir, target_id)["versions"] if item["seq"] == seq), None)
    if row is None:
        raise ValueError("not_found")
    return json.loads((_dir(data_dir, target_id) / f"{row['fingerprint']}.json").read_text(encoding="utf-8"))


def diff_versions(data_dir: Path, target_id: str, old: int, new: int) -> list[dict[str, str]]:
    return diff_shapes(load_shape(data_dir, target_id, old), load_shape(data_dir, target_id, new))


def record(
    data_dir: Path, target_id: str, shape: dict[str, Any], *, run_id: str, ledger: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Register the observed structure and return the binding stored with results."""
    digest = fingerprint(shape)
    now = time.time()
    with _LOCK:
        doc = load_registry(data_dir, target_id)
        previous = doc["current"]
        row = next((item for item in doc["versions"] if item["fingerprint"] == digest), None)
        if row is None:
            row = {
                "seq": 1 + max((item["seq"] for item in doc["versions"]), default=0),
                "fingerprint": digest,
                "first_seen": now,
                "first_run": run_id,
                "tables": len(shape["tables"]),
                "previous": previous,
            }
            write_json(_dir(data_dir, target_id) / f"{digest}.json", shape)
            doc["versions"].append(row)
            row["changes"] = len(diff_versions_in(data_dir, target_id, doc, previous, shape)) if previous else 0
        row["last_seen"] = now
        row["last_run"] = run_id
        if ledger:
            row["ledger"] = ledger
        doc["current"] = row["seq"]
        write_json(_dir(data_dir, target_id) / "versions.json", doc)
    binding = {
        "seq": row["seq"],
        "fingerprint": digest,
        "changed": previous is not None and previous != row["seq"],
        "previous": previous if previous != row["seq"] else row.get("previous"),
        "ledger": ledger or {},
    }
    approved = doc.get("approved")
    if approved:
        binding["approved"] = approved["seq"]
        binding["drift"] = len(diff_versions_in(data_dir, target_id, doc, approved["seq"], shape))
    return binding


def diff_versions_in(
    data_dir: Path, target_id: str, doc: dict[str, Any], seq: int, shape: dict[str, Any]
) -> list[dict[str, str]]:
    row = next(item for item in doc["versions"] if item["seq"] == seq)
    old = json.loads((_dir(data_dir, target_id) / f"{row['fingerprint']}.json").read_text(encoding="utf-8"))
    return diff_shapes(old, shape)


def approve(data_dir: Path, target_id: str, seq: int, *, actor: str, reason: str) -> dict[str, Any]:
    with _LOCK:
        doc = load_registry(data_dir, target_id)
        if not any(item["seq"] == seq for item in doc["versions"]):
            raise ValueError("not_found")
        doc["approved"] = {"seq": seq, "actor": actor, "reason": reason, "at": time.time()}
        write_json(_dir(data_dir, target_id) / "versions.json", doc)
    return doc
