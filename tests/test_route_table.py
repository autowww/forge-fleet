"""Software local/public routing for Fleet peer calls."""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from fleet_server import lifecycle, remote_peers, route_table, store
from fleet_server.main import FleetHandler


class _FakeFleet(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:  # noqa: A003
        return

    def do_GET(self) -> None:  # noqa: N802
        srv = self.server
        path = self.path.split("?", 1)[0]
        srv.hits.append(path)  # type: ignore[attr-defined]
        if path == "/v1/health":
            self._send(200, {"ok": True, "service": srv.service, "ready": True})  # type: ignore[attr-defined]
            return
        code = int(srv.api_code)  # type: ignore[attr-defined]
        if code != 200:
            self._send(code, {"ok": False, "error": "denied"})
            return
        self._send(200, {"ok": True, "origin": srv.origin})  # type: ignore[attr-defined]

    def _send(self, code: int, payload: dict) -> None:
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def _start_fake(*, origin: str, api_code: int = 200, service: str = "forge-fleet") -> tuple[ThreadingHTTPServer, threading.Thread, str]:
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _FakeFleet)
    httpd.origin = origin  # type: ignore[attr-defined]
    httpd.api_code = api_code  # type: ignore[attr-defined]
    httpd.service = service  # type: ignore[attr-defined]
    httpd.hits = []  # type: ignore[attr-defined]
    th = threading.Thread(target=httpd.serve_forever, daemon=True)
    th.start()
    port = httpd.server_address[1]
    return httpd, th, f"http://127.0.0.1:{port}"


def _stop(httpd: ThreadingHTTPServer, th: threading.Thread) -> None:
    httpd.shutdown()
    httpd.server_close()
    th.join(timeout=5)


def test_route_table_defaults_and_peer_local_url(tmp_path: Path) -> None:
    table = route_table.load_table(tmp_path)
    assert table["mode"] == "auto"
    assert table["probe_interval_s"] == 3600
    saved = route_table.save_table(
        tmp_path,
        {"mode": "public", "self": {"local_url": "http://192.168.1.8:18767", "public_url": "https://fleet.example"}},
    )
    assert saved["ok"] is True
    again = route_table.load_table(tmp_path)
    assert again["mode"] == "public"
    assert again["self"]["local_url"] == "http://192.168.1.8:18767"
    mode = (tmp_path / "etc" / "route-table.json").stat().st_mode & 0o777
    assert mode == 0o600

    out = remote_peers.upsert_peer(
        tmp_path,
        "granite",
        label="Granite",
        base_url="https://granite.example/v1",
        bearer_token="secret-token",
        local_url="http://127.0.0.1:18767",
    )
    assert out["ok"] is True
    listed = remote_peers.list_peers(tmp_path)["peers"][0]
    assert listed["base_url"] == "https://granite.example"
    assert listed["public_url"] == "https://granite.example"
    assert listed["local_url"] == "http://127.0.0.1:18767"
    assert "bearer_token" not in listed

    kept = remote_peers.upsert_peer(
        tmp_path,
        "granite",
        label="Granite",
        base_url="https://granite.example",
        bearer_token="",
    )
    assert kept["ok"] is True
    assert remote_peers.get_peer(tmp_path, "granite")["local_url"] == "http://127.0.0.1:18767"


def test_legacy_peer_without_local_url_stays_on_public(tmp_path: Path) -> None:
    public, th, public_url = _start_fake(origin="public")
    try:
        remote_peers.upsert_peer(
            tmp_path,
            "peer1",
            label="P",
            base_url=public_url,
            bearer_token="tok",
        )
        code, body, _ = remote_peers.proxy_get(tmp_path, "peer1", "/v1/admin/snapshot")
        assert code == 200
        assert json.loads(body.decode("utf-8"))["origin"] == "public"
        assert "/v1/admin/snapshot" in public.hits  # type: ignore[attr-defined]
    finally:
        _stop(public, th)


