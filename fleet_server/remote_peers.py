"""Remote Fleet peer registry and HTTP proxy (stdlib only)."""

from __future__ import annotations

import json
import re
import ssl
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

_PEER_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
_PROXY_TIMEOUT_S = 30.0
_PROXY_SLOW_TIMEOUT_S = 120.0


def peers_file(data_dir: Path) -> Path:
    return data_dir / "etc" / "remote-peers.json"


def _normalize_base(url: str) -> str:
    u = (url or "").strip().rstrip("/")
    if u.endswith("/v1"):
        u = u[:-3]
    return u


def _load_doc(data_dir: Path) -> dict[str, Any]:
    path = peers_file(data_dir)
    if not path.is_file():
        return {"peers": []}
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"peers": []}
    if not isinstance(doc, dict):
        return {"peers": []}
    peers = doc.get("peers")
    if not isinstance(peers, list):
        peers = []
    return {"peers": [p for p in peers if isinstance(p, dict)]}


def _save_doc(data_dir: Path, doc: dict[str, Any]) -> None:
    path = peers_file(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass


def _public_row(peer: dict[str, Any], data_dir: Path | None = None) -> dict[str, Any]:
    row = {
        "id": str(peer.get("id") or ""),
        "label": str(peer.get("label") or peer.get("id") or ""),
        "base_url": str(peer.get("base_url") or ""),
        "public_url": str(peer.get("base_url") or ""),
        "local_url": str(peer.get("local_url") or ""),
        "bearer_configured": bool(str(peer.get("bearer_token") or "").strip()),
        "updated_at": peer.get("updated_at"),
    }
    if data_dir is not None:
        from fleet_server import route_table

        row.update(route_table.peer_view(data_dir, peer))
    return row


def list_peers(data_dir: Path) -> dict[str, Any]:
    doc = _load_doc(data_dir)
    return {"ok": True, "peers": [_public_row(p, data_dir) for p in doc.get("peers", [])]}


def get_peer(data_dir: Path, peer_id: str) -> dict[str, Any] | None:
    for p in _load_doc(data_dir).get("peers", []):
        if str(p.get("id") or "") == peer_id:
            return p
    return None


def upsert_peer(
    data_dir: Path,
    peer_id: str,
    *,
    label: str,
    base_url: str,
    bearer_token: str,
    local_url: str | None = None,
) -> dict[str, Any]:
    pid = (peer_id or "").strip().lower()
    if not _PEER_ID_RE.match(pid):
        return {"ok": False, "error": "invalid_peer_id"}
    base = _normalize_base(base_url)
    if not base.startswith("http://") and not base.startswith("https://"):
        return {"ok": False, "error": "invalid_base_url"}
    import time

    doc = _load_doc(data_dir)
    peers: list[dict[str, Any]] = list(doc.get("peers", []))
    existing = next((p for p in peers if str(p.get("id") or "") == pid), None)
    token = (bearer_token or "").strip()
    if not token:
        if existing and str(existing.get("bearer_token") or "").strip():
            token = str(existing.get("bearer_token") or "").strip()
        else:
            return {"ok": False, "error": "bearer_token_required"}
    if local_url is None:
        local = _normalize_base(str((existing or {}).get("local_url") or ""))
    else:
        local = _normalize_base(local_url)
        if local and not local.startswith("http://") and not local.startswith("https://"):
            return {"ok": False, "error": "invalid_local_url"}
    row = {
        "id": pid,
        "label": (label or pid).strip() or pid,
        "base_url": base,
        "local_url": local,
        "bearer_token": token,
        "updated_at": time.time(),
    }
    replaced = False
    for i, p in enumerate(peers):
        if str(p.get("id") or "") == pid:
            peers[i] = row
            replaced = True
            break
    if not replaced:
        peers.append(row)
    _save_doc(data_dir, {"peers": peers})
    return {"ok": True, "peer": _public_row(row, data_dir), "created": not replaced}


def delete_peer(data_dir: Path, peer_id: str) -> dict[str, Any]:
    doc = _load_doc(data_dir)
    peers = [p for p in doc.get("peers", []) if str(p.get("id") or "") != peer_id]
    if len(peers) == len(doc.get("peers", [])):
        return {"ok": False, "error": "not_found"}
    _save_doc(data_dir, {"peers": peers})
    return {"ok": True, "id": peer_id}


def _request_base(
    base: str,
    token: str,
    path: str,
    *,
    query: str = "",
    method: str = "GET",
    body: bytes | None = None,
    timeout_s: float | None = None,
) -> tuple[int, bytes, str, bool]:
    """Return status, body, content-type, and whether the failure was transport-only."""
    url = f"{base}{path}"
    if query:
        url = f"{url}?{query.lstrip('?')}"
    headers = {
        "Accept": "application/json",
        "Authorization": f"Bearer {token}",
    }
    if body is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(
        url,
        data=body,
        headers=headers,
        method=method.upper(),
    )
    ctx = ssl.create_default_context()
    timeout = timeout_s if timeout_s is not None else _PROXY_TIMEOUT_S
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            raw = resp.read()
            ctype = str(resp.headers.get("Content-Type") or "application/json")
            return int(resp.status), raw, ctype, False
    except urllib.error.HTTPError as exc:
        raw = exc.read() if exc.fp else b""
        ctype = str(exc.headers.get("Content-Type") or "application/json") if exc.headers else "application/json"
        return int(exc.code), raw, ctype, False
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        err = json.dumps({"ok": False, "error": "upstream_unreachable", "detail": str(exc)[:500]}).encode("utf-8")
        return 502, err, "application/json", True


def _request_peer(
    peer: dict[str, Any],
    path: str,
    *,
    query: str = "",
    method: str = "GET",
    body: bytes | None = None,
    timeout_s: float | None = None,
    data_dir: Path | None = None,
) -> tuple[int, bytes, str]:
    token = str(peer.get("bearer_token") or "").strip()
    public = _normalize_base(str(peer.get("base_url") or ""))
    if data_dir is None:
        code, raw, ctype, _transport = _request_base(
            public, token, path, query=query, method=method, body=body, timeout_s=timeout_s
        )
        return code, raw, ctype

    from fleet_server import route_table

    choice = route_table.choose_origin(data_dir, peer)
    target = _normalize_base(str(choice.get("url") or ""))
    if choice.get("path") == "public" and not target:
        target = public
    pid = str(peer.get("id") or "")
    if choice.get("path") == "local" and not target:
        err = json.dumps(
            {"ok": False, "error": "upstream_unreachable", "detail": "local_url_missing"}
        ).encode("utf-8")
        if pid:
            route_table.update_peer_state(
                data_dir,
                pid,
                active_path="local",
                local_ok=False,
                last_switch_reason="force_local_missing",
                last_local_error="local_url_missing",
            )
        return 502, err, "application/json"
    if choice.get("path") == "local" and choice.get("fallback"):
        timeout_local = float(choice.get("local_timeout_s") or 2.0)
        local_ok, local_err = route_table.probe_fleet_health(target, timeout_local)
        if not local_ok:
            route_table.mark_public_hold(data_dir, pid, local_err)
            code, raw, ctype, _ = _request_base(
                public, token, path, query=query, method=method, body=body, timeout_s=timeout_s
            )
            return code, raw, ctype
    code, raw, ctype, transport = _request_base(
        target, token, path, query=query, method=method, body=body, timeout_s=timeout_s
    )
    if choice.get("path") == "local" and not transport:
        route_table.mark_local_ok(data_dir, pid, reason=str(choice.get("reason") or "local_ok"))
        return code, raw, ctype
    if choice.get("path") == "local" and transport and choice.get("fallback"):
        detail = ""
        try:
            detail = str(json.loads(raw.decode("utf-8")).get("detail") or "")
        except (UnicodeDecodeError, json.JSONDecodeError, AttributeError):
            detail = "local_unreachable"
        route_table.mark_public_hold(data_dir, pid, detail)
        code, raw, ctype, _ = _request_base(
            public, token, path, query=query, method=method, body=body, timeout_s=timeout_s
        )
        return code, raw, ctype
    if choice.get("reason") == "force_public":
        route_table.mark_public_forced(data_dir, pid)
    elif choice.get("path") == "public" and pid:
        route_table.update_peer_state(data_dir, pid, active_path="public")
    return code, raw, ctype


def probe_peer(data_dir: Path, peer_id: str) -> dict[str, Any]:
    peer = get_peer(data_dir, peer_id)
    if peer is None:
        return {"ok": False, "error": "not_found"}
    code, body, _ctype = _request_peer(peer, "/v1/health", data_dir=data_dir)
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        payload = {"raw": body.decode("utf-8", errors="replace")[:500]}
    ok = 200 <= code < 300 and isinstance(payload, dict) and payload.get("ok") is True
    return {
        "ok": ok,
        "http_status": code,
        "health": payload if isinstance(payload, dict) else None,
        "peer_id": peer_id,
    }


def proxy_get(
    data_dir: Path,
    peer_id: str,
    upstream_path: str,
    *,
    query: str = "",
    timeout_s: float | None = None,
) -> tuple[int, bytes, str]:
    peer = get_peer(data_dir, peer_id)
    if peer is None:
        body = json.dumps({"ok": False, "error": "not_found"}).encode("utf-8")
        return 404, body, "application/json"
    return _request_peer(peer, upstream_path, query=query, timeout_s=timeout_s, data_dir=data_dir)


def proxy_json(
    data_dir: Path,
    peer_id: str,
    upstream_path: str,
    *,
    method: str,
    body: bytes | None = None,
    query: str = "",
    timeout_s: float | None = None,
) -> tuple[int, bytes, str]:
    peer = get_peer(data_dir, peer_id)
    if peer is None:
        raw = json.dumps({"ok": False, "error": "not_found"}).encode("utf-8")
        return 404, raw, "application/json"
    return _request_peer(
        peer,
        upstream_path,
        query=query,
        method=method,
        body=body,
        timeout_s=timeout_s,
        data_dir=data_dir,
    )
