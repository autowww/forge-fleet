"""Fleet admin Google login allowlist and step-up challenges."""

from __future__ import annotations

from pathlib import Path

from fleet_server import fleet_admin_login


def test_public_hosts_require_login() -> None:
    assert fleet_admin_login.requires_browser_login({"Host": "granite.forgedc.net"})
    assert fleet_admin_login.requires_browser_login({"Host": "mercury.forgedc.net"})
    assert not fleet_admin_login.requires_browser_login({"Host": "127.0.0.1:18766"})


def test_start_login_uses_request_host() -> None:
    code, headers, _body = fleet_admin_login.start_login({"Host": "mercury.forgedc.net"})
    assert code == 302
    location = dict(headers)["Location"]
    assert "login.forgedc.net/api/auth/oidc/start" in location
    assert "mercury.forgedc.net" in location
    assert "ffa_login_nonce=" in dict(headers)["Set-Cookie"]


def test_finish_rejects_other_email(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(
        fleet_admin_login,
        "_redeem",
        lambda ticket: {"ok": True, "email": "other@example.com"},
    )
    code, _headers, body = fleet_admin_login.finish_admin_login(
        tmp_path,
        "ticket",
        {"Cookie": "ffa_login_nonce=abc"},
    )
    assert code == 403
    assert b"email_not_allowed" in body
    assert fleet_admin_login.session_email(tmp_path, {"Cookie": "ffa_admin_session=nope"}) == ""


def test_finish_accepts_allowlisted_email(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(
        fleet_admin_login,
        "_redeem",
        lambda ticket: {"ok": True, "email": "info@autowww.org"},
    )
    code, headers, _body = fleet_admin_login.finish_admin_login(
        tmp_path,
        "ticket",
        {"Cookie": "ffa_login_nonce=abc"},
    )
    assert code == 302
    cookie = ""
    for key, value in headers:
        if key == "Set-Cookie" and value.startswith("ffa_admin_session="):
            cookie = value.split(";", 1)[0]
    assert cookie
    assert fleet_admin_login.session_email(tmp_path, {"Cookie": cookie}) == "info@autowww.org"


def test_challenge_requires_typed_confirm_and_is_single_use(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(
        fleet_admin_login,
        "_redeem",
        lambda ticket: {"ok": True, "email": "info@autowww.org"},
    )
    _code, headers, _body = fleet_admin_login.finish_admin_login(
        tmp_path,
        "ticket",
        {"Cookie": "ffa_login_nonce=abc"},
    )
    session = ""
    for key, value in headers:
        if key == "Set-Cookie" and value.startswith("ffa_admin_session="):
            session = value.split(";", 1)[0]
    denied, payload, _cookies = fleet_admin_login.create_challenge(
        tmp_path,
        {"Host": "granite.forgedc.net", "Cookie": session},
        {"action": "unlink_peer", "peer_id": "mercury", "confirm": "wrong"},
    )
    assert denied == 400
    assert payload["error"] == "confirmation_required"
    code, created, cookies = fleet_admin_login.create_challenge(
        tmp_path,
        {"Host": "granite.forgedc.net", "Cookie": session},
        {"action": "unlink_peer", "peer_id": "mercury", "confirm": "mercury"},
    )
    assert code == 200
    assert created["ok"] is True
    step = cookies[0][1].split(";", 1)[0]
    row, err = fleet_admin_login.consume_challenge(tmp_path, {"Cookie": step})
    assert err == ""
    assert row is not None
    assert row["action"] == "unlink_peer"
    again, err2 = fleet_admin_login.consume_challenge(tmp_path, {"Cookie": step})
    assert again is None
    assert err2 in {"challenge_missing", "challenge_expired"}