def test_auto_prefers_local_then_falls_back_on_transport(tmp_path: Path) -> None:
    local, th_l, local_url = _start_fake(origin="local")
    public, th_p, public_url = _start_fake(origin="public")
    try:
        remote_peers.upsert_peer(
            tmp_path,
            "peer1",
            label="P",
            base_url=public_url,
            bearer_token="tok",
            local_url=local_url,
        )
        code, body, _ = remote_peers.proxy_get(tmp_path, "peer1", "/v1/admin/snapshot")
        assert code == 200
        assert json.loads(body.decode("utf-8"))["origin"] == "local"
        assert public.hits == []  # type: ignore[attr-defined]
    finally:
        _stop(local, th_l)

    try:
        code, body, _ = remote_peers.proxy_get(tmp_path, "peer1", "/v1/admin/snapshot")
        assert code == 200
        assert json.loads(body.decode("utf-8"))["origin"] == "public"
        state = route_table.peer_state(tmp_path, "peer1")
        assert state["public_hold"] is True
        assert state["active_path"] == "public"
    finally:
        _stop(public, th_p)


def test_auto_does_not_fallback_on_http_401(tmp_path: Path) -> None:
    local, th_l, local_url = _start_fake(origin="local", api_code=401)
    public, th_p, public_url = _start_fake(origin="public")
    try:
        remote_peers.upsert_peer(
            tmp_path,
            "peer1",
            label="P",
            base_url=public_url,
            bearer_token="tok",
            local_url=local_url,
        )
        code, body, _ = remote_peers.proxy_get(tmp_path, "peer1", "/v1/admin/snapshot")
        assert code == 401
        assert json.loads(body.decode("utf-8"))["error"] == "denied"
        assert "/v1/admin/snapshot" not in public.hits  # type: ignore[attr-defined]
        assert route_table.peer_state(tmp_path, "peer1")["active_path"] == "local"
    finally:
        _stop(local, th_l)
        _stop(public, th_p)


def test_force_local_does_not_use_public(tmp_path: Path) -> None:
    public, th_p, public_url = _start_fake(origin="public")
    local, th_l, local_url = _start_fake(origin="local")
    _stop(local, th_l)
    try:
        route_table.save_table(tmp_path, {"mode": "local"})
        remote_peers.upsert_peer(
            tmp_path,
            "peer1",
            label="P",
            base_url=public_url,
            bearer_token="tok",
            local_url=local_url,
        )
        code, body, _ = remote_peers.proxy_get(tmp_path, "peer1", "/v1/admin/snapshot")
        assert code == 502
        assert json.loads(body.decode("utf-8"))["error"] == "upstream_unreachable"
        assert public.hits == []  # type: ignore[attr-defined]

        remote_peers.upsert_peer(
            tmp_path,
            "peer1",
            label="P",
            base_url=public_url,
            bearer_token="tok",
            local_url="",
        )
        code, body, _ = remote_peers.proxy_get(tmp_path, "peer1", "/v1/capacity")
        assert code == 502
        assert json.loads(body.decode("utf-8"))["detail"] == "local_url_missing"
        assert public.hits == []  # type: ignore[attr-defined]
    finally:
        _stop(public, th_p)


def test_hourly_reprobe_returns_auto_to_local(tmp_path: Path) -> None:
    public, th_p, public_url = _start_fake(origin="public")
    local_down, th_down, local_url = _start_fake(origin="local")
    _stop(local_down, th_down)
    remote_peers.upsert_peer(
        tmp_path,
        "peer1",
        label="P",
        base_url=public_url,
        bearer_token="tok",
        local_url=local_url,
    )
    try:
        code, body, _ = remote_peers.proxy_get(tmp_path, "peer1", "/v1/admin/snapshot")
        assert code == 200
        assert json.loads(body.decode("utf-8"))["origin"] == "public"
        assert route_table.peer_state(tmp_path, "peer1")["public_hold"] is True
    finally:
        _stop(public, th_p)

    local, th_l, local_url = _start_fake(origin="local")
    public, th_p, public_url = _start_fake(origin="public")
    try:
        remote_peers.upsert_peer(
            tmp_path,
            "peer1",
            label="P",
            base_url=public_url,
            bearer_token="tok",
            local_url=local_url,
        )
        peer = remote_peers.get_peer(tmp_path, "peer1")
        assert peer is not None
        results = route_table.reprobe_local_peers(tmp_path, [peer])
        assert results[0]["local_ok"] is True
        state = route_table.peer_state(tmp_path, "peer1")
        assert state["public_hold"] is False
        assert state["active_path"] == "local"
        code, body, _ = remote_peers.proxy_get(tmp_path, "peer1", "/v1/admin/snapshot")
        assert code == 200
        assert json.loads(body.decode("utf-8"))["origin"] == "local"
    finally:
        _stop(local, th_l)
        _stop(public, th_p)


