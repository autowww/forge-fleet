"""The public Caddy edge must not authenticate callers on Fleet's behalf."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from fleet_server import request_guard

ROOT = Path(__file__).resolve().parents[1]
FLEET = "fleet-token-must-not-appear"


def _unified(**extra: str) -> str:
    env = {"PATH": os.environ["PATH"], "HOME": "/nonexistent", "FLEET_BEARER_TOKEN": FLEET, **extra}
    script = ROOT / "scripts" / "install-caddy-fleet-ollama-unified.sh"
    return subprocess.run(
        ["bash", str(script), "--print-config"], env=env, check=True, capture_output=True, text=True
    ).stdout


def _simple(tmp_path: Path) -> str:
    script = (ROOT / "scripts" / "install-caddy-fleet.sh").read_text(encoding="utf-8")
    start = script.index("write_caddyfile_proxy() {")
    func = script[start : script.index("\n}\n", start) + 3]
    out = tmp_path / "Caddyfile"
    subprocess.run(["bash", "-c", f'{func}\nwrite_caddyfile_proxy "{out}" 18767 127.0.0.1 18766'], check=True)
    return out.read_text(encoding="utf-8")


@pytest.mark.parametrize("layout", ["user", "system"])
def test_unified_config_never_carries_fleet_token(layout: str) -> None:
    text = _unified(LAYOUT=layout, LLM_BEARER_TOKEN="llm-token", OLLAMA_UPSTREAM_REINJECT_BEARER="1")
    assert FLEET not in text
    # The only Authorization rewrite left is the LLM gateway's own token.
    assert [ln.strip() for ln in text.splitlines() if "header_up Authorization" in ln] == [
        'header_up Authorization "Bearer llm-token"'
    ]


def test_simple_config_sets_no_authorization(tmp_path: Path) -> None:
    assert "Authorization" not in _simple(tmp_path)


@pytest.mark.parametrize(
    ("peer", "forwarded", "expected"),
    [
        # The server always passes host:port.
        ("127.0.0.1:40112", "203.0.113.9, 127.0.0.1", "203.0.113.9"),
        ("::1:40112", "2001:db8::1", "2001:db8::1"),
        ("127.0.0.1", "203.0.113.9", "203.0.113.9"),
        ("192.168.50.10:40112", "203.0.113.9", "192.168.50.10"),
        ("127.0.0.1:40112", "not-an-address", "127.0.0.1"),
        ("127.0.0.1:40112", "", "127.0.0.1"),
        ("", "", "unknown"),
    ],
)
def test_client_source_honours_forwarded_address_from_proxy(peer: str, forwarded: str, expected: str) -> None:
    assert request_guard.client_source({"X-Forwarded-For": forwarded}, peer) == expected


def test_client_address_is_taken_only_from_local_tunnel(tmp_path: Path) -> None:
    for text in (_unified(), _simple(tmp_path)):
        matcher = text[text.index("@via_tunnel {") : text.index("request_header @via_tunnel")]
        assert "remote_ip 127.0.0.0/8 ::1/128" in matcher
        assert "header CF-Connecting-IP *" in matcher
        assert "request_header @via_tunnel X-Forwarded-For {http.request.header.CF-Connecting-IP}" in text
        assert text.count("reverse_proxy 127.0.0.1:18766 {") == text.count("trusted_proxies 127.0.0.0/8 ::1/128")
