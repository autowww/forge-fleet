"""Google login finish for Market Studio on the Granite Fleet origin."""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

LOGIN_ORIGIN = "https://login.forgedc.net"
PUBLIC_ORIGIN = "https://granite.forgedc.net"
MARKET_UPSTREAM = os.environ.get("FORGE_MARKET_STUDIO_UPSTREAM", "http://127.0.0.1:19792").rstrip("/")


def _market_session_url() -> str:
    """POST target for issuing a Google user API token after OIDC redeem."""
    # Finish runs on the Fleet host with the gateway machine token; direct upstream avoids
    # looping through the app-gateway (caller auth + inject rules).
    if os.environ.get("FORGE_MARKET_SESSION_VIA_GATEWAY", "").strip().lower() in ("1", "true", "yes"):
        fleet_port = str(os.environ.get("FLEET_LOCAL_PORT") or "18766").strip() or "18766"
        return f"http://127.0.0.1:{fleet_port}/v1/app-gateways/market-studio/api/auth/session"
    return f"{MARKET_UPSTREAM}/api/auth/session"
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


def market_gateway_proxy_auth(
    *,
    fleet_bearer_matched: bool,
    headers: Any,
    fleet_expected: str,
) -> tuple[bool, bool]:
    """Return ``(forward_client_auth, inject_upstream_bearer)`` for market-studio relay.

    Thin-client Studio sends the Google user session in ``Authorization`` only
    (``localStorage`` on loopback). Replacing any bearer that is not the Fleet
    admin token with the gateway machine token breaks pipeline APIs when Granite
  runs with ``FORGE_MARKET_GOOGLE_LOGIN``.
    """
    if fleet_bearer_matched:
        return False, True
    if not market_user_credential(headers):
        return False, False
    inbound = bearer_value(headers)
    has_user_cookie = bool(cookie_value(headers, COOKIE_TOKEN))
    fleet_exp = str(fleet_expected or "").strip()
    # Workstation bootstrap may send the Fleet admin bearer without a user cookie — inject upstream machine auth.
    if inbound and not has_user_cookie and fleet_exp and inbound == fleet_exp:
        return False, True
    return True, False


def start_redirect(nonce: str) -> tuple[int, dict[str, str], bytes]:
    finish = f"{PUBLIC_ORIGIN}/_forge_auth/finish?{urllib.parse.urlencode({'nonce': nonce})}"
    return_to = urllib.parse.quote(finish, safe="")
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
        _market_session_url(),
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
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", errors="replace")[:240]
        except OSError:
            detail = ""
        return {
            "ok": False,
            "error": "market_session_failed",
            "http_status": exc.code,
            "detail": detail,
        }
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError):
        return {"ok": False, "error": "market_session_failed"}
    return payload if isinstance(payload, dict) else {"ok": False, "error": "market_session_failed"}


_HANDOFF_TTL_SEC = 300


def _handoff_path(data_dir: Path) -> Path:
    return data_dir / "etc" / "market-login-handoff.json"


def store_login_handoff(data_dir: Path, nonce: str, issued: dict[str, str]) -> None:
    """One-time laptop pickup when market-app pending file did not get the nonce."""
    cleaned = (nonce or "").strip()
    token = str(issued.get("token") or "").strip()
    if not cleaned or not token:
        return
    path = _handoff_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    now = time.time()
    payload: dict[str, Any] = {}
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                payload = loaded
        except (OSError, json.JSONDecodeError):
            payload = {}
    payload = {key: row for key, row in payload.items() if float((row or {}).get("exp") or 0) > now}
    payload[cleaned] = {
        "exp": now + _HANDOFF_TTL_SEC,
        "token": token,
        "email": str(issued.get("email") or ""),
        "role": str(issued.get("role") or "reader"),
    }
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload), encoding="utf-8")
    tmp.replace(path)
    try:
        path.chmod(0o600)
    except OSError:
        pass


def take_login_handoff(data_dir: Path, nonce: str) -> dict[str, Any] | None:
    cleaned = (nonce or "").strip()
    if not cleaned:
        return None
    path = _handoff_path(data_dir)
    if not path.is_file():
        return None
    now = time.time()
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    row = payload.get(cleaned)
    if not isinstance(row, dict) or float(row.get("exp") or 0) < now:
        return None
    token = str(row.get("token") or "").strip()
    if not token:
        return None
    payload.pop(cleaned, None)
    path.write_text(json.dumps(payload), encoding="utf-8")
    return {
        "ok": True,
        "pending": False,
        "token": token,
        "email": str(row.get("email") or ""),
        "role": str(row.get("role") or "reader"),
    }


def login_handoff_http(data_dir: Path, nonce: str) -> tuple[int, dict[str, str], bytes]:
    row = take_login_handoff(data_dir, nonce)
    if row is None:
        return 404, {"Content-Type": "application/json"}, b'{"ok":false,"error":"login_expired"}\n'
    return 200, {"Content-Type": "application/json"}, (json.dumps(row) + "\n").encode("utf-8")