def test_force_public_ignores_reachable_local(tmp_path: Path) -> None:
    local, th_l, local_url = _start_fake(origin="local")
    public, th_p, public_url = _start_fake(origin="public")
    try:
        route_table.save_table(tmp_path, {"mode": "public"})
        remote_peers.upsert_peer(
            tmp_path,
            "peer1",
            label="P",
            base_url=public_url,
            bearer_token="tok",
            local_url=local_url,
        )
        code, body, _ = remote_peers.proxy_get(tmp_path, "peer1", "/v1/admin/snapshot")
        assert code == 200
        assert json.loads(body.decode("utf-8"))["origin"] == "public"
        assert local.hits == []  # type: ignore[attr-defined]
    finally:
        _stop(local, th_l)
        _stop(public, th_p)


def _fleet_http(tmp_path: Path, *, token: str) -> tuple[ThreadingHTTPServer, threading.Thread, int]:
    data_dir = tmp_path / "fleetdata"
    data_dir.mkdir()
    db = data_dir / "fleet.sqlite"
    store.connect(db).close()
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), FleetHandler)
    httpd.db_path = db
    httpd.fleet_data_dir = str(data_dir)
    httpd.listen_host = "127.0.0.1"
    httpd.expected_token = token
    httpd.loopback_bind_skips_auth = False
    httpd.fleet_started_epoch = time.time()
    lifecycle.mark_startup_ready()
    th = threading.Thread(target=httpd.serve_forever, daemon=True)
    th.start()
    return httpd, th, int(httpd.server_address[1])


def _http_json(url: str, *, token: str | None = None, method: str = "GET", payload: dict | None = None) -> tuple[int, dict]:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        try:
            body = json.loads(raw)
        except json.JSONDecodeError:
            body = {"raw": raw}
        return exc.code, body


def test_route_hints_requires_bearer_and_redacts_tokens(tmp_path: Path) -> None:
    httpd, th, port = _fleet_http(tmp_path, token="route-secret")
    data_dir = tmp_path / "fleetdata"
    try:
        remote_peers.upsert_peer(
            data_dir,
            "granite",
            label="Granite",
            base_url="https://granite.example",
            bearer_token="peer-secret-token",
            local_url="http://10.0.0.8:18767",
        )
        route_table.save_table(
            data_dir,
            {"self": {"local_url": "http://10.0.0.9:18767", "public_url": "https://self.example"}},
        )
        code, body = _http_json(f"http://127.0.0.1:{port}/v1/route-hints")
        assert code == 401

        code, body = _http_json(f"http://127.0.0.1:{port}/v1/route-hints", token="route-secret")
        assert code == 200
        blob = json.dumps(body)
        assert "peer-secret-token" not in blob
        assert "route-secret" not in blob
        assert "bearer" not in blob.lower()
        assert body["schema"] == "forge.fleet.route_hints.v1"
        assert body["self"]["local_url"] == "http://10.0.0.9:18767"
        assert body["peers"][0]["local_url"] == "http://10.0.0.8:18767"
        assert body["handshake"]["require_service"] == "forge-fleet"

        code, health = _http_json(f"http://127.0.0.1:{port}/v1/health")
        assert code == 200
        health_blob = json.dumps(health)
        assert "10.0.0.9" not in health_blob
        assert "local_url" not in health_blob
    finally:
        httpd.shutdown()
        httpd.server_close()
        th.join(timeout=5)
