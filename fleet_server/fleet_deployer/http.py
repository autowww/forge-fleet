"""HTTP dispatch for /v1/fleet-deployer/*."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from fleet_server import inbound_tokens
from fleet_server.fleet_deployer import auth, catalog, compatibility, inventory, plans
from fleet_server.fleet_deployer.runtime import read_runtime

_PLAN = re.compile(r"^/v1/fleet-deployer/plans/([^/]+)$")
_PLAN_CONFIRM = re.compile(r"^/v1/fleet-deployer/plans/([^/]+)/confirm$")
_PLAN_EXECUTE = re.compile(r"^/v1/fleet-deployer/plans/([^/]+)/execute$")
_PLAN_CANCEL = re.compile(r"^/v1/fleet-deployer/plans/([^/]+)/cancel$")
_PLAN_ROLLBACK = re.compile(r"^/v1/fleet-deployer/plans/([^/]+)/rollback$")
_PLAN_LOG = re.compile(r"^/v1/fleet-deployer/plans/([^/]+)/log$")
_TOKEN_REVOKE = re.compile(r"^/v1/fleet-deployer/tokens/([^/]+)$")


def _data_dir(handler: Any) -> Path:
    return Path(str(getattr(handler.server, "fleet_data_dir", ".") or ".")).resolve()


def _auth(handler: Any) -> Any:
    return getattr(handler, "_guard_auth", None)


def _token_id(handler: Any) -> str:
    ga = _auth(handler)
    return str(getattr(ga, "token_id", "") or "")


def _scopes(handler: Any) -> frozenset[str]:
    ga = _auth(handler)
    scopes = getattr(ga, "scopes", None)
    return frozenset(scopes or [])


def _require(handler: Any, scope: str) -> bool:
    if auth.has_deploy_scope(_scopes(handler), scope):
        return True
    handler._send(403, {"ok": False, "error": "deployer_scope_required", "required": scope})
    return False


def _require_admin(handler: Any) -> bool:
    scopes = _scopes(handler)
    if "admin" in scopes or auth.DEPLOY_ADMIN in scopes:
        return True
    handler._send(403, {"ok": False, "error": "deployer_scope_required", "required": "admin"})
    return False


def handle(handler: Any, method: str, path: str, body: dict[str, Any] | None = None) -> bool:
    if not path.startswith("/v1/fleet-deployer"):
        return False
    data_dir = _data_dir(handler)
    catalog.seed_catalog(data_dir)
    payload = body if isinstance(body, dict) else {}
    verb = method.upper()

    if path == "/v1/fleet-deployer/health" and verb == "GET":
        if not _require(handler, auth.DEPLOY_READ):
            return True
        handler._send(200, {"ok": True, "service": "fleet-deployer", "standalone": True})
        return True

    if path == "/v1/fleet-deployer/inventory" and verb == "GET":
        if not _require(handler, auth.DEPLOY_READ):
            return True
        qs = parse_qs(urlparse(handler.path).query or "")
        peers = (qs.get("peers") or [""])[0] in {"1", "true", "yes"}
        handler._send(200, inventory.inventory_payload(data_dir, include_peers=peers))
        return True

    if path == "/v1/fleet-deployer/compatibility" and verb == "GET":
        if not _require(handler, auth.DEPLOY_READ):
            return True
        handler._send(200, compatibility.evaluate(data_dir))
        return True

    if path == "/v1/fleet-deployer/catalog" and verb == "GET":
        if not _require(handler, auth.DEPLOY_READ):
            return True
        handler._send(200, {"ok": True, **catalog.load_catalog(data_dir)})
        return True

    if path == "/v1/fleet-deployer/catalog" and verb == "PUT":
        if not _require(handler, auth.DEPLOY_ADMIN):
            return True
        try:
            saved = catalog.save_catalog(data_dir, payload)
        except ValueError as ex:
            handler._send(400, {"ok": False, "error": str(ex)})
            return True
        handler._send(200, {"ok": True, **saved})
        return True

    if path == "/v1/fleet-deployer/plans" and verb == "GET":
        if not _require(handler, auth.DEPLOY_READ):
            return True
        handler._send(200, {"ok": True, "plans": plans.list_plans(data_dir)})
        return True

    if path == "/v1/fleet-deployer/plans" and verb == "POST":
        if not _require(handler, auth.DEPLOY_PLAN):
            return True
        out = plans.create_plan(data_dir, payload, initiator_token_id=_token_id(handler))
        handler._send(200 if out.get("ok") else 400, out)
        return True

    m = _PLAN.fullmatch(path)
    if m and verb == "GET":
        if not _require(handler, auth.DEPLOY_READ):
            return True
        plan = plans.load_plan(data_dir, m.group(1))
        if plan is None:
            handler._send(404, {"ok": False, "error": "not_found"})
            return True
        handler._send(200, plan)
        return True

    m = _PLAN_LOG.fullmatch(path)
    if m and verb == "GET":
        if not _require(handler, auth.DEPLOY_READ):
            return True
        handler._send(200, plans.plan_log(data_dir, m.group(1)))
        return True

    m = _PLAN_CONFIRM.fullmatch(path)
    if m and verb == "POST":
        if not _require(handler, auth.DEPLOY_CONFIRM):
            return True
        out = plans.confirm_plan(
            data_dir, m.group(1), str(payload.get("confirm") or ""), token_id=_token_id(handler)
        )
        code = 200 if out.get("ok") or out.get("plan_id") else 400
        if out.get("error") == "not_found":
            code = 404
        handler._send(code, out)
        return True

    m = _PLAN_EXECUTE.fullmatch(path)
    if m and verb == "POST":
        if not _require(handler, auth.DEPLOY_EXECUTE):
            return True
        out = plans.execute_plan(data_dir, m.group(1), token_id=_token_id(handler))
        if out.get("error") == "not_found":
            handler._send(404, out)
            return True
        if out.get("error") == "slot_held":
            handler._send(409, out)
            return True
        if out.get("error") in {"breaking_change", "unknown_compatibility", "not_executable"}:
            handler._send(409, out)
            return True
        handler._send(200 if out.get("ok") or out.get("status") == "complete" else 502, out)
        return True

    m = _PLAN_CANCEL.fullmatch(path)
    if m and verb == "POST":
        if not _require(handler, auth.DEPLOY_PLAN):
            return True
        out = plans.cancel_plan(data_dir, m.group(1), token_id=_token_id(handler))
        handler._send(404 if out.get("error") == "not_found" else 200 if out.get("plan_id") else 400, out)
        return True

    m = _PLAN_ROLLBACK.fullmatch(path)
    if m and verb == "POST":
        if not _require(handler, auth.DEPLOY_EXECUTE):
            return True
        out = plans.rollback_plan(data_dir, m.group(1), token_id=_token_id(handler))
        handler._send(404 if out.get("error") == "not_found" else 200, out)
        return True

    if path == "/v1/fleet-deployer/tokens" and verb == "GET":
        if not _require_admin(handler):
            return True
        handler._send(200, {"ok": True, "tokens": inbound_tokens.public_token_rows(data_dir)})
        return True

    if path == "/v1/fleet-deployer/tokens" and verb == "POST":
        if not _require_admin(handler):
            return True
        label = str(payload.get("label") or "").strip()
        scopes = payload.get("scopes") or ["deploy:read", "deploy:plan", "deploy:execute", "deploy:confirm"]
        if not label:
            handler._send(400, {"ok": False, "error": "label_required"})
            return True
        if not isinstance(scopes, list):
            handler._send(400, {"ok": False, "error": "invalid_scopes"})
            return True
        clean = [str(s) for s in scopes if str(s) in auth.DEPLOY_SCOPES]
        if not clean:
            handler._send(400, {"ok": False, "error": "deploy_scopes_required"})
            return True
        tid, raw = inbound_tokens.issue_token(data_dir, label=label, scopes=clean)
        handler._send(200, {"ok": True, "token_id": tid, "token": raw, "scopes": clean, "label": label})
        return True

    m = _TOKEN_REVOKE.fullmatch(path)
    if m and verb == "DELETE":
        if not _require_admin(handler):
            return True
        ok = inbound_tokens.revoke_token(data_dir, m.group(1))
        handler._send(200 if ok else 404, {"ok": ok})
        return True

    m_rt = re.fullmatch(r"^/v1/fleet-deployer/runtime/([^/]+)$", path)
    if m_rt and verb == "GET":
        if not _require(handler, auth.DEPLOY_READ):
            return True
        handler._send(200, {"ok": True, **read_runtime(data_dir, m_rt.group(1))})
        return True

    handler._send(404, {"ok": False, "error": "not_found"})
    return True
