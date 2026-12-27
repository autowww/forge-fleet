"""Plan queue, confirm, execute, and rollback for fleet-deployer."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fleet_server.fleet_deployer import audit, slots
from fleet_server.fleet_deployer.catalog import FORBIDDEN_APP_IDS, app_by_id, load_catalog
from fleet_server.fleet_deployer.compatibility import evaluate
from fleet_server.fleet_deployer.executors import execute_app, rollback_app
from fleet_server.fleet_deployer.paths import plans_dir

CONFIRM_PHRASE = "CONFIRM BREAKING DEPLOY"


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _plan_path(data_dir: Path, plan_id: str) -> Path:
    return plans_dir(data_dir) / f"{plan_id}.json"


def _log_path(data_dir: Path, plan_id: str) -> Path:
    return plans_dir(data_dir) / f"{plan_id}.log"


def _write_plan(data_dir: Path, plan: dict[str, Any]) -> None:
    plans_dir(data_dir).mkdir(parents=True, exist_ok=True)
    _plan_path(data_dir, plan["plan_id"]).write_text(json.dumps(plan, indent=2) + "\n", encoding="utf-8")


def _append_log(data_dir: Path, plan_id: str, line: str) -> None:
    plans_dir(data_dir).mkdir(parents=True, exist_ok=True)
    with _log_path(data_dir, plan_id).open("a", encoding="utf-8") as fh:
        fh.write(f"{_now()} {line}\n")


def load_plan(data_dir: Path, plan_id: str) -> dict[str, Any] | None:
    path = _plan_path(data_dir, plan_id)
    if not path.is_file():
        return None
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return doc if isinstance(doc, dict) else None


def list_plans(data_dir: Path) -> list[dict[str, Any]]:
    root = plans_dir(data_dir)
    if not root.is_dir():
        return []
    rows: list[dict[str, Any]] = []
    for path in sorted(root.glob("*.json")):
        doc = load_plan(data_dir, path.stem)
        if doc:
            rows.append(doc)
    return rows


def _order_apps(catalog_apps: list[dict[str, Any]], wanted: list[str]) -> list[str]:
    by_id = {a["app_id"]: a for a in catalog_apps}
    pending = [app_id for app_id in wanted if app_id in by_id]
    ordered: list[str] = []
    seen: set[str] = set()

    def visit(app_id: str) -> None:
        if app_id in seen or app_id not in by_id:
            return
        seen.add(app_id)
        for req in by_id[app_id].get("requires") or []:
            visit(str(req.get("app_id") or ""))
        if app_id in pending:
            ordered.append(app_id)

    for app_id in pending:
        visit(app_id)
    return ordered


def create_plan(
    data_dir: Path,
    body: dict[str, Any],
    *,
    initiator_token_id: str,
) -> dict[str, Any]:
    items = body.get("apps")
    if not isinstance(items, list) or not items:
        return {"ok": False, "error": "apps_required"}
    catalog = load_catalog(data_dir)
    desired: dict[str, str] = {}
    shas: dict[str, str] = {}
    wanted: list[str] = []
    for item in items:
        if not isinstance(item, dict):
            return {"ok": False, "error": "invalid_app_entry"}
        app_id = str(item.get("app_id") or "").strip()
        version = str(item.get("desired_version") or item.get("version") or "").strip()
        if app_id in FORBIDDEN_APP_IDS or app_by_id(data_dir, app_id) is None:
            return {"ok": False, "error": "app_not_migrated", "app_id": app_id}
        if not version:
            return {"ok": False, "error": "desired_version_required", "app_id": app_id}
        desired[app_id] = version
        sha = str(item.get("git_sha") or "").strip()
        if sha:
            shas[app_id] = sha
        wanted.append(app_id)
    compat = evaluate(data_dir, desired=desired)
    ordered = _order_apps(catalog["apps"], wanted)
    plan_id = uuid.uuid4().hex[:12]
    steps = []
    steps.append({"id": "fleet-channel", "kind": "preflight", "status": "pending"})
    for app_id in ordered:
        steps.append(
            {
                "id": f"deploy-{app_id}",
                "kind": "deploy",
                "app_id": app_id,
                "desired_version": desired[app_id],
                "git_sha": shas.get(app_id),
                "status": "pending",
            }
        )
    status = "queued"
    if compat["verdict"] in {"breaking_change", "unknown"}:
        status = "held"
    elif compat["verdict"] == "provider_stale":
        status = "held"
    plan = {
        "ok": True,
        "plan_id": plan_id,
        "status": status,
        "initiator_token_id": initiator_token_id,
        "created_at": _now(),
        "compatibility": compat,
        "desired": desired,
        "steps": steps,
        "confirmed": False,
    }
    _write_plan(data_dir, plan)
    _append_log(data_dir, plan_id, f"plan created status={status} verdict={compat['verdict']}")
    audit.record(
        data_dir,
        {"event": "plan_created", "plan_id": plan_id, "token_id": initiator_token_id, "status": status},
    )
    return plan


def confirm_plan(data_dir: Path, plan_id: str, phrase: str, *, token_id: str) -> dict[str, Any]:
    plan = load_plan(data_dir, plan_id)
    if plan is None:
        return {"ok": False, "error": "not_found"}
    if plan.get("status") != "held":
        return {"ok": False, "error": "not_held"}
    if str(phrase or "").strip() != CONFIRM_PHRASE:
        return {"ok": False, "error": "confirm_phrase_mismatch"}
    plan["confirmed"] = True
    plan["status"] = "queued"
    plan["confirmed_at"] = _now()
    _write_plan(data_dir, plan)
    _append_log(data_dir, plan_id, "breaking change confirmed")
    audit.record(data_dir, {"event": "plan_confirmed", "plan_id": plan_id, "token_id": token_id})
    return plan


def cancel_plan(data_dir: Path, plan_id: str, *, token_id: str) -> dict[str, Any]:
    plan = load_plan(data_dir, plan_id)
    if plan is None:
        return {"ok": False, "error": "not_found"}
    if plan.get("status") in {"complete", "running"}:
        return {"ok": False, "error": "cannot_cancel"}
    plan["status"] = "cancelled"
    _write_plan(data_dir, plan)
    for step in plan.get("steps") or []:
        app_id = step.get("app_id")
        if app_id:
            slots.release(data_dir, str(app_id), plan_id)
    audit.record(data_dir, {"event": "plan_cancelled", "plan_id": plan_id, "token_id": token_id})
    return plan


def _local_host_names() -> set[str]:
    import socket

    names = {"", "local"}
    try:
        host = socket.gethostname().split(".")[0].lower()
        names.add(host)
    except OSError:
        pass
    return names


def _execute_local_or_peer(
    data_dir: Path,
    app: dict[str, Any],
    version: str,
    git_sha: str | None,
    *,
    token_id: str,
) -> dict[str, Any]:
    host = str(app.get("host") or "local").strip().lower()
    if host in _local_host_names():
        return execute_app(data_dir, app, version, git_sha)
    from fleet_server import remote_peers

    plan_body = {
        "apps": [{"app_id": app["app_id"], "desired_version": version, "git_sha": git_sha or ""}],
        "initiator_token_id": token_id,
    }
    code, raw, _ctype = remote_peers.proxy_json(
        data_dir,
        host,
        "/v1/fleet-deployer/plans",
        method="POST",
        body=json.dumps(plan_body).encode("utf-8"),
    )
    if code >= 400:
        return {"ok": False, "error": "peer_plan_failed", "http_status": code, "peer": host}
    try:
        created = json.loads(raw.decode("utf-8")) if raw else {}
    except (UnicodeDecodeError, json.JSONDecodeError):
        return {"ok": False, "error": "peer_plan_invalid", "peer": host}
    peer_plan = str(created.get("plan_id") or "")
    if not peer_plan:
        return {"ok": False, "error": "peer_plan_missing", "peer": host}
    code2, raw2, _ = remote_peers.proxy_json(
        data_dir,
        host,
        f"/v1/fleet-deployer/plans/{peer_plan}/execute",
        method="POST",
        body=b"{}",
    )
    if code2 >= 400:
        return {"ok": False, "error": "peer_execute_failed", "http_status": code2, "peer": host}
    try:
        executed = json.loads(raw2.decode("utf-8")) if raw2 else {}
    except (UnicodeDecodeError, json.JSONDecodeError):
        executed = {}
    if isinstance(executed, dict) and (executed.get("status") == "complete" or executed.get("ok")):
        return {"ok": True, "channel": app.get("deploy_channel"), "app_id": app["app_id"], "peer": host, "runtime": executed}
    return {"ok": False, "error": "peer_execute_failed", "peer": host}


def execute_plan(data_dir: Path, plan_id: str, *, token_id: str) -> dict[str, Any]:
    plan = load_plan(data_dir, plan_id)
    if plan is None:
        return {"ok": False, "error": "not_found"}
    if plan.get("status") == "held" and not plan.get("confirmed"):
        return {"ok": False, "error": "breaking_change", "compatibility": plan.get("compatibility")}
    if plan.get("status") not in {"queued", "held"}:
        return {"ok": False, "error": "not_executable", "status": plan.get("status")}
    if (plan.get("compatibility") or {}).get("verdict") == "unknown" and not plan.get("confirmed"):
        return {"ok": False, "error": "unknown_compatibility"}
    plan["status"] = "running"
    _write_plan(data_dir, plan)
    acquired: list[str] = []
    try:
        for step in plan["steps"]:
            if step.get("kind") == "preflight":
                step["status"] = "complete"
                _append_log(data_dir, plan_id, "preflight complete")
                continue
            app_id = str(step.get("app_id") or "")
            app = app_by_id(data_dir, app_id)
            if app is None:
                raise RuntimeError("app_not_migrated")
            got = slots.try_acquire(data_dir, app_id, plan_id)
            if not got.get("ok"):
                plan["status"] = "queued"
                _write_plan(data_dir, plan)
                return {"ok": False, "error": "slot_held", "app_id": app_id}
            acquired.append(app_id)
            step["status"] = "running"
            _write_plan(data_dir, plan)
            result = _execute_local_or_peer(
                data_dir,
                app,
                str(step.get("desired_version") or ""),
                str(step.get("git_sha") or "") or None,
                token_id=token_id,
            )
            if not result.get("ok"):
                step["status"] = "failed"
                step["error"] = result.get("error")
                plan["status"] = "failed"
                _write_plan(data_dir, plan)
                _append_log(data_dir, plan_id, f"step {app_id} failed {result.get('error')}")
                return {"ok": False, "error": result.get("error"), "plan": plan}
            step["status"] = "complete"
            step["result"] = {"version": result.get("runtime", {}).get("version"), "git_sha": result.get("runtime", {}).get("git_sha")}
            _append_log(data_dir, plan_id, f"step {app_id} complete")
        plan["status"] = "complete"
        plan["completed_at"] = _now()
        _write_plan(data_dir, plan)
        audit.record(data_dir, {"event": "plan_complete", "plan_id": plan_id, "token_id": token_id})
        return plan
    finally:
        for app_id in acquired:
            slots.release(data_dir, app_id, plan_id)


def rollback_plan(data_dir: Path, plan_id: str, *, token_id: str) -> dict[str, Any]:
    plan = load_plan(data_dir, plan_id)
    if plan is None:
        return {"ok": False, "error": "not_found"}
    restored: list[dict[str, Any]] = []
    for step in reversed(plan.get("steps") or []):
        app_id = str(step.get("app_id") or "")
        if not app_id:
            continue
        restored.append(rollback_app(data_dir, app_id))
    plan["status"] = "complete"
    plan["rolled_back"] = True
    _write_plan(data_dir, plan)
    _append_log(data_dir, plan_id, "rollback complete")
    audit.record(data_dir, {"event": "plan_rollback", "plan_id": plan_id, "token_id": token_id})
    return {"ok": True, "plan_id": plan_id, "restored": restored}


def plan_log(data_dir: Path, plan_id: str) -> dict[str, Any]:
    path = _log_path(data_dir, plan_id)
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    return {"ok": True, "plan_id": plan_id, "log": text}
