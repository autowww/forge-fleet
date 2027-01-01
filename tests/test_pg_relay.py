"""DEV Postgres relay secret handling, framing, and a loopback bridge."""

from __future__ import annotations

import socket
import threading
from pathlib import Path

from fleet_server import pg_relay, pg_relay_ws


def test_status_never_echoes_secret(tmp_path: Path) -> None:
    started = pg_relay.start(tmp_path)
    secret = pg_relay.load_secret(tmp_path)
    assert secret.startswith("fpr_")
    assert secret not in repr(started)
    assert started["secret_set"] is True
    assert started["secret_fingerprint"] == pg_relay.fingerprint(secret)
    assert secret_path_mode(tmp_path) == 0o600


def secret_path_mode(data_dir: Path) -> int:
    return pg_relay.secret_path(data_dir).stat().st_mode & 0o777


def test_presented_secret_prefers_relay_header() -> None:
    headers = {
        "Authorization": "Bearer fleet-injected",
        "X-Forge-Pg-Relay": "fpr_relay_secret",
    }
    assert pg_relay.presented_secret(headers) == "fpr_relay_secret"
    assert pg_relay.presented_secret({"Authorization": "Bearer fpr_direct"}) == "fpr_direct"


def test_rotate_secret_returns_once(tmp_path: Path) -> None:
    pg_relay.start(tmp_path)
    code, out = pg_relay.handle_admin(tmp_path, "POST", {"action": "rotate_secret"})
    assert code == 200
    secret = str(out.get("secret") or "")
    assert secret.startswith("fpr_")
    status = pg_relay.status(tmp_path)
    assert secret not in repr(status)
    assert pg_relay.secret_matches(tmp_path, secret)


def test_frame_roundtrip_masked_and_plain() -> None:
    payload = b"select 1"
    plain = pg_relay_ws.encode_frame(payload, mask=False)
    frames, rest = pg_relay_ws.take_frames(plain)
    assert rest == b""
    assert frames == [(0x2, payload)]
    masked = pg_relay_ws.encode_frame(payload, mask=True)
    frames, rest = pg_relay_ws.take_frames(masked)
    assert rest == b""
    assert frames == [(0x2, payload)]


def test_websocket_bridge_echo() -> None:
    echo = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    echo.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    echo.bind(("127.0.0.1", 0))
    echo.listen(1)
    port = echo.getsockname()[1]

    def _echo() -> None:
        conn, _ = echo.accept()
        try:
            data = conn.recv(64)
            if data:
                conn.sendall(data)
        finally:
            conn.close()

    threading.Thread(target=_echo, daemon=True).start()
    upstream = socket.create_connection(("127.0.0.1", port), timeout=2)
    left, right = socket.socketpair()
    thread = threading.Thread(
        target=pg_relay_ws.bridge_websocket_to_tcp,
        args=(right, upstream, b""),
        daemon=True,
    )
    thread.start()
    left.sendall(pg_relay_ws.encode_frame(b"ping-db", mask=True))
    left.settimeout(2)
    buf = b""
    while True:
        chunk = left.recv(4096)
        if not chunk:
            break
        buf += chunk
        frames, _ = pg_relay_ws.take_frames(buf)
        if frames:
            assert frames[0][1] == b"ping-db"
            break
    left.close()
    right.close()
    echo.close()
