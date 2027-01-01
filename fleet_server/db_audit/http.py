"""HTTP dispatch for /v1/admin/db-audits."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from fleet_server import store
from fleet_server.db_audit import ai_review, schema_version
from fleet_server.db_audit.catalog import public_catalog
from fleet_server.db_audit.inventory import freeze_expected_set
from fleet_server.db_audit.persist import add_disposition, ensure_tables, get_finding, list_findings, list_runs
from fleet_server.db_audit.runs import cancel_run, collect_local_receipts, run_detail, start_run
from fleet_server.db_audit.targets import load_targets, public_target, reject_forbidden_fields, upsert_target

PREFIX = "/v1/admin/db-audits"


def matches(path: str) -> bool:
    return path == PREFIX or path.startswith(PREFIX + "/")


def dispatch(
    method: str,
    path: str,
    *,
    data_dir: Path,
    db_path: Path,
    body: dict[str, Any] | None = None,
    query: str = "",
    actor: str = "admin",
) -> tuple[int, dict[str, Any]]:
    method = method.upper()
    parsed = urlparse(path if "?" in path else path + (("?" + query) if query else ""))
    route = parsed.path
    qs = parse_qs(parsed.query)
    try:
        if method == "GET" and route == PREFIX + "/targets":
            expected = freeze_expected_set(data_dir)
            return 200, {
                "ok": True,
                "expected": expected,
                "targets": [public_target(row) for row in load_targets(data_dir)],
            }
        if method == "POST" and route == PREFIX + "/targets":
            row = upsert_target(data_dir, body if isinstance(body, dict) else {})
            return 200, {"ok": True, "target": public_target(row)}
        if method == "POST" and route == PREFIX + "/collect":
            return 200, collect_local_receipts(data_dir)
        if method == "POST" and route == PREFIX + "/runs":
            return 200, start_run(data_dir, db_path, body if isinstance(body, dict) else {}, actor=actor)
        if method == "GET" and route == PREFIX + "/runs":
            conn = store.connect(db_path)
            try:
                ensure_tables(conn)
                return 200, {"ok": True, "runs": list_runs(conn)}
            finally:
                conn.close()
        if method == "GET" and route.startswith(PREFIX + "/runs/") and route.endswith("/export"):
            run_id = route[len(PREFIX + "/runs/") : -len("/export")].strip("/")
            return 200, _export_run(db_path, run_id, (qs.get("format") or ["json"])[0])
        if method == "GET" and route.startswith(PREFIX + "/runs/"):
            # Accept only bare run IDs (16 hex chars); reject sub-paths like /results
            run_id = route[len(PREFIX + "/runs/") :].strip("/")
            if "/" in run_id:
                return 404, {"ok": False, "error": "not_found"}
            conn = store.connect(db_path)
            try:
                ensure_tables(conn)
                return 200, run_detail(conn, run_id)
            finally:
                conn.close()
        if method == "POST" and route.startswith(PREFIX + "/runs/") and route.endswith("/cancel"):
            run_id = route[len(PREFIX + "/runs/") : -len("/cancel")].strip("/")
            return 200, cancel_run(db_path, run_id)
        if method == "GET" and route == PREFIX + "/findings":
            conn = store.connect(db_path)
            try:
                ensure_tables(conn)
                status = (qs.get("status") or [""])[0].strip() or None
                return 200, {"ok": True, "findings": list_findings(conn, status=status)}
            finally:
                conn.close()
        if method == "POST" and route.startswith(PREFIX + "/findings/") and route.endswith("/disposition"):
            finding_id = route[len(PREFIX + "/findings/") : -len("/disposition")].strip("/")
            finding_id = unquote(finding_id)
            return 200, _disposition(db_path, finding_id, body if isinstance(body, dict) else {}, actor)
        if method == "GET" and route == PREFIX + "/schemas":
            return 200, {"ok": True, "schemas": schema_version.list_registries(data_dir)}
        if method == "GET" and route == PREFIX + "/schemas/diff":
            target, old, new = ((qs.get(name) or [""])[0] for name in ("target", "from", "to"))
            if not (old.isdigit() and new.isdigit()):
                raise ValueError("invalid_version")
            items = schema_version.diff_versions(data_dir, target, int(old), int(new))
            return 200, {"ok": True, "target": target, "from": int(old), "to": int(new), "count": len(items), "changes": items[:500]}
        if method == "POST" and route == PREFIX + "/schemas/approve":
            return 200, _approve(data_dir, body if isinstance(body, dict) else {}, actor)
        if method == "GET" and route == PREFIX + "/ai":
            return 200, ai_review.public_state(data_dir)
        if method == "POST" and route == PREFIX + "/ai/settings":
            payload = body if isinstance(body, dict) else {}
            reject_forbidden_fields(payload)
            return 200, ai_review.save_settings(data_dir, payload)
        if method == "POST" and route == PREFIX + "/ai/reviews":
            return 200, _ai_review(data_dir, db_path, body if isinstance(body, dict) else {})
        if method == "GET" and route == PREFIX + "/catalog":
            return 200, public_catalog()
        if method == "GET" and route == PREFIX:
            conn = store.connect(db_path)
            try:
                ensure_tables(conn)
                latest = list_runs(conn, limit=1)
                findings = list_findings(conn, status="open")
                target_rows = load_targets(data_dir)
                resp: dict[str, Any] = {
                    "ok": True,
                    "latest_run": latest[0] if latest else None,
                    "open_findings": len(findings),
                    "p0": sum(1 for item in findings if item.get("level") == "P0"),
                    "p1": sum(1 for item in findings if item.get("level") == "P1"),
                    "targets": len(target_rows),
                }
                include = set(qs.get("include") or [])
                # Bundled includes — each saves a round-trip for the requesting mode.
                # ?include=targets  → enrolled target list (initial load)
                # ?include=runs     → run history list (History mode)
                # ?include=catalog  → full 69-rule catalog (Catalog mode)
                if "targets" in include:
                    resp["targets_list"] = [public_target(row) for row in target_rows]
                if "runs" in include:
                    resp["runs_list"] = list_runs(conn, limit=20)
                if "catalog" in include:
                    resp["catalog"] = public_catalog()
                return 200, resp
            finally:
                conn.close()
    except ValueError as exc:
        message = str(exc)
        code = 404 if message == "not_found" else 400
        return code, {"ok": False, "error": message[:200]}
    return 404, {"ok": False, "error": "not_found"}


def _approve(data_dir: Path, body: dict[str, Any], actor: str) -> dict[str, Any]:
    seq = body.get("version")
    reason = str(body.get("reason") or "").strip()
    if type(seq) is not int:
        raise ValueError("invalid_version")
    if not reason:
        raise ValueError("reason_required")
    doc = schema_version.approve(data_dir, str(body.get("target") or ""), seq, actor=actor, reason=reason[:400])
    return {"ok": True, "schema": doc}


def _ai_review(data_dir: Path, db_path: Path, body: dict[str, Any]) -> dict[str, Any]:
    reject_forbidden_fields(body)
    run_id = str(body.get("run_id") or "")
    conn = store.connect(db_path)
    try:
        ensure_tables(conn)
        results = run_detail(conn, run_id)["results"]
    finally:
        conn.close()
    result = next((r for r in results if r["rule"] == body.get("rule") and r["subject"] == body.get("subject")), None)
    review = ai_review.start_review(
        data_dir, result, run_id=run_id, preference=str(body.get("preference") or ""), force=body.get("force") is True
    )
    return {"ok": True, "review": review}


def _disposition(db_path: Path, finding_id: str, body: dict[str, Any], actor: str) -> dict[str, Any]:
    decision = str(body.get("decision") or "").strip()
    reason = str(body.get("reason") or "").strip()
    if decision not in {"reviewed", "accepted_risk", "open"}:
        raise ValueError("invalid_decision")
    if not reason:
        raise ValueError("reason_required")
    conn = store.connect(db_path)
    try:
        ensure_tables(conn)
        if get_finding(conn, finding_id) is None:
            raise ValueError("not_found")
        add_disposition(conn, finding_id, actor, decision, reason[:400])
        conn.commit()
        return {"ok": True, "id": finding_id, "status": decision}
    finally:
        conn.close()


def _export_run(db_path: Path, run_id: str, fmt: str) -> dict[str, Any]:
    conn = store.connect(db_path)
    try:
        ensure_tables(conn)
        detail = run_detail(conn, run_id)
    finally:
        conn.close()
    blob = json.dumps(detail, sort_keys=True)
    for banned in ("password", "dsn", "postgres://", "postgresql://"):
        if banned in blob.lower():
            raise ValueError("export_redaction_failed")
    if fmt == "markdown":
        lines = [
            f"# DB audit {run_id}",
            "",
            f"State: {detail['run']['state']}",
            f"Coverage bp: {detail['run']['summary'].get('coverage_bp')}",
            "",
        ]
        for item in detail["results"]:
            if item.get("status") != "FINDING":
                continue
            lines.append(
                f"- {item['level']} {item['rule']} {item['subject']}: {item.get('value')} {item.get('predicate')}"
            )
        return {"ok": True, "format": "markdown", "markdown": "\n".join(lines) + "\n"}
    return {"ok": True, "format": "json", "export": detail}
