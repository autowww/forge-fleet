"""Audit run lifecycle: freeze inventory, collect, evaluate, persist."""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from fleet_server import remote_peers, store
from fleet_server.db_audit.catalog import CATALOG_SHA256
from fleet_server.db_audit import schema_version
from fleet_server.db_audit.collect_pg16 import apply_history, collect_catalog, duplicate_indexes, partition_roots
from fleet_server.db_audit.evaluate import evaluate_snapshot
from fleet_server.db_audit.inventory import freeze_expected_set, inventory_observations
from fleet_server.db_audit.persist import (
    previous_samples,
    resolve_finding,
    ensure_tables,
    get_run,
    insert_receipt,
    insert_run,
    list_receipts,
    list_results,
    replace_results,
    update_run,
    upsert_finding,
)
from fleet_server.db_audit.schema_version import build_shape
from fleet_server.db_audit.targets import load_targets, public_target, reject_forbidden_fields

CollectFn = Callable[[dict[str, Any]], dict[str, Any]]
PeerCollectFn = Callable[[str], dict[str, Any]]


def _subject_token(raw: str) -> str:
    cleaned = "".join(ch if ch.isalnum() or ch in "_.-" else "." for ch in str(raw))
    return (cleaned or "node.local")[:96]


def _digest(payload: Any) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _build_schema_summary(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Build compact table/column/FK schema summary for the UI flowchart & explorer."""
    parents = snapshot.get("parents") or []
    children = snapshot.get("children") or []
    columns = snapshot.get("columns") or []
    fks = snapshot.get("fks") or []

    child_bytes: dict[tuple[str, str], int] = {}
    child_counts: dict[tuple[str, str], int] = {}
    roots = partition_roots(children)
    for ch in children:
        key = roots.get((ch.get("schema", ""), ch.get("table", "")), (ch.get("parent_schema", ""), ch.get("parent_table", "")))
        child_bytes[key] = child_bytes.get(key, 0) + int(ch.get("bytes") or 0)
        child_counts[key] = child_counts.get(key, 0) + 1

    cols_by_table: dict[tuple[str, str], list[dict[str, str]]] = {}
    for col in columns:
        key = (col.get("schema", ""), col.get("table", ""))
        cols_by_table.setdefault(key, []).append(
            {"n": str(col.get("name") or ""), "t": str(col.get("type") or "")}
        )

    pk_by_table: dict[tuple[str, str], list[str]] = {}
    uk_by_table: dict[tuple[str, str], list[list[str]]] = {}
    for k in snapshot.get("keys") or []:
        tkey = (k.get("schema", ""), k.get("table", ""))
        kcols = list(k.get("cols") or [])
        if not kcols:
            continue
        if k.get("type") == "PK":
            pk_by_table[tkey] = kcols
        else:
            uk_by_table.setdefault(tkey, []).append(kcols)

    fk_cols_by_table: dict[tuple[str, str], set[str]] = {}
    for fk in fks:
        tkey = (fk.get("schema", ""), fk.get("table", ""))
        for c in fk.get("cols") or []:
            fk_cols_by_table.setdefault(tkey, set()).add(c)

    indexes_by_table: dict[tuple[str, str], list[dict[str, Any]]] = {}
    index_findings: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for index in snapshot.get("indexes") or []:
        key = (index["schema"], index["table"])
        indexes_by_table.setdefault(key, []).append(
            {k: index[k] for k in ("name", "cols", "bytes", "scans", "unique", "valid", "constraint")}
        )
        if not index["valid"]:
            index_findings.setdefault(key, []).append(
                {"rule": "CAT-009", "level": "P1", "reason": f"Invalid or unfinished index: {index['name']}"}
            )
    for group in duplicate_indexes(snapshot):
        key = (group[0]["schema"], group[0]["table"])
        index_findings.setdefault(key, []).append(
            {
                "rule": "CAT-010",
                "level": "P2",
                "reason": "Identical indexes: " + ", ".join(i["name"] for i in group) + f" on {group[0]['cols']}",
                "nums": {"bytes": [i["bytes"] for i in group], "scans": [i["scans"] for i in group]},
            }
        )
    for con in snapshot.get("unvalidated") or []:
        index_findings.setdefault((con["schema"], con["table"]), []).append(
            {"rule": "CAT-008", "level": "P2", "reason": f"Constraint not validated: {con['name']}"}
        )

    # Build table list with rolled-up bytes, keys, and per-table rule findings
    tables: list[dict[str, Any]] = []
    for p in parents:
        key = (p.get("schema", ""), p.get("table", ""))
        rolled = int(p.get("bytes") or 0) + child_bytes.get(key, 0)
        live = int(p.get("live_estimate") or 0)
        tcols = cols_by_table.get(key, [])
        tfindings: list[dict[str, Any]] = list(index_findings.get(key, []))
        if not tcols:
            tfindings.append({"rule": "CAT-001", "level": "P1", "reason": "No exported columns (missing shape)"})
        text_clocks = [c["n"] for c in tcols if c["t"] == "text" and c["n"].endswith("_at")]
        if text_clocks:
            tfindings.append({
                "rule": "CAT-004",
                "level": "P3",
                "reason": f"Text *_at columns: {', '.join(text_clocks[:5])}" + ("…" if len(text_clocks) > 5 else ""),
            })
        if live == 0 and rolled >= 10 * 1024 * 1024:
            tfindings.append({"rule": "CAT-005", "level": "P3", "reason": "Zero live row estimate on table ≥ 10 MB"})
        tables.append(
            {
                "schema": key[0],
                "table": key[1],
                "kind": str(p.get("kind") or "r"),
                "bytes": rolled,
                "live_estimate": live,
                "partitions": child_counts.get(key, 0),
                "pk": pk_by_table.get(key, []),
                "uks": uk_by_table.get(key, []),
                "fk_cols": sorted(fk_cols_by_table.get(key, set())),
                "cols": tcols,
                "indexes": indexes_by_table.get(key, []),
                "findings": tfindings,
            }
        )

    tables.sort(key=lambda x: x["bytes"], reverse=True)
    # Mark top-10 share contributors if CAT-006 triggered
    obs = snapshot.get("observations") or {}
    top10_bp = (obs.get("top10_share_bp") or {}).get("value")
    if isinstance(top10_bp, (int, float)) and top10_bp >= 9000:
        for t in tables[:10]:
            t["findings"].append({"rule": "CAT-006", "level": "P3", "reason": f"Top-10 largest table ({top10_bp / 100:.1f}% of this database)"})

    # Deduplicate FK edges and infer cardinality (1:1 or 1:N)
    seen_fk: set[tuple[str, str, str]] = set()
    fk_edges: list[dict[str, Any]] = []
    for fk in fks:
        tkey = (fk.get("schema", ""), fk.get("table", ""))
        frm = f"{tkey[0]}.{tkey[1]}"
        to = f"{fk.get('foreign_schema', '')}.{fk.get('foreign_table', '')}"
        name = str(fk.get("name") or "")
        sig = (frm, to, name)
        if sig in seen_fk:
            continue
        seen_fk.add(sig)
        fcols = list(fk.get("cols") or [])
        tcols_ref = list(fk.get("foreign_cols") or [])
        src_pk = pk_by_table.get(tkey, [])
        src_uks = uk_by_table.get(tkey, [])
        fset = set(fcols)
        # Cardinality heuristic:
        # 1:1 if FK columns exactly match PK or a UK on the referencing table
        # 1:N otherwise (parent 1 → N child). A single FK is never M:N; the schema map
        # marks the junction table that makes its two parents many-to-many.
        if fset and (fset == set(src_pk) or any(fset == set(u) for u in src_uks)):
            card = "1:1"
        else:
            card = "1:N"
        fk_edges.append({
            "from": frm,
            "to": to,
            "name": name,
            "from_cols": fcols,
            "to_cols": tcols_ref,
            "card": card,
        })

    return {
        "tables": tables,
        "fks": fk_edges,
        "total_bytes": sum(t["bytes"] for t in tables),
        "table_count": len(tables),
        "partition_count": sum(t["partitions"] for t in tables),
        "fk_count": len(fk_edges),
    }


def collect_local_target(target: dict[str, Any], collector: CollectFn | None = None) -> dict[str, Any]:
    if target.get("adapter") != "pg16":
        return {
            "status": "unsupported",
            "reason": "adapter_gap",
            "observations": {},
        }
    try:
        snapshot = (collector or collect_catalog)(target)
    except Exception as exc:
        reason = str(exc)[:120] or "collector_failed"
        if "denied" in reason.lower() or "password" in reason.lower() or "observer" in reason.lower():
            reason = "denied"
        elif "timeout" in reason.lower():
            reason = "timeout"
        return {"status": "error", "reason": reason, "observations": {}}
    schema_summary = _build_schema_summary(snapshot) if snapshot.get("parents") is not None else None
    return {
        "status": "ok",
        "reason": "",
        "digest": snapshot.get("digest") or _digest(snapshot.get("observations") or {}),
        "observations": snapshot.get("observations") or {},
        "engine": snapshot.get("engine"),
        "schema": schema_summary,
        "sample": snapshot.get("sample") or {},
        "shape": build_shape(snapshot),
        "ledger": snapshot.get("ledger") or {},
        "sections": snapshot.get("sections") or {},
        "observer_excess": snapshot.get("observer_excess"),
    }


def collect_local_receipts(
    data_dir: Path,
    *,
    collector: CollectFn | None = None,
) -> dict[str, Any]:
    expected = freeze_expected_set(data_dir)
    receipts = []
    local_node = expected["local_node"]
    receipts.append(
        {
            "target_id": f"node:{local_node}",
            "collector": "inventory",
            "status": "ok",
            "digest": _digest({"node": local_node}),
            "payload": {"node": local_node, "role": "local"},
        }
    )
    subjects = []
    failures = 0
    observer_counts: list[int | None] = []
    for target in load_targets(data_dir):
        if not target.get("enabled", True) or target.get("peer_id"):
            continue
        result = collect_local_target(target, collector)
        status = "ok" if result["status"] == "ok" else "error"
        if status != "ok":
            failures += 1
        observer_counts.append(result.get("observer_excess"))
        receipts.append(
            {
                "target_id": target["id"],
                "collector": "pg16_catalog" if target.get("adapter") == "pg16" else "adapter",
                "status": status,
                "digest": result.get("digest") or _digest(result),
                "payload": {
                    "reason": result.get("reason") or "",
                    "observations": result.get("observations") or {},
                    "target": public_target(target),
                    **({"schema": result["schema"]} if result.get("schema") else {}),
                    **{k: result[k] for k in ("sample", "ledger", "sections") if result.get(k)},
                    # Moved to the version store by start_run; never kept in the receipt row.
                    **({"schema_shape": result["shape"]} if result.get("shape") else {}),
                },
            }
        )
        subjects.append(_database_subject(target, result))
    instance_obs = {
        "collector_failures": {"state": "ok", "value": failures, "refs": ["collector.local"]},
        "observer_overreach": (
            {"state": "ok", "value": sum(observer_counts), "refs": ["catalog.observer"]}
            if observer_counts and None not in observer_counts
            else {"state": "unknown", "reason": "not_collected"}
        ),
        "pool_pressure_bins": {"state": "unknown", "reason": "not_collected"},
    }
    subjects.append(
        {
            "key": _subject_token(f"node.{local_node}"),
            "kind": "instance",
            "profiles": ["core", "pg16"],
            "observations": instance_obs,
        }
    )
    return {"ok": True, "expected": expected, "receipts": receipts, "subjects": subjects}


def _bind_versions(
    conn: Any, data_dir: Path, run_id: str, receipts: list[dict[str, Any]], subjects: dict[str, dict[str, Any]]
) -> dict[str, dict[str, Any]]:
    """Tie each database receipt to a schema version and fill rules that need history or a baseline."""
    versions: dict[str, dict[str, Any]] = {}
    for receipt in receipts:
        payload = receipt.get("payload") or {}
        target_id = receipt["target_id"]
        shape = payload.pop("schema_shape", None)
        subject = subjects.get(target_id)
        if receipt["status"] != "ok" or subject is None or subject["kind"] != "database":
            continue
        if payload.get("sample"):
            apply_history(subject["observations"], payload["sample"], previous_samples(conn, target_id))
        if not shape:
            continue
        version = schema_version.record(data_dir, target_id, shape, run_id=run_id, ledger=payload.get("ledger"))
        payload["schema_version"] = versions[target_id] = version
        if "drift" in version:
            key = _subject_token(f"baseline.{target_id}")
            outside = {"state": "na", "reason": "outside_role"}
            subjects[key] = {
                "key": key,
                "kind": "group",
                "profiles": ["core"],
                "observations": {
                    "excess_writers": outside,
                    "replica_deficit": outside,
                    "unexpected_drift": {
                        "state": "ok",
                        "value": version["drift"],
                        "refs": [f"schema.v{version['approved']}", f"schema.v{version['seq']}"],
                    },
                },
            }
    return versions


def _annotate(
    results: list[dict[str, Any]], receipts: list[dict[str, Any]], versions: dict[str, dict[str, Any]]
) -> None:
    """Attach the schema version and the offending objects to every database result."""
    bound = dict(versions)
    bound.update({_subject_token(f"baseline.{key}"): row for key, row in versions.items()})
    objects: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for receipt in receipts:
        for table in ((receipt.get("payload") or {}).get("schema") or {}).get("tables") or []:
            for finding in table.get("findings") or []:
                objects.setdefault((receipt["target_id"], finding["rule"]), []).append(
                    {
                        "table": f"{table['schema']}.{table['table']}",
                        "detail": finding["reason"],
                        **({"nums": finding["nums"]} if finding.get("nums") else {}),
                    }
                )
    for row in results:
        version = bound.get(row["subject"])
        if version:
            row["schema_version"] = {"seq": version["seq"], "fingerprint": version["fingerprint"]}
        found = objects.get((row["subject"], row["rule"]))
        if found and row["status"] != "PASS":
            row["objects"] = found[:200]


def _database_subject(target: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    profiles = list(target.get("profiles") or ["core"])
    if "core" not in profiles:
        profiles.insert(0, "core")
    observations = dict(result.get("observations") or {})
    if result.get("status") != "ok":
        observations = {}
    return {
        "key": target["id"],
        "kind": "database" if target.get("kind") == "database" else target.get("kind") or "database",
        "profiles": profiles,
        "observations": observations,
    }


def _peer_collect(data_dir: Path, peer_id: str) -> dict[str, Any]:
    code, body, _ctype = remote_peers.proxy_json(
        data_dir,
        peer_id,
        "/v1/admin/db-audits/collect",
        method="POST",
        body=b"{}",
        timeout_s=60.0,
    )
    if code != 200:
        raise RuntimeError(f"peer_http_{code}")
    doc = json.loads(body.decode("utf-8"))
    if not isinstance(doc, dict) or not doc.get("ok"):
        raise RuntimeError("peer_collect_failed")
    return doc


def start_run(
    data_dir: Path,
    db_path: Path,
    body: dict[str, Any] | None,
    *,
    actor: str = "admin",
    collector: CollectFn | None = None,
    peer_collect: PeerCollectFn | None = None,
) -> dict[str, Any]:
    payload = body if isinstance(body, dict) else {}
    reject_forbidden_fields(payload)
    extra = set(payload) - {"scope", "idempotency_key"}
    if extra:
        raise ValueError("unsupported_field:" + ",".join(sorted(extra)))
    scope = str(payload.get("scope") or "cluster").strip() or "cluster"
    if scope not in {"cluster", "local"}:
        raise ValueError("invalid_scope")
    expected = freeze_expected_set(data_dir)
    run_id = str(payload.get("idempotency_key") or "").strip() or uuid.uuid4().hex[:16]
    conn = store.connect(db_path)
    try:
        ensure_tables(conn)
        existing = get_run(conn, run_id)
        if existing:
            return run_detail(conn, run_id)
        insert_run(
            conn,
            {
                "id": run_id,
                "state": "collecting",
                "scope": scope,
                "actor": actor,
                "catalog_sha256": CATALOG_SHA256,
                "policy": "v1-default",
                "expected": expected,
            },
        )
        conn.commit()
    finally:
        conn.close()

    local = collect_local_receipts(data_dir, collector=collector)
    receipts = list(local["receipts"])
    subjects = list(local["subjects"])
    peer_errors: list[dict[str, str]] = []
    if scope == "cluster":
        fetch = peer_collect or (lambda peer_id: _peer_collect(data_dir, peer_id))
        for item in expected["instances"]:
            peer_id = str(item.get("peer_id") or "")
            if not peer_id:
                continue
            try:
                remote = fetch(peer_id)
                receipts.append(
                    {
                        "target_id": f"peer:{peer_id}",
                        "collector": "inventory",
                        "status": "ok",
                        "digest": _digest({"peer": peer_id}),
                        "payload": {"peer_id": peer_id},
                    }
                )
                for receipt in remote.get("receipts") or []:
                    if receipt.get("collector") == "inventory":
                        continue
                    receipts.append(receipt)
                subjects.extend(remote.get("subjects") or [])
            except Exception as exc:
                peer_errors.append({"peer_id": peer_id, "reason": str(exc)[:120]})

    inv = inventory_observations(expected, receipts, load_targets(data_dir))
    subjects.append(
        {
            "key": "fleet.cluster",
            "kind": "cluster",
            "profiles": ["core"],
            "observations": {
                "missing_receipts": inv["missing_receipts"],
                "duplicate_targets": inv["duplicate_targets"],
                "uncovered_targets": inv["uncovered_targets"],
            },
        }
    )
    # Deduplicate subject keys if a peer returned the cluster subject.
    uniq: dict[str, dict[str, Any]] = {}
    for subject in subjects:
        uniq[str(subject["key"])] = subject
    conn = store.connect(db_path)
    try:
        ensure_tables(conn)
        versions = _bind_versions(conn, data_dir, run_id, receipts, uniq)
    finally:
        conn.close()
    evaluation = evaluate_snapshot({"run": run_id, "policy": "v1-default", "subjects": list(uniq.values())})
    _annotate(evaluation["results"], receipts, versions)
    state = "partial" if peer_errors or inv["missing_ids"] else "complete"
    summary = {
        "counts": evaluation["counts"],
        "coverage_bp": evaluation["coverage_bp"],
        "missing_ids": inv["missing_ids"],
        "peer_errors": peer_errors,
        "schema_versions": versions,
        "result_digest": _digest(evaluation["results"]),
        "finished": time.time(),
    }

    conn = store.connect(db_path)
    try:
        ensure_tables(conn)
        current = get_run(conn, run_id)
        if current and current.get("sealed"):
            return run_detail(conn, run_id)
        for receipt in receipts:
            insert_receipt(
                conn,
                {
                    "run_id": run_id,
                    "target_id": receipt["target_id"],
                    "collector": receipt["collector"],
                    "attempt": 1,
                    "status": receipt["status"],
                    "digest": receipt["digest"],
                    "payload": receipt.get("payload") or {},
                },
            )
        replace_results(conn, run_id, evaluation["results"])
        for item in evaluation["results"]:
            if item["status"] == "PASS":
                resolve_finding(conn, f"{item['rule']}:{item['subject']}")
            if item["status"] != "FINDING":
                continue
            upsert_finding(
                conn,
                {
                    "id": f"{item['rule']}:{item['subject']}",
                    "target_id": item["subject"],
                    "rule_id": item["rule"],
                    "subject": item["subject"],
                    "object_key": "",
                    "status": "open",
                    "level": item["level"],
                    "metric": item["metric"],
                    "value": item.get("value"),
                    "predicate": item.get("predicate"),
                    "proposal": item.get("proposal"),
                    "verify": item.get("verify"),
                    "refs": item.get("refs") or [],
                    "schema_version": item.get("schema_version"),
                },
            )
        update_run(conn, run_id, state=state, summary=summary, sealed=True)
        conn.commit()
        return run_detail(conn, run_id)
    finally:
        conn.close()


def run_detail(conn: Any, run_id: str) -> dict[str, Any]:
    row = get_run(conn, run_id)
    if row is None:
        raise ValueError("not_found")
    return {
        "ok": True,
        "run": row,
        "receipts": list_receipts(conn, run_id),
        "results": list_results(conn, run_id),
    }


def cancel_run(db_path: Path, run_id: str) -> dict[str, Any]:
    conn = store.connect(db_path)
    try:
        ensure_tables(conn)
        row = get_run(conn, run_id)
        if row is None:
            raise ValueError("not_found")
        if row.get("sealed"):
            raise ValueError("already_sealed")
        update_run(conn, run_id, state="cancelled", summary=row.get("summary") or {}, sealed=True)
        conn.commit()
        return {"ok": True, "id": run_id, "state": "cancelled"}
    finally:
        conn.close()
