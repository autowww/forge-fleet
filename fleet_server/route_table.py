"""Node-local software routing table for Fleet peer origins.

Operators store a public origin (`base_url` on the peer) and an optional
`local_url`. Auto mode prefers local when that origin answers Fleet health,
falls back to public on transport failure, and reprobes local on an interval.
No DNS, tunnel, or bind changes.
"""

from __future__ import annotations

import json
import ssl
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

_MODES = frozenset({"auto", "local", "public"})
_LOCK = threading.Lock()
_DEFAULTS: dict[str, Any] = {
    "mode": "auto",
    "probe_interval_s": 3600,
    "local_timeout_s": 2.0,
    "self": {"local_url": "", "public_url": ""},
}


def table_file(data_dir: Path) -> Path:
    return data_dir / "etc" / "route-table.json"


def state_file(data_dir: Path) -> Path:
    return data_dir / "etc" / "route-state.json"


def _normalize_url(url: str) -> str:
    u = (url or "").strip().rstrip("/")
    if u.endswith("/v1"):
        u = u[:-3]
    return u


def _valid_http_url(url: str) -> bool:
    return url.startswith("http://") or url.startswith("https://")


def _read_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return doc if isinstance(doc, dict) else {}


def _write_json(path: Path, doc: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass


def _merge_table(doc: dict[str, Any]) -> dict[str, Any]:
    out = json.loads(json.dumps(_DEFAULTS))
    mode = str(doc.get("mode") or out["mode"]).strip().lower()
    if mode in _MODES:
        out["mode"] = mode
    try:
        interval = int(doc.get("probe_interval_s", out["probe_interval_s"]))
        if 60 <= interval <= 86400:
            out["probe_interval_s"] = interval
    except (TypeError, ValueError):
        pass
    try:
        timeout = float(doc.get("local_timeout_s", out["local_timeout_s"]))
        if 0.2 <= timeout <= 30:
            out["local_timeout_s"] = timeout
    except (TypeError, ValueError):
        pass
    self_doc = doc.get("self") if isinstance(doc.get("self"), dict) else {}
    local = _normalize_url(str(self_doc.get("local_url") or ""))
    public = _normalize_url(str(self_doc.get("public_url") or ""))
    out["self"]["local_url"] = local if (not local or _valid_http_url(local)) else ""
    out["self"]["public_url"] = public if (not public or _valid_http_url(public)) else ""
    if "updated_at" in doc:
        out["updated_at"] = doc.get("updated_at")
    return out


def load_table(data_dir: Path) -> dict[str, Any]:
    with _LOCK:
        return _merge_table(_read_json(table_file(data_dir)))


def save_table(data_dir: Path, patch: dict[str, Any]) -> dict[str, Any]:
    with _LOCK:
        current = _merge_table(_read_json(table_file(data_dir)))
        if "mode" in patch:
            mode = str(patch.get("mode") or "").strip().lower()
            if mode not in _MODES:
                return {"ok": False, "error": "invalid_mode"}
            current["mode"] = mode
        if "probe_interval_s" in patch:
            try:
                interval = int(patch.get("probe_interval_s"))
            except (TypeError, ValueError):
                return {"ok": False, "error": "invalid_probe_interval"}
            if interval < 60 or interval > 86400:
                return {"ok": False, "error": "invalid_probe_interval"}
            current["probe_interval_s"] = interval
        if "local_timeout_s" in patch:
            try:
                timeout = float(patch.get("local_timeout_s"))
            except (TypeError, ValueError):
                return {"ok": False, "error": "invalid_local_timeout"}
            if timeout < 0.2 or timeout > 30:
                return {"ok": False, "error": "invalid_local_timeout"}
            current["local_timeout_s"] = timeout
        self_patch = patch.get("self") if isinstance(patch.get("self"), dict) else None
        if self_patch is not None:
            if "local_url" in self_patch:
                local = _normalize_url(str(self_patch.get("local_url") or ""))
                if local and not _valid_http_url(local):
                    return {"ok": False, "error": "invalid_self_local_url"}
                current["self"]["local_url"] = local
            if "public_url" in self_patch:
                public = _normalize_url(str(self_patch.get("public_url") or ""))
                if public and not _valid_http_url(public):
                    return {"ok": False, "error": "invalid_self_public_url"}
                current["self"]["public_url"] = public
        current["updated_at"] = time.time()
        stored = {
            "mode": current["mode"],
            "probe_interval_s": current["probe_interval_s"],
            "local_timeout_s": current["local_timeout_s"],
            "self": dict(current["self"]),
            "updated_at": current["updated_at"],
        }
        _write_json(table_file(data_dir), stored)
        return {"ok": True, "table": current}


def load_state(data_dir: Path) -> dict[str, Any]:
    with _LOCK:
        doc = _read_json(state_file(data_dir))
        peers = doc.get("peers")
        if not isinstance(peers, dict):
            peers = {}
        return {"peers": {str(k): v for k, v in peers.items() if isinstance(v, dict)}}


def _save_state(data_dir: Path, state: dict[str, Any]) -> None:
    with _LOCK:
        _write_json(state_file(data_dir), state)


def peer_state(data_dir: Path, peer_id: str) -> dict[str, Any]:
    row = load_state(data_dir)["peers"].get(peer_id) or {}
    return {
        "active_path": str(row.get("active_path") or ""),
        "local_ok": bool(row.get("local_ok")) if "local_ok" in row else None,
        "public_hold": bool(row.get("public_hold")),
        "last_local_probe_at": row.get("last_local_probe_at"),
        "last_switch_reason": str(row.get("last_switch_reason") or ""),
        "last_local_error": str(row.get("last_local_error") or ""),
    }


def update_peer_state(data_dir: Path, peer_id: str, **fields: Any) -> dict[str, Any]:
    state = load_state(data_dir)
    row = dict(state["peers"].get(peer_id) or {})
    row.update(fields)
    state["peers"][peer_id] = row
    _save_state(data_dir, state)
    return peer_state(data_dir, peer_id)


def peer_local_url(peer: dict[str, Any]) -> str:
    return _normalize_url(str(peer.get("local_url") or ""))


def peer_public_url(peer: dict[str, Any]) -> str:
    return _normalize_url(str(peer.get("base_url") or peer.get("public_url") or ""))


def probe_fleet_health(url: str, timeout_s: float) -> tuple[bool, str]:
    base = _normalize_url(url)
    if not base or not _valid_http_url(base):
        return False, "invalid_url"
    req = urllib.request.Request(f"{base}/v1/health", headers={"Accept": "application/json"})
    ctx = ssl.create_default_context()
    try:
        with urllib.request.urlopen(req, timeout=timeout_s, context=ctx) as resp:
            raw = resp.read()
            code = int(resp.status)
    except urllib.error.HTTPError as exc:
        return False, f"http_{exc.code}"
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        return False, str(exc)[:200]
    if not (200 <= code < 300):
        return False, f"http_{code}"
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return False, "health_not_json"
    if not isinstance(payload, dict) or payload.get("ok") is not True:
        return False, "health_not_ok"
    if str(payload.get("service") or "") != "forge-fleet":
        return False, "health_not_fleet"
    return True, ""


def choose_origin(data_dir: Path, peer: dict[str, Any]) -> dict[str, Any]:
    table = load_table(data_dir)
    mode = str(table.get("mode") or "auto")
    local = peer_local_url(peer)
    public = peer_public_url(peer)
    pid = str(peer.get("id") or "")
    st = peer_state(data_dir, pid) if pid else {}
    if mode == "local":
        return {
            "mode": mode,
            "path": "local",
            "url": local,
            "fallback": False,
            "reason": "force_local" if local else "force_local_missing",
        }
    if mode == "public" or not local:
        return {
            "mode": mode,
            "path": "public",
            "url": public,
            "fallback": False,
            "reason": "force_public" if mode == "public" else "no_local_url",
        }
    if st.get("public_hold"):
        return {
            "mode": mode,
            "path": "public",
            "url": public,
            "fallback": False,
            "reason": "public_hold",
        }
    return {
        "mode": mode,
        "path": "local",
        "url": local,
        "fallback": True,
        "public_url": public,
        "reason": "auto_local",
        "local_timeout_s": float(table.get("local_timeout_s") or 2.0),
    }


def mark_local_ok(data_dir: Path, peer_id: str, reason: str = "local_ok") -> None:
    if not peer_id:
        return
    update_peer_state(
        data_dir,
        peer_id,
        active_path="local",
        local_ok=True,
        public_hold=False,
        last_local_probe_at=time.time(),
        last_switch_reason=reason,
        last_local_error="",
    )


def mark_public_hold(data_dir: Path, peer_id: str, error: str) -> None:
    if not peer_id:
        return
    update_peer_state(
        data_dir,
        peer_id,
        active_path="public",
        local_ok=False,
        public_hold=True,
        last_local_probe_at=time.time(),
        last_switch_reason="local_unreachable",
        last_local_error=str(error)[:200],
    )


def mark_public_forced(data_dir: Path, peer_id: str) -> None:
    if not peer_id:
        return
    update_peer_state(
        data_dir,
        peer_id,
        active_path="public",
        last_switch_reason="force_public",
    )


def reprobe_local_peers(data_dir: Path, peers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    table = load_table(data_dir)
    timeout = float(table.get("local_timeout_s") or 2.0)
    mode = str(table.get("mode") or "auto")
    results: list[dict[str, Any]] = []
    for peer in peers:
        pid = str(peer.get("id") or "")
        local = peer_local_url(peer)
        if not pid or not local:
            continue
        ok, err = probe_fleet_health(local, timeout)
        row: dict[str, Any] = {"peer_id": pid, "local_ok": ok, "error": err or None}
        if ok:
            if mode == "auto":
                mark_local_ok(data_dir, pid, reason="hourly_local_probe")
            else:
                update_peer_state(
                    data_dir,
                    pid,
                    local_ok=True,
                    last_local_probe_at=time.time(),
                    last_local_error="",
                )
        else:
            fields: dict[str, Any] = {
                "local_ok": False,
                "last_local_probe_at": time.time(),
                "last_local_error": err,
            }
            if mode == "auto":
                fields["public_hold"] = True
                fields["active_path"] = "public"
                fields["last_switch_reason"] = "hourly_local_probe_failed"
            update_peer_state(data_dir, pid, **fields)
        results.append(row)
    return results


def peer_view(data_dir: Path, peer: dict[str, Any]) -> dict[str, Any]:
    pid = str(peer.get("id") or "")
    choice = choose_origin(data_dir, peer)
    st = peer_state(data_dir, pid)
    active = st.get("active_path") or choice.get("path") or "public"
    return {
        "local_url": peer_local_url(peer),
        "public_url": peer_public_url(peer),
        "active_path": active,
        "local_ok": st.get("local_ok"),
        "public_hold": bool(st.get("public_hold")),
        "last_local_probe_at": st.get("last_local_probe_at"),
        "last_switch_reason": st.get("last_switch_reason") or choice.get("reason") or "",
        "route_mode": choice.get("mode"),
    }


def public_payload(data_dir: Path, peers: list[dict[str, Any]]) -> dict[str, Any]:
    table = load_table(data_dir)
    rows = []
    for peer in peers:
        view = peer_view(data_dir, peer)
        rows.append(
            {
                "id": str(peer.get("id") or ""),
                "label": str(peer.get("label") or peer.get("id") or ""),
                **view,
            }
        )
    preferred = "public"
    self_local = str((table.get("self") or {}).get("local_url") or "")
    if table.get("mode") == "local" and self_local:
        preferred = "local"
    elif table.get("mode") == "auto" and self_local:
        preferred = "local"
    elif table.get("mode") == "public":
        preferred = "public"
    return {
        "ok": True,
        "schema": "forge.fleet.route_table.v1",
        "mode": table.get("mode"),
        "probe_interval_s": table.get("probe_interval_s"),
        "local_timeout_s": table.get("local_timeout_s"),
        "self": dict(table.get("self") or {}),
        "preferred_self_path": preferred,
        "peers": rows,
        "updated_at": table.get("updated_at"),
    }


def route_hints_payload(data_dir: Path, peers: list[dict[str, Any]]) -> dict[str, Any]:
    pub = public_payload(data_dir, peers)
    self_doc = pub.get("self") if isinstance(pub.get("self"), dict) else {}
    return {
        "ok": True,
        "schema": "forge.fleet.route_hints.v1",
        "mode": pub.get("mode"),
        "probe_interval_s": pub.get("probe_interval_s"),
        "self": {
            "local_url": str(self_doc.get("local_url") or ""),
            "public_url": str(self_doc.get("public_url") or ""),
            "preferred": pub.get("preferred_self_path"),
        },
        "peers": [
            {
                "id": row.get("id"),
                "label": row.get("label"),
                "local_url": row.get("local_url"),
                "public_url": row.get("public_url"),
                "preferred": row.get("active_path") or "public",
                "local_ok": row.get("local_ok"),
            }
            for row in pub.get("peers") or []
        ],
        "handshake": {
            "probe": "/v1/health",
            "require_service": "forge-fleet",
            "fallback": "public",
            "reprobe": "interval",
        },
    }
