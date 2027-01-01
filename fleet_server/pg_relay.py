"""Fleet-managed Postgres relay for Market Studio DEV.

Granite keeps DEV Postgres on loopback ``127.0.0.1:15433``. Mercury reaches it
through an authenticated WebSocket on the existing Fleet hostname (``/pg-relay``),
because Cloudflare carries HTTPS/WSS and not raw Postgres TCP.

The relay never binds Postgres to a public interface and never returns the
shared secret on status reads.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import socket
from pathlib import Path
from typing import Any

RELAY_PATH = "/pg-relay"
DEFAULT_PG_HOST = "127.0.0.1"
DEFAULT_PG_PORT = 15433
_STATE_NAME = "pg-relay.json"
_SECRET_NAME = "pg-relay.secret"


def _etc(data_dir: Path) -> Path:
    path = data_dir / "etc"
    path.mkdir(parents=True, exist_ok=True)
    return path


def state_path(data_dir: Path) -> Path:
    return _etc(data_dir) / _STATE_NAME


def secret_path(data_dir: Path) -> Path:
    return _etc(data_dir) / _SECRET_NAME


def pg_target() -> tuple[str, int]:
    host = str(os.environ.get("FORGE_MARKET_DEV_PG_RELAY_HOST") or DEFAULT_PG_HOST).strip() or DEFAULT_PG_HOST
    raw = str(os.environ.get("FORGE_MARKET_DEV_PG_RELAY_PORT") or DEFAULT_PG_PORT).strip()
    try:
        port = int(raw)
    except ValueError:
        port = DEFAULT_PG_PORT
    return host, port


def _read_state(data_dir: Path) -> dict[str, Any]:
    path = state_path(data_dir)
    if not path.is_file():
        return {"enabled": False}
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"enabled": False}
    return doc if isinstance(doc, dict) else {"enabled": False}


def _write_state(data_dir: Path, doc: dict[str, Any]) -> None:
    path = state_path(data_dir)
    path.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    path.chmod(0o600)


def _write_secret(data_dir: Path, secret: str) -> None:
    path = secret_path(data_dir)
    path.write_text(secret + "\n", encoding="utf-8")
    path.chmod(0o600)


def load_secret(data_dir: Path) -> str:
    path = secret_path(data_dir)
    if not path.is_file():
        return ""
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def fingerprint(secret: str) -> str:
    if not secret:
        return ""
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()[:8]


def ensure_secret(data_dir: Path) -> str:
    current = load_secret(data_dir)
    if current:
        return current
    secret = "fpr_" + secrets.token_urlsafe(32)
    _write_secret(data_dir, secret)
    return secret


def rotate_secret(data_dir: Path) -> str:
    secret = "fpr_" + secrets.token_urlsafe(32)
    _write_secret(data_dir, secret)
    return secret


def secret_matches(data_dir: Path, presented: str) -> bool:
    expected = load_secret(data_dir)
    got = str(presented or "").strip()
    if not expected or not got:
        return False
    return hmac.compare_digest(expected, got)


def presented_secret(headers: Any) -> str:
    # Public Granite Caddy injects the Fleet bearer into Authorization, so the
    # relay secret travels in X-Forge-Pg-Relay on the Cloudflare path.
    relay = str(headers.get("X-Forge-Pg-Relay") or headers.get("x-forge-pg-relay") or "").strip()
    if relay:
        return relay
    auth = str(headers.get("Authorization") or headers.get("authorization") or "").strip()
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return ""


def postgres_reachable(timeout_s: float = 1.5) -> bool:
    host, port = pg_target()
    try:
        with socket.create_connection((host, port), timeout=timeout_s):
            return True
    except OSError:
        return False


def is_enabled(data_dir: Path) -> bool:
    return bool(_read_state(data_dir).get("enabled"))


def status(data_dir: Path) -> dict[str, Any]:
    secret = load_secret(data_dir)
    host, port = pg_target()
    enabled = is_enabled(data_dir)
    return {
        "ok": True,
        "enabled": enabled,
        "path": RELAY_PATH,
        "postgres_host": host,
        "postgres_port": port,
        "postgres_reachable": postgres_reachable(),
        "secret_set": bool(secret),
        "secret_fingerprint": fingerprint(secret),
        "transport": "websocket",
        "note": "Cloudflare carries WSS on the Fleet hostname; Postgres stays loopback-only.",
    }


def start(data_dir: Path) -> dict[str, Any]:
    ensure_secret(data_dir)
    _write_state(data_dir, {"enabled": True})
    out = status(data_dir)
    out["started"] = True
    return out


def stop(data_dir: Path) -> dict[str, Any]:
    _write_state(data_dir, {"enabled": False})
    out = status(data_dir)
    out["stopped"] = True
    return out


def probe(data_dir: Path) -> dict[str, Any]:
    out = status(data_dir)
    out["probe"] = "ok" if out["enabled"] and out["postgres_reachable"] and out["secret_set"] else "fail"
    out["ok"] = out["probe"] == "ok"
    return out


def handle_admin(data_dir: Path, method: str, body: dict[str, Any] | None) -> tuple[int, dict[str, Any]]:
    if method == "GET":
        return 200, status(data_dir)
    action = str((body or {}).get("action") or "").strip().lower()
    if action == "start":
        return 200, start(data_dir)
    if action == "stop":
        return 200, stop(data_dir)
    if action == "probe":
        out = probe(data_dir)
        return (200 if out.get("ok") else 503), out
    if action == "rotate_secret":
        secret = rotate_secret(data_dir)
        out = status(data_dir)
        # Returned once so Mercury can store it. Status never echoes it.
        out["secret"] = secret
        out["rotated"] = True
        return 200, out
    return 400, {"ok": False, "error": "unknown_action", "allowed": ["start", "stop", "probe", "rotate_secret"]}
