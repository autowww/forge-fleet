"""Minimal WebSocket framing and TCP bridge for the DEV Postgres relay."""

from __future__ import annotations

import base64
import hashlib
import os
import select
import socket
from typing import Any

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_WS_IDLE = 60.0
_WS_OUT_LIMIT = 1024 * 1024


def accept_key(sec_websocket_key: str) -> str:
    raw = (str(sec_websocket_key or "") + GUID).encode("utf-8")
    return base64.b64encode(hashlib.sha1(raw).digest()).decode("ascii")


def encode_frame(payload: bytes, opcode: int = 0x2, *, mask: bool = False) -> bytes:
    header = bytearray([0x80 | (opcode & 0x0F)])
    length = len(payload)
    mask_bit = 0x80 if mask else 0
    if length < 126:
        header.append(mask_bit | length)
    elif length < 65536:
        header.append(mask_bit | 126)
        header.extend(length.to_bytes(2, "big"))
    else:
        header.append(mask_bit | 127)
        header.extend(length.to_bytes(8, "big"))
    if not mask:
        return bytes(header) + payload
    masking = os.urandom(4)
    masked = bytes(b ^ masking[i % 4] for i, b in enumerate(payload))
    return bytes(header) + masking + masked


def take_frames(buf: bytes) -> tuple[list[tuple[int, bytes]], bytes]:
    frames: list[tuple[int, bytes]] = []
    view = buf
    while len(view) >= 2:
        opcode = view[0] & 0x0F
        masked = bool(view[1] & 0x80)
        length = view[1] & 0x7F
        offset = 2
        if length == 126:
            if len(view) < 4:
                break
            length = int.from_bytes(view[2:4], "big")
            offset = 4
        elif length == 127:
            if len(view) < 10:
                break
            length = int.from_bytes(view[2:10], "big")
            offset = 10
        mask_len = 4 if masked else 0
        end = offset + mask_len + length
        if len(view) < end:
            break
        data = view[offset + mask_len : end]
        if masked:
            mask = view[offset : offset + 4]
            data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
        frames.append((opcode, data))
        view = view[end:]
    return frames, view


def handshake_response(sec_websocket_key: str) -> bytes:
    accept = accept_key(sec_websocket_key)
    return (
        "HTTP/1.1 101 Switching Protocols\r\n"
        "Upgrade: websocket\r\n"
        "Connection: Upgrade\r\n"
        f"Sec-WebSocket-Accept: {accept}\r\n"
        "\r\n"
    ).encode("ascii")


def _flush(conn: socket.socket, pending: bytearray) -> bool:
    if not pending:
        return True
    try:
        sent = conn.send(pending)
    except BlockingIOError:
        return True
    if sent <= 0:
        return False
    del pending[:sent]
    return True


def bridge_websocket_to_tcp(client: socket.socket, upstream: socket.socket, rest: bytes = b"") -> None:
    """Relay masked/unmasked WS frames to a TCP upstream until either side closes."""
    for conn in (client, upstream):
        try:
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass
        conn.setblocking(False)
    to_tcp = bytearray()
    to_ws = bytearray()
    buf = bytearray(rest)
    try:
        while True:
            frames, leftover = take_frames(bytes(buf))
            buf = bytearray(leftover)
            for opcode, data in frames:
                if opcode == 0x8:
                    return
                if opcode == 0x9:
                    to_ws.extend(encode_frame(data, 0xA))
                    continue
                if opcode == 0xA:
                    continue
                if opcode in (0x0, 0x1, 0x2) and data:
                    to_tcp.extend(data)
            readers: list[socket.socket] = []
            if len(to_tcp) < _WS_OUT_LIMIT:
                readers.append(client)
            if len(to_ws) < _WS_OUT_LIMIT:
                readers.append(upstream)
            writers: list[socket.socket] = []
            if to_tcp:
                writers.append(upstream)
            if to_ws:
                writers.append(client)
            readable, writable, _ = select.select(readers, writers, [], _WS_IDLE)
            if not readable and not writable:
                to_ws.extend(encode_frame(b"ping", 0x9))
                continue
            if client in writable and not _flush(client, to_ws):
                return
            if upstream in writable and not _flush(upstream, to_tcp):
                return
            if client in readable:
                try:
                    chunk = client.recv(65536)
                except BlockingIOError:
                    chunk = None
                if chunk == b"":
                    return
                if chunk:
                    buf.extend(chunk)
            if upstream in readable:
                try:
                    data = upstream.recv(32768)
                except BlockingIOError:
                    data = None
                if data == b"":
                    return
                if data:
                    to_ws.extend(encode_frame(data, 0x2))
    except OSError:
        return


