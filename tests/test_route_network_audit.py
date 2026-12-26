"""Local network readiness audit."""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from fleet_server import remote_peers, route_network_audit, route_table


class _FakeFleet(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:  # noqa: A003
        return

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path == "/v1/health":
            self._send(200, {"ok": True, "service": "forge-fleet", "ready": True})
            return
        self._send(404, {"ok": False})

    def _send(self, code: int, payload: dict) -> None:
        import json

        raw = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def _start_fake() -> tuple[ThreadingHTTPServer, threading.Thread, str]:
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _FakeFleet)
    th = threading.Thread(target=httpd.serve_forever, daemon=True)
    th.start()
    port = httpd.server_address[1]
    return httpd, th, f"http://127.0.0.1:{port}"


def _stop(httpd: ThreadingHTTPServer, th: threading.Thread) -> None:
    httpd.shutdown()
    httpd.server_close()
    th.join(timeout=5)


def test_peer_not_configured_no_local_url(tmp_path: Path) -> None:
    remote_peers.upsert_peer(
        tmp_path,
        "mercury",
        label="Mercury",
        base_url="https://mercury.example",
        bearer_token="tok",
        local_url="",
    )
    out = route_network_audit.run_network_test(tmp_path, apply_state=False)
    assert out["schema"] == "forge.fleet.route_network_test.v1"
    assert out["summary"]["peers_not_configured"] == 1
    peer = out["peers"][0]
    assert peer["readiness"] == "not_configured"
    assert peer["would_prefer"] == "public"


def test_peer_local_ok_updates_state(tmp_path: Path) -> None:
    httpd, th, local_url = _start_fake()
    try:
        remote_peers.upsert_peer(
            tmp_path,
            "mercury",
            label="Mercury",
            base_url="https://mercury.example",
            bearer_token="tok",
            local_url=local_url,
        )
        out = route_network_audit.run_network_test(tmp_path, apply_state=True)
        assert out["peers"][0]["readiness"] == "ready_local"
        assert out["peers"][0]["probes"]["local"]["ok"] is True
        st = route_table.peer_state(tmp_path, "mercury")
        assert st["active_path"] == "local"
        assert st["local_ok"] is True
    finally:
        _stop(httpd, th)


def test_peer_local_fail_public_hold(tmp_path: Path) -> None:
    remote_peers.upsert_peer(
        tmp_path,
        "mercury",
        label="Mercury",
        base_url="https://mercury.example",
        bearer_token="tok",
        local_url="http://127.0.0.1:9",
    )
    httpd, th, public_url = _start_fake()
    try:
        remote_peers.upsert_peer(
            tmp_path,
            "mercury",
            label="Mercury",
            base_url=public_url,
            bearer_token="tok",
            local_url="http://127.0.0.1:9",
        )
        out = route_network_audit.run_network_test(tmp_path, apply_state=True)
        peer = out["peers"][0]
        assert peer["readiness"] == "local_unreachable"
        assert peer["probes"]["public"]["ok"] is True
        st = route_table.peer_state(tmp_path, "mercury")
        assert st["public_hold"] is True
        assert st["active_path"] == "public"
    finally:
        _stop(httpd, th)