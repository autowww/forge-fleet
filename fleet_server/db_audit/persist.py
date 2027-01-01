"""Fleet SQLite persistence for DB audit runs, receipts, results, and findings."""

from __future__ import annotations

import json
import sqlite3
import time
from typing import Any


def ensure_tables(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS db_audit_runs (
            id TEXT PRIMARY KEY,
            state TEXT NOT NULL,
            scope TEXT NOT NULL,
            actor TEXT NOT NULL,
            catalog_sha256 TEXT NOT NULL,
            policy TEXT NOT NULL,
            expected_json TEXT NOT NULL,
            summary_json TEXT NOT NULL,
            created REAL NOT NULL,
            updated REAL NOT NULL,
            sealed INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS db_audit_receipts (
            run_id TEXT NOT NULL,
            target_id TEXT NOT NULL,
            collector TEXT NOT NULL,
            attempt INTEGER NOT NULL,
            status TEXT NOT NULL,
            digest TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            created REAL NOT NULL,
            PRIMARY KEY (run_id, target_id, collector, attempt)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS db_audit_results (
            run_id TEXT NOT NULL,
            rule_id TEXT NOT NULL,
            subject TEXT NOT NULL,
            status TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            PRIMARY KEY (run_id, rule_id, subject)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS db_audit_findings (
            id TEXT PRIMARY KEY,
            target_id TEXT NOT NULL,
            rule_id TEXT NOT NULL,
            subject TEXT NOT NULL,
            object_key TEXT NOT NULL,
            status TEXT NOT NULL,
            first_seen REAL NOT NULL,
            last_seen REAL NOT NULL,
            payload_json TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS db_audit_dispositions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            finding_id TEXT NOT NULL,
            actor TEXT NOT NULL,
            decision TEXT NOT NULL,
            reason TEXT NOT NULL,
            created REAL NOT NULL
        )
        """
    )


def insert_run(conn: sqlite3.Connection, row: dict[str, Any]) -> None:
    now = time.time()
    conn.execute(
        """
        INSERT INTO db_audit_runs (
            id, state, scope, actor, catalog_sha256, policy, expected_json, summary_json, created, updated, sealed
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
        """,
        (
            row["id"],
            row["state"],
            row["scope"],
            row["actor"],
            row["catalog_sha256"],
            row["policy"],
            json.dumps(row["expected"], sort_keys=True),
            json.dumps(row.get("summary") or {}, sort_keys=True),
            now,
            now,
        ),
    )


def update_run(conn: sqlite3.Connection, run_id: str, *, state: str, summary: dict[str, Any], sealed: bool) -> None:
    conn.execute(
        """
        UPDATE db_audit_runs
        SET state = ?, summary_json = ?, updated = ?, sealed = ?
        WHERE id = ?
        """,
        (state, json.dumps(summary, sort_keys=True), time.time(), 1 if sealed else 0, run_id),
    )


def get_run(conn: sqlite3.Connection, run_id: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM db_audit_runs WHERE id = ?", (run_id,)).fetchone()
    if row is None:
        return None
    return _run_public(row)


def list_runs(conn: sqlite3.Connection, limit: int = 20) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM db_audit_runs ORDER BY created DESC LIMIT ?",
        (max(1, min(limit, 100)),),
    ).fetchall()
    return [_run_public(row) for row in rows]


def _run_public(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "state": row["state"],
        "scope": row["scope"],
        "actor": row["actor"],
        "catalog_sha256": row["catalog_sha256"],
        "policy": row["policy"],
        "expected": json.loads(row["expected_json"] or "[]"),
        "summary": json.loads(row["summary_json"] or "{}"),
        "created": row["created"],
        "updated": row["updated"],
        "sealed": bool(row["sealed"]),
    }


def insert_receipt(conn: sqlite3.Connection, receipt: dict[str, Any]) -> None:
    conn.execute(
        """
        INSERT OR REPLACE INTO db_audit_receipts (
            run_id, target_id, collector, attempt, status, digest, payload_json, created
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            receipt["run_id"],
            receipt["target_id"],
            receipt["collector"],
            int(receipt.get("attempt") or 1),
            receipt["status"],
            receipt["digest"],
            json.dumps(receipt.get("payload") or {}, sort_keys=True),
            time.time(),
        ),
    )


def list_receipts(conn: sqlite3.Connection, run_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM db_audit_receipts WHERE run_id = ? ORDER BY target_id, collector",
        (run_id,),
    ).fetchall()
    out = []
    for row in rows:
        out.append(
            {
                "run_id": row["run_id"],
                "target_id": row["target_id"],
                "collector": row["collector"],
                "attempt": row["attempt"],
                "status": row["status"],
                "digest": row["digest"],
                "payload": json.loads(row["payload_json"] or "{}"),
            }
        )
    return out


def replace_results(conn: sqlite3.Connection, run_id: str, results: list[dict[str, Any]]) -> None:
    conn.execute("DELETE FROM db_audit_results WHERE run_id = ?", (run_id,))
    for item in results:
        conn.execute(
            """
            INSERT INTO db_audit_results (run_id, rule_id, subject, status, payload_json)
            VALUES (?, ?, ?, ?, ?)
            """,
            (run_id, item["rule"], item["subject"], item["status"], json.dumps(item, sort_keys=True)),
        )


def list_results(conn: sqlite3.Connection, run_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT payload_json FROM db_audit_results WHERE run_id = ? ORDER BY rule_id, subject",
        (run_id,),
    ).fetchall()
    return [json.loads(row["payload_json"]) for row in rows]


def upsert_finding(conn: sqlite3.Connection, finding: dict[str, Any]) -> None:
    now = time.time()
    existing = conn.execute(
        "SELECT first_seen, status, payload_json FROM db_audit_findings WHERE id = ?", (finding["id"],)
    ).fetchone()
    first_seen = float(existing["first_seen"]) if existing else now
    if existing and existing["status"] in {"reviewed", "accepted_risk"}:
        # A decision holds while the schema version and the measured value stay the same.
        was = json.loads(existing["payload_json"] or "{}")
        same = (was.get("schema_version") or {}).get("fingerprint") == (finding.get("schema_version") or {}).get("fingerprint")
        if same and was.get("value") == finding.get("value"):
            finding = {**finding, "status": existing["status"]}
    conn.execute(
        """
        INSERT OR REPLACE INTO db_audit_findings (
            id, target_id, rule_id, subject, object_key, status, first_seen, last_seen, payload_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            finding["id"],
            finding["target_id"],
            finding["rule_id"],
            finding["subject"],
            finding.get("object_key") or "",
            finding["status"],
            first_seen,
            now,
            json.dumps(finding, sort_keys=True),
        ),
    )


def resolve_finding(conn: sqlite3.Connection, finding_id: str) -> None:
    conn.execute("UPDATE db_audit_findings SET status = 'resolved' WHERE id = ?", (finding_id,))


def previous_samples(conn: sqlite3.Connection, target_id: str) -> list[dict[str, Any]]:
    """Counter samples from earlier successful receipts, newest first."""
    rows = conn.execute(
        """
        SELECT payload_json FROM db_audit_receipts
        WHERE target_id = ? AND status = 'ok' ORDER BY created DESC LIMIT 12
        """,
        (target_id,),
    ).fetchall()
    samples = (json.loads(row["payload_json"] or "{}").get("sample") for row in rows)
    return [item for item in samples if item]


def list_findings(conn: sqlite3.Connection, *, status: str | None = None) -> list[dict[str, Any]]:
    if status:
        rows = conn.execute(
            "SELECT * FROM db_audit_findings WHERE status = ? ORDER BY last_seen DESC",
            (status,),
        ).fetchall()
    else:
        rows = conn.execute("SELECT * FROM db_audit_findings ORDER BY last_seen DESC").fetchall()
    out = []
    for row in rows:
        payload = json.loads(row["payload_json"] or "{}")
        payload.update(
            {
                "id": row["id"],
                "first_seen": row["first_seen"],
                "last_seen": row["last_seen"],
                "status": row["status"],
            }
        )
        out.append(payload)
    return out


def get_finding(conn: sqlite3.Connection, finding_id: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM db_audit_findings WHERE id = ?", (finding_id,)).fetchone()
    if row is None:
        return None
    payload = json.loads(row["payload_json"] or "{}")
    payload.update({"id": row["id"], "first_seen": row["first_seen"], "last_seen": row["last_seen"], "status": row["status"]})
    return payload


def add_disposition(conn: sqlite3.Connection, finding_id: str, actor: str, decision: str, reason: str) -> None:
    conn.execute(
        """
        INSERT INTO db_audit_dispositions (finding_id, actor, decision, reason, created)
        VALUES (?, ?, ?, ?, ?)
        """,
        (finding_id, actor, decision, reason, time.time()),
    )
    conn.execute(
        "UPDATE db_audit_findings SET status = ? WHERE id = ?",
        (decision, finding_id),
    )