def client_handshake_request(host: str, path: str, secret: str) -> tuple[bytes, str]:
    key = base64.b64encode(os.urandom(16)).decode("ascii")
    req = (
        f"GET {path} HTTP/1.1\r\n"
        f"Host: {host}\r\n"
        "Upgrade: websocket\r\n"
        "Connection: Upgrade\r\n"
        f"Sec-WebSocket-Key: {key}\r\n"
        "Sec-WebSocket-Version: 13\r\n"
        f"Authorization: Bearer {secret}\r\n"
        f"X-Forge-Pg-Relay: {secret}\r\n"
        "\r\n"
    )
    return req.encode("ascii"), key


def read_http_head(conn: socket.socket) -> tuple[str, bytes]:
    buf = b""
    while b"\r\n\r\n" not in buf:
        chunk = conn.recv(4096)
        if not chunk:
            return "", b""
        buf += chunk
        if len(buf) > 65536:
            return "", buf
    head, rest = buf.split(b"\r\n\r\n", 1)
    return head.decode("iso-8859-1", "replace"), rest


def header_map(head: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in head.split("\r\n")[1:]:
        if ":" not in line:
            continue
        key, _, value = line.partition(":")
        out[key.strip().lower()] = value.strip()
    return out


def bridge_tcp_to_websocket(local: socket.socket, ws: socket.socket, rest: bytes = b"") -> None:
    """Client side: local Postgres TCP <-> already-upgraded WebSocket (masked writes)."""
    for conn in (local, ws):
        try:
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass
        conn.setblocking(False)
    to_ws = bytearray()
    to_local = bytearray()
    buf = bytearray(rest)
    try:
        while True:
            frames, leftover = take_frames(bytes(buf))
            buf = bytearray(leftover)
            for opcode, data in frames:
                if opcode == 0x8:
                    return
                if opcode == 0x9:
                    to_ws.extend(encode_frame(data, 0xA, mask=True))
                    continue
                if opcode == 0xA:
                    continue
                if opcode in (0x0, 0x1, 0x2) and data:
                    to_local.extend(data)
            readers: list[socket.socket] = []
            if len(to_ws) < _WS_OUT_LIMIT:
                readers.append(local)
            if len(to_local) < _WS_OUT_LIMIT:
                readers.append(ws)
            writers: list[socket.socket] = []
            if to_ws:
                writers.append(ws)
            if to_local:
                writers.append(local)
            readable, writable, _ = select.select(readers, writers, [], _WS_IDLE)
            if not readable and not writable:
                to_ws.extend(encode_frame(b"ping", 0x9, mask=True))
                continue
            if ws in writable and not _flush(ws, to_ws):
                return
            if local in writable and not _flush(local, to_local):
                return
            if local in readable:
                try:
                    chunk = local.recv(32768)
                except BlockingIOError:
                    chunk = None
                if chunk == b"":
                    return
                if chunk:
                    to_ws.extend(encode_frame(chunk, 0x2, mask=True))
            if ws in readable:
                try:
                    chunk = ws.recv(65536)
                except BlockingIOError:
                    chunk = None
                if chunk == b"":
                    return
                if chunk:
                    buf.extend(chunk)
    except OSError:
        return


def is_websocket_upgrade(headers: Any) -> bool:
    upgrade = str(headers.get("Upgrade") or headers.get("upgrade") or "").lower()
    connection = str(headers.get("Connection") or headers.get("connection") or "").lower()
    return "websocket" in upgrade and "upgrade" in connection
