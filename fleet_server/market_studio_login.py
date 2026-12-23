"""Google login finish for Market Studio on the Granite Fleet origin."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

LOGIN_ORIGIN = "https://login.forgedc.net"
PUBLIC_ORIGIN = "https://granite.forgedc.net"
MARKET_UPSTREAM = os.environ.get("FORGE_MARKET_STUDIO_UPSTREAM", "http://127.0.0.1:19792").rstrip("/")
COOKIE_TOKEN = "fms_user_token"
COOKIE_NONCE = "fms_login_nonce"


def is_market_gateway_path(path: str) -> bool:
    bare = path.split("?", 1)[0]
    if bare in {"/v1/app-gateways/market-studio", "/v1/app-gateways/market-studio/"}:
        return True
    return bare.startswith("/v1/app-gateways/market-studio/")


def is_market_gateway_admin_path(path: str, method: str) -> bool:
    bare = path.split("?", 1)[0]
    if bare == "/v1/app-gateways/market-studio" and method.upper() in {"PUT", "DELETE"}:
        return True
    if bare == "/v1/app-gateways/market-studio/edge-cache":
        return True
    return False


def cookie_value(headers: Any, name: str) -> str:
    raw = str(headers.get("Cookie") or headers.get("cookie") or "")
    for part in raw.split(";"):
        key, _, value = part.strip().partition("=")
        if key == name:
            return value.strip()
    return ""


def bearer_value(headers: Any) -> str:
    auth = str(headers.get("Authorization") or headers.get("authorization") or "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return ""


def fleet_bearer_matches(headers: Any, expected: str) -> bool:
    got = bearer_value(headers)
    want = (expected or "").strip()
    return bool(got and want and got == want)


def market_user_credential(headers: Any) -> str:
    return bearer_value(headers) or cookie_value(headers, COOKIE_TOKEN)


def start_redirect(nonce: str) -> tuple[int, dict[str, str], bytes]:
    return_to = urllib.parse.quote(PUBLIC_ORIGIN, safe="")
    location = f"{LOGIN_ORIGIN}/api/auth/oidc/start?return_to={return_to}"
    headers = {
        "Location": location,
        "Set-Cookie": f"{COOKIE_NONCE}={nonce}; Path=/; HttpOnly; Secure; SameSite=Lax; Max-Age=300",
        "Content-Type": "text/plain; charset=utf-8",
    }
    return 302, headers, b"redirect"


def _redeem(ticket: str) -> dict[str, Any]:
    body = json.dumps({"ticket": ticket}).encode("utf-8")
    request = urllib.request.Request(
        f"{LOGIN_ORIGIN}/gateway/auth/redeem",
        data=body,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as resp:
            payload = json.loads(resp.read().decode("utf-8") or "{}")
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, json.JSONDecodeError):
        return {"ok": False, "error": "redeem_failed"}
    return payload if isinstance(payload, dict) else {"ok": False, "error": "redeem_failed"}


def _issue_market_session(email: str, nonce: str, machine_token: str) -> dict[str, Any]:
    body = json.dumps({"email": email, "nonce": nonce}).encode("utf-8")
    request = urllib.request.Request(
        f"{MARKET_UPSTREAM}/api/auth/session",
        data=body,
        headers={
            "Authorization": f"Bearer {machine_token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as resp:
            payload = json.loads(resp.read().decode("utf-8") or "{}")
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, json.JSONDecodeError):
        return {"ok": False, "error": "market_session_failed"}
    return payload if isinstance(payload, dict) else {"ok": False, "error": "market_session_failed"}


def finish_login(ticket: str, headers: Any, machine_token: str) -> tuple[int, dict[str, str], bytes]:
    if not ticket:
        return 400, {"Content-Type": "application/json"}, b'{"ok":false,"error":"missing_ticket"}\n'
    redeemed = _redeem(ticket)
    email = str(redeemed.get("email") or "").strip().lower()
    if not redeemed.get("ok") or "@" not in email:
        return 401, {"Content-Type": "application/json"}, b'{"ok":false,"error":"ticket_rejected"}\n'
    if not machine_token:
        return 503, {"Content-Type": "application/json"}, b'{"ok":false,"error":"market_token_missing"}\n'
    nonce = cookie_value(headers, COOKIE_NONCE)
    issued = _issue_market_session(email, nonce, machine_token)
    token = str(issued.get("token") or "")
    if not issued.get("ok") or not token:
        return 502, {"Content-Type": "application/json"}, b'{"ok":false,"error":"market_session_failed"}\n'
    out = {
        "Location": "/v1/app-gateways/market-studio/",
        "Set-Cookie": f"{COOKIE_TOKEN}={token}; Path=/; HttpOnly; Secure; SameSite=Lax; Max-Age=43200",
        "Content-Type": "text/plain; charset=utf-8",
    }
    return 302, out, b"signed-in"