def finish_login(
    ticket: str,
    headers: Any,
    machine_token: str,
    *,
    nonce: str = "",
    data_dir: Path | None = None,
) -> tuple[int, dict[str, str], bytes]:
    if not ticket:
        return 400, {"Content-Type": "application/json"}, b'{"ok":false,"error":"missing_ticket"}\n'
    redeemed = _redeem(ticket)
    email = str(redeemed.get("email") or "").strip().lower()
    if not redeemed.get("ok") or "@" not in email:
        return 401, {"Content-Type": "application/json"}, b'{"ok":false,"error":"ticket_rejected"}\n'
    if not machine_token:
        detail = (
            "Market Studio gateway has no machine API token (upstream_bearer). "
            "On Granite run register-market-studio-env-gateway.sh or "
            "PUT /v1/app-gateways/market-studio with compose_root + app_bearer_env."
        )
        return (
            503,
            {"Content-Type": "text/html; charset=utf-8"},
            (
                "<!DOCTYPE html><html><body style='font-family:system-ui;padding:1.5rem;max-width:40rem'>"
                "<h1>Sign-in blocked</h1>"
                f"<p>{detail}</p>"
                "</body></html>"
            ).encode("utf-8"),
        )
    nonce = (nonce or "").strip() or cookie_value(headers, COOKIE_NONCE)
    issued = _issue_market_session(email, nonce, machine_token)
    token = str(issued.get("token") or "")
    if not issued.get("ok") or not token:
        hint = str(issued.get("detail") or issued.get("error") or "market_session_failed")[:400]
        status = int(issued.get("http_status") or 0)
        if status == 401:
            hint = (
                "Market rejected the gateway machine token (401). "
                "Re-register the app gateway with the same compose_root as container-services "
                "and recreate market-app so FORGE_MARKET_STUDIO_API_TOKEN matches. "
                f"{hint}"
            )
        if status == 404 and "Error code: 404" in hint:
            hint = (
                "Market Studio on Granite is too old to expose POST /api/auth/session (404). "
                "Roll out a current forge-market build (Google sign-in session API). "
            )
        # HTTP 502 makes Cloudflare show a generic Bad Gateway page; use 503 + HTML for browser finish.
        html = (
            "<!DOCTYPE html><html><body style='font-family:system-ui;padding:1.5rem;max-width:40rem'>"
            "<h1>Sign-in could not finish</h1>"
            f"<p>{hint}</p>"
            "<p>Ask the operator to re-register the market-studio gateway and roll out market-app.</p>"
            "</body></html>"
        )
        return 503, {"Content-Type": "text/html; charset=utf-8"}, html.encode("utf-8")
    if nonce and data_dir is not None:
        store_login_handoff(data_dir, nonce, issued)
    # Laptop studio polls login/result; gateway root is API-only (studio_ui_not_hosted).
    location = "/_forge_auth/complete"
    if nonce:
        location = f"{location}?{urllib.parse.urlencode({'nonce': nonce})}"
    out = {
        "Location": location,
        "Set-Cookie": f"{COOKIE_TOKEN}={token}; Path=/; HttpOnly; Secure; SameSite=Lax; Max-Age=43200",
        "Content-Type": "text/plain; charset=utf-8",
    }
    return 302, out, b"signed-in"


def sign_in_complete_page(nonce: str = "") -> tuple[int, dict[str, str], bytes]:
    """Tell browser / Electron login windows to return to the local Market Studio shell."""
    nonce_js = json.dumps((nonce or "").strip())
    html = (
        "<!DOCTYPE html><html lang=\"en\"><head><meta charset=\"utf-8\"/>"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\"/>"
        "<title>Market Studio — signed in</title>"
        "<style>body{font-family:system-ui,sans-serif;max-width:32rem;margin:3rem auto;padding:0 1.25rem;"
        "line-height:1.5;color:#1f2328}h1{font-size:1.35rem}</style></head><body>"
        "<h1>Signed in to Market Studio</h1>"
        "<p>Google sign-in finished on Forge Fleet. Your Market Studio app on this computer "
        "should continue automatically in a few seconds.</p>"
        "<p>If you opened sign-in in a separate browser tab, you can <strong>close this tab</strong> "
        "and switch back to Market Studio.</p>"
        "<p style=\"opacity:.75;font-size:.92rem\">This page only confirms sign-in. "
        "The studio UI runs locally (for example <code>http://127.0.0.1:9792</code>), not on this gateway URL.</p>"
        "<script>(function(){"
        f"var nonce={nonce_js};"
        "var msg={type:'forge-market-login-finished',nonce:nonce};"
        "if(window.opener&&!window.opener.closed){try{window.opener.postMessage(msg,'*');}catch(e){}}"
        "try{window.close();}catch(e){}"
        "})();</script>"
        "</body></html>"
    )
    return 200, {"Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store"}, html.encode("utf-8")
