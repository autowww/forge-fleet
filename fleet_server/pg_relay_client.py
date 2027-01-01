"""Mercury-side Postgres listener that tunnels each session to Granite ``/pg-relay``."""

from __future__ import annotations

import argparse
import os
import socket
import ssl
import threading
from urllib.parse import urlparse

from fleet_server.pg_relay_ws import (
    accept_key,
    bridge_tcp_to_websocket,
    client_handshake_request,
    header_map,
    read_http_head,
)


def _connect_ws(url: str, secret: str) -> tuple[socket.socket, bytes]:
    parsed = urlparse(url)
    host = parsed.hostname or ""
    if not host:
        raise ValueError("relay_url_missing_host")
    tls = parsed.scheme in {"wss", "https"}
    port = parsed.port or (443 if tls else 80)
    path = parsed.path or "/pg-relay"
    raw = socket.create_connection((host, port), timeout=15)
    raw.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    conn: socket.socket
    if tls:
        ctx = ssl.create_default_context()
        conn = ctx.wrap_socket(raw, server_hostname=host)
    else:
        conn = raw
    req, key = client_handshake_request(parsed.netloc or host, path, secret)
    conn.sendall(req)
    head, rest = read_http_head(conn)
    if "101" not in head.split("\r\n", 1)[0]:
        conn.close()
        raise ConnectionError(f"relay_handshake_failed:{head.splitlines()[0] if head else 'empty'}")
    headers = header_map(head)
    if headers.get("sec-websocket-accept") != accept_key(key):
        conn.close()
        raise ConnectionError("relay_accept_mismatch")
    return conn, rest


def _handle_client(local: socket.socket, url: str, secret: str) -> None:
    ws = None
    try:
        ws, rest = _connect_ws(url, secret)
        bridge_tcp_to_websocket(local, ws, rest)
    except OSError:
        return
    finally:
        for sock in (local, ws):
            if sock is None:
                continue
            try:
                sock.close()
            except OSError:
                pass


def serve(listen_host: str, listen_port: int, url: str, secret: str) -> None:
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind((listen_host, listen_port))
    server.listen(64)
    while True:
        client, _ = server.accept()
        threading.Thread(target=_handle_client, args=(client, url, secret), daemon=True).start()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Market Studio DEV Postgres relay client")
    parser.add_argument("--listen-host", default=os.environ.get("FORGE_PG_RELAY_LISTEN_HOST", "0.0.0.0"))
    parser.add_argument("--listen-port", type=int, default=int(os.environ.get("FORGE_PG_RELAY_LISTEN_PORT", "5432")))
    parser.add_argument("--url", default=os.environ.get("FORGE_PG_RELAY_URL", "wss://granite.forgedc.net/pg-relay"))
    parser.add_argument("--secret", default=os.environ.get("FORGE_PG_RELAY_SECRET", ""))
    args = parser.parse_args(argv)
    secret = str(args.secret or "").strip()
    if not secret:
        raise SystemExit("FORGE_PG_RELAY_SECRET is required")
    serve(args.listen_host, args.listen_port, args.url, secret)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
