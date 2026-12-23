"""Browser login for Fleet admin via login.forgedc.net.

Market Studio keeps its own cookies and finish path. This module only covers
the Fleet admin page, the admin session cookie, and single-use step-up
challenges for unlink, stop, and cleanup.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import time
import urllib.parse
from pathlib import Path
from typing import Any

from fleet_server.market_studio_login import LOGIN_ORIGIN, _redeem, cookie_value

ALLOWED_EMAIL = "info@autowww.org"
COOKIE_SESSION = "ffa_admin_session"
COOKIE_LOGIN_NONCE = "ffa_login_nonce"
COOKIE_STEP_NONCE = "ffa_step_nonce"
SESSION_TTL_S = 12 * 3600
CHALLENGE_TTL_S = 300
_PUBLIC_HOSTS = frozenset({"granite.forgedc.net", "mercury.forgedc.net"})
_ACTIONS = frozenset({"unlink_peer", "stop_service", "cleanup"})


def _store_path(data_dir: Path) -> Path:
    return data_dir / "etc" / "fleet-admin-sessions.json"


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _load(data_dir: Path) -> dict[str, Any]:
    path = _store_path(data_dir)
    if not path.is_file():
        return {"sessions": {}, "challenges": {}}
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"sessions": {}, "challenges": {}}
    if not isinstance(doc, dict):
        return {"sessions": {}, "challenges": {}}
    sessions = doc.get("sessions") if isinstance(doc.get("sessions"), dict) else {}
    challenges = doc.get("challenges") if isinstance(doc.get("challenges"), dict) else {}
    return {"sessions": sessions, "challenges": challenges}


def _save(data_dir: Path, doc: dict[str, Any]) -> None:
    path = _store_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass


def _prune(doc: dict[str, Any], now: float) -> None:
    sessions = {
        key: row
        for key, row in doc["sessions"].items()
        if isinstance(row, dict) and float(row.get("exp") or 0) > now
    }
    challenges = {
        key: row
        for key, row in doc["challenges"].items()
        if isinstance(row, dict) and float(row.get("exp") or 0) > now and not row.get("used")
    }
    doc["sessions"] = sessions
    doc["challenges"] = challenges


def request_host(headers: Any) -> str:
    raw = str(headers.get("Host") or headers.get("host") or "").strip().lower()
    return raw.split(":", 1)[0]


def public_origin(headers: Any) -> str:
    host = request_host(headers)
    if host in _PUBLIC_HOSTS:
        return f"https://{host}"
    return ""


def requires_browser_login(headers: Any) -> bool:
    return request_host(headers) in _PUBLIC_HOSTS


def _cookie(name: str, value: str, *, max_age: int, secure: bool) -> str:
    parts = [f"{name}={value}", "Path=/", "HttpOnly", "SameSite=Lax", f"Max-Age={max_age}"]
    if secure:
        parts.append("Secure")
    return "; ".join(parts)


def _clear_cookie(name: str, *, secure: bool) -> str:
    return _cookie(name, "", max_age=0, secure=secure)


def start_login(headers: Any) -> tuple[int, list[tuple[str, str]], bytes]:
    origin = public_origin(headers)
    if not origin:
        return 400, [("Content-Type", "application/json")], b'{"ok":false,"error":"unknown_admin_host"}\n'
    nonce = secrets.token_urlsafe(24)
    location = f"{LOGIN_ORIGIN}/api/auth/oidc/start?return_to={urllib.parse.quote(origin, safe='')}"
    secure = True
    out = [
        ("Location", location),
        ("Set-Cookie", _cookie(COOKIE_LOGIN_NONCE, nonce, max_age=300, secure=secure)),
        ("Content-Type", "text/plain; charset=utf-8"),
    ]
    return 302, out, b"redirect"


def session_email(data_dir: Path, headers: Any, *, now: float | None = None) -> str:
    token = cookie_value(headers, COOKIE_SESSION)
    if not token:
        return ""
    moment = time.time() if now is None else now
    doc = _load(data_dir)
    row = doc["sessions"].get(_hash_token(token))
    if not isinstance(row, dict):
        return ""
    if float(row.get("exp") or 0) <= moment:
        return ""
    email = str(row.get("email") or "").strip().lower()
    if email != ALLOWED_EMAIL:
        return ""
    return email


def finish_admin_login(
    data_dir: Path, ticket: str, headers: Any, *, now: float | None = None
) -> tuple[int, list[tuple[str, str]], bytes]:
    if not ticket:
        return 400, [("Content-Type", "application/json")], b'{"ok":false,"error":"missing_ticket"}\n'
    if not cookie_value(headers, COOKIE_LOGIN_NONCE):
        return 401, [("Content-Type", "application/json")], b'{"ok":false,"error":"login_nonce_missing"}\n'
    redeemed = _redeem(ticket)
    email = str(redeemed.get("email") or "").strip().lower()
    if not redeemed.get("ok") or email != ALLOWED_EMAIL:
        return 403, [("Content-Type", "application/json")], b'{"ok":false,"error":"email_not_allowed"}\n'
    moment = time.time() if now is None else now
    token = secrets.token_urlsafe(32)
    doc = _load(data_dir)
    _prune(doc, moment)
    doc["sessions"][_hash_token(token)] = {"email": email, "exp": moment + SESSION_TTL_S}
    _save(data_dir, doc)
    secure = True
    out = [
        ("Location", "/admin/"),
        ("Set-Cookie", _cookie(COOKIE_SESSION, token, max_age=SESSION_TTL_S, secure=secure)),
        ("Set-Cookie", _clear_cookie(COOKIE_LOGIN_NONCE, secure=secure)),
        ("Content-Type", "text/plain; charset=utf-8"),
    ]
    return 302, out, b"signed-in"


def create_challenge(
    data_dir: Path,
    headers: Any,
    body: dict[str, Any],
    *,
    now: float | None = None,
) -> tuple[int, dict[str, Any], list[tuple[str, str]]]:
    email = session_email(data_dir, headers, now=now)
    if not email:
        return 401, {"ok": False, "error": "admin_login_required"}, []
    action = str(body.get("action") or "").strip()
    if action not in _ACTIONS:
        return 400, {"ok": False, "error": "unknown_action"}, []
    confirm = str(body.get("confirm") or "").strip()
    payload = _challenge_payload(action, body, confirm)
    if payload is None:
        return 400, {"ok": False, "error": "confirmation_required"}, []
    origin = public_origin(headers)
    if not origin:
        return 400, {"ok": False, "error": "unknown_admin_host"}, []
    moment = time.time() if now is None else now
    challenge_id = secrets.token_urlsafe(18)
    nonce = secrets.token_urlsafe(24)
    doc = _load(data_dir)
    _prune(doc, moment)
    doc["challenges"][challenge_id] = {
        "action": action,
        "payload": payload,
        "nonce_hash": _hash_token(nonce),
        "email": email,
        "exp": moment + CHALLENGE_TTL_S,
        "used": False,
    }
    _save(data_dir, doc)
    location = f"{LOGIN_ORIGIN}/api/auth/oidc/start?return_to={urllib.parse.quote(origin, safe='')}"
    cookies = [("Set-Cookie", _cookie(COOKIE_STEP_NONCE, f"{challenge_id}.{nonce}", max_age=300, secure=True))]
    return 200, {"ok": True, "login_url": location, "challenge_id": challenge_id}, cookies


def _challenge_payload(action: str, body: dict[str, Any], confirm: str) -> dict[str, Any] | None:
    if action == "unlink_peer":
        peer_id = str(body.get("peer_id") or "").strip()
        if not peer_id or confirm != peer_id:
            return None
        return {"peer_id": peer_id}
    if action == "stop_service":
        service_id = str(body.get("service_id") or "").strip()
        scope = str(body.get("scope") or "local").strip() or "local"
        peer_id = str(body.get("peer_id") or "").strip()
        if not service_id or confirm != service_id:
            return None
        if scope == "peer" and not peer_id:
            return None
        return {"service_id": service_id, "scope": scope, "peer_id": peer_id}
    if action == "cleanup":
        targets = body.get("targets")
        if not isinstance(targets, dict) or not targets:
            return None
        scope = str(body.get("scope") or "local").strip() or "local"
        peer_id = str(body.get("peer_id") or "").strip()
        host_key = peer_id or "local"
        if confirm != host_key:
            return None
        if scope == "peer" and not peer_id:
            return None
        return {"scope": scope, "peer_id": peer_id, "targets": targets, "dry_run": False}
    return None


def consume_challenge(
    data_dir: Path, headers: Any, *, now: float | None = None
) -> tuple[dict[str, Any] | None, str]:
    raw = cookie_value(headers, COOKIE_STEP_NONCE)
    if "." not in raw:
        return None, "step_nonce_missing"
    challenge_id, nonce = raw.split(".", 1)
    moment = time.time() if now is None else now
    doc = _load(data_dir)
    row = doc["challenges"].get(challenge_id)
    if not isinstance(row, dict):
        return None, "challenge_missing"
    if row.get("used") or float(row.get("exp") or 0) <= moment:
        return None, "challenge_expired"
    if not hmac.compare_digest(str(row.get("nonce_hash") or ""), _hash_token(nonce)):
        return None, "challenge_mismatch"
    row["used"] = True
    doc["challenges"][challenge_id] = row
    _save(data_dir, doc)
    return row, ""


def finish_step_up(
    data_dir: Path,
    db_path: Path,
    ticket: str,
    headers: Any,
    *,
    now: float | None = None,
) -> tuple[int, list[tuple[str, str]], bytes]:
    secure = True
    clear = [("Set-Cookie", _clear_cookie(COOKIE_STEP_NONCE, secure=secure))]
    if not ticket:
        return 400, clear + [("Content-Type", "application/json")], b'{"ok":false,"error":"missing_ticket"}\n'
    redeemed = _redeem(ticket)
    email = str(redeemed.get("email") or "").strip().lower()
    if not redeemed.get("ok") or email != ALLOWED_EMAIL:
        return 403, clear + [("Content-Type", "application/json")], b'{"ok":false,"error":"email_not_allowed"}\n'
    row, err = consume_challenge(data_dir, headers, now=now)
    if row is None:
        body = json.dumps({"ok": False, "error": err or "challenge_missing"}).encode("utf-8") + b"\n"
        return 401, clear + [("Content-Type", "application/json")], body
    if str(row.get("email") or "") != email:
        return 403, clear + [("Content-Type", "application/json")], b'{"ok":false,"error":"email_mismatch"}\n'
    result = execute_challenge(data_dir, db_path, row)
    ok = bool(result.get("ok"))
    location = "/admin/?cluster_action=" + ("ok" if ok else "failed")
    out = clear + [
        ("Location", location),
        ("Content-Type", "text/plain; charset=utf-8"),
    ]
    return 302, out, b"step-up-complete" if ok else b"step-up-failed"


def execute_challenge(data_dir: Path, db_path: Path, row: dict[str, Any]) -> dict[str, Any]:
    from fleet_server import cleanup as fleet_cleanup
    from fleet_server import container_layout, managed_compose_service, remote_peers

    action = str(row.get("action") or "")
    payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
    if action == "unlink_peer":
        return remote_peers.delete_peer(data_dir, str(payload.get("peer_id") or ""))
    if action == "stop_service":
        sid = str(payload.get("service_id") or "")
        if str(payload.get("scope") or "") == "peer":
            code, raw, _ctype = remote_peers.proxy_json(
                data_dir,
                str(payload.get("peer_id") or ""),
                f"/v1/container-services/{sid}/stop",
                method="POST",
                body=b"{}",
            )
            try:
                doc = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                doc = {"ok": False, "error": "peer_stop_failed"}
            if not isinstance(doc, dict):
                doc = {"ok": False, "error": "peer_stop_failed"}
            doc["http_status"] = code
            doc["ok"] = bool(doc.get("ok")) and 200 <= code < 300
            return doc
        rec = container_layout.read_service(data_dir, sid)
        if rec is None:
            return {"ok": False, "error": "not_found"}
        return managed_compose_service.stop_for_record(rec)
    if action == "cleanup":
        body = {"dry_run": False, "targets": payload.get("targets") or {}}
        if str(payload.get("scope") or "") == "peer":
            raw_body = json.dumps(body).encode("utf-8")
            code, raw, _ctype = remote_peers.proxy_json(
                data_dir,
                str(payload.get("peer_id") or ""),
                "/v1/admin/cleanup",
                method="POST",
                body=raw_body,
            )
            try:
                doc = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                doc = {"ok": False, "error": "peer_cleanup_failed"}
            if not isinstance(doc, dict):
                doc = {"ok": False, "error": "peer_cleanup_failed"}
            doc["http_status"] = code
            return doc
        return fleet_cleanup.run_cleanup(data_dir, db_path, body)
    return {"ok": False, "error": "unknown_action"}


def finish_kind(headers: Any) -> str:
    if cookie_value(headers, COOKIE_STEP_NONCE):
        return "step"
    if cookie_value(headers, COOKIE_LOGIN_NONCE):
        return "admin"
    return "market"
