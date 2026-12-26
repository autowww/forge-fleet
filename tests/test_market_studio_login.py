"""Market Studio Google finish and gateway credential forwarding."""

from __future__ import annotations

from pathlib import Path

from fleet_server import app_gateway, market_studio_login
from fleet_server.request_guard import evaluate


def test_market_session_url_defaults_direct(monkeypatch) -> None:
    monkeypatch.delenv("FORGE_MARKET_SESSION_VIA_GATEWAY", raising=False)
    assert market_studio_login._market_session_url().endswith("/api/auth/session")
    assert "app-gateways" not in market_studio_login._market_session_url()


def test_finish_session_failure_returns_html_not_502(monkeypatch) -> None:
    def fake_issue(_email: str, _nonce: str, _machine: str) -> dict:
        return {"ok": False, "error": "market_session_failed", "http_status": 401, "detail": "unauthorized"}

    def fake_redeem(_ticket: str) -> dict:
        return {"ok": True, "email": "a@b.co"}

    monkeypatch.setattr(market_studio_login, "_issue_market_session", fake_issue)
    monkeypatch.setattr(market_studio_login, "_redeem", fake_redeem)
    code, headers, body = market_studio_login.finish_login("t1", {}, "machine", nonce="n-1")
    assert code == 503
    assert "text/html" in headers["Content-Type"]
    assert b"Sign-in could not finish" in body


def test_market_gateway_paths() -> None:
    assert market_studio_login.is_market_gateway_path("/v1/app-gateways/market-studio/api/tickers")
    assert market_studio_login.is_market_gateway_admin_path("/v1/app-gateways/market-studio/edge-cache", "PUT")
    assert not market_studio_login.is_market_gateway_path("/v1/app-gateways/other/api/tickers")


def test_start_sets_nonce_cookie() -> None:
    code, headers, _body = market_studio_login.start_redirect("nonce-1")
    assert code == 302
    assert "login.forgedc.net/api/auth/oidc/start" in headers["Location"]
    loc = headers["Location"]
    assert "_forge_auth%2Ffinish" in loc or "_forge_auth/finish" in loc
    assert "nonce%3Dnonce-1" in loc or "nonce=nonce-1" in loc
    assert "fms_login_nonce=nonce-1" in headers["Set-Cookie"]


def test_finish_rejects_missing_ticket() -> None:
    code, _headers, body = market_studio_login.finish_login("", {}, "machine")
    assert code == 400
    assert b"missing_ticket" in body


def test_sign_in_complete_page_is_html() -> None:
    code, headers, body = market_studio_login.sign_in_complete_page()
    assert code == 200
    assert "text/html" in headers["Content-Type"]
    assert b"close this tab" in body.lower()


def test_login_handoff_store_and_take(tmp_path: Path) -> None:
    market_studio_login.store_login_handoff(
        tmp_path,
        "nonce-a",
        {"token": "tok-1", "email": "u@example.com", "role": "reader"},
    )
    code, _headers, body = market_studio_login.login_handoff_http(tmp_path, "nonce-a")
    assert code == 200
    assert b"tok-1" in body
    miss_code, _miss_headers, _miss_body = market_studio_login.login_handoff_http(tmp_path, "nonce-a")
    assert miss_code == 404


def test_finish_stores_handoff(tmp_path: Path, monkeypatch) -> None:
    def fake_issue(_email: str, _nonce: str, _machine: str) -> dict:
        return {"ok": True, "token": "user-tok", "email": "a@b.co", "role": "reader"}

    def fake_redeem(_ticket: str) -> dict:
        return {"ok": True, "email": "a@b.co"}

    monkeypatch.setattr(market_studio_login, "_issue_market_session", fake_issue)
    monkeypatch.setattr(market_studio_login, "_redeem", fake_redeem)
    market_studio_login.finish_login("t1", {}, "machine", nonce="n-handoff", data_dir=tmp_path)
    row = market_studio_login.take_login_handoff(tmp_path, "n-handoff")
    assert row is not None
    assert row.get("token") == "user-tok"


def test_finish_redirects_to_complete_with_nonce(monkeypatch) -> None:
    def fake_issue(_email: str, _nonce: str, _machine: str) -> dict:
        return {"ok": True, "token": "user-tok", "email": "a@b.co", "role": "reader"}

    def fake_redeem(_ticket: str) -> dict:
        return {"ok": True, "email": "a@b.co"}

    monkeypatch.setattr(market_studio_login, "_issue_market_session", fake_issue)
    monkeypatch.setattr(market_studio_login, "_redeem", fake_redeem)
    code, headers, _body = market_studio_login.finish_login("t1", {}, "machine", nonce="n-1")
    assert code == 302
    assert headers["Location"] == "/_forge_auth/complete?nonce=n-1"


def test_proxy_skips_machine_bearer_for_anonymous_market_api(monkeypatch) -> None:
    seen: dict[str, str] = {}

    def fake_request(method, target, headers=None, body=None, timeout=0):
        seen.update(headers or {})
        return 200, {"Content-Type": "application/json"}, b'{"ok":true}'

    monkeypatch.setattr(app_gateway, "pooled_request", fake_request)
    status, _headers, _payload = app_gateway.proxy(
        {
            "service_id": "market-studio",
            "upstream": "http://127.0.0.1:19792",
            "inject_bearer": True,
            "upstream_bearer": "machine-token",
        },
        method="GET",
        rest_path="api/tickers",
        query="",
        req_headers={},
        body=b"",
        forward_client_auth=False,
        inject_upstream_bearer=False,
    )
    assert status == 200
    assert "Authorization" not in seen


def test_market_gateway_proxy_auth_forwards_google_user_bearer() -> None:
    from fleet_server import market_studio_login

    forward, inject = market_studio_login.market_gateway_proxy_auth(
        fleet_bearer_matched=False,
        headers={"Authorization": "Bearer google-user-session"},
        fleet_expected="fleet-admin-secret",
    )
    assert forward is True
    assert inject is False


def test_market_gateway_proxy_auth_injects_when_fleet_admin_bearer_without_cookie() -> None:
    from fleet_server import market_studio_login

    forward, inject = market_studio_login.market_gateway_proxy_auth(
        fleet_bearer_matched=False,
        headers={"Authorization": "Bearer fleet-admin-secret"},
        fleet_expected="fleet-admin-secret",
    )
    assert forward is False
    assert inject is True


def test_market_gateway_proxy_auth_fleet_matched_injects() -> None:
    from fleet_server import market_studio_login

    forward, inject = market_studio_login.market_gateway_proxy_auth(
        fleet_bearer_matched=True,
        headers={"Authorization": "Bearer fleet-admin-secret"},
        fleet_expected="fleet-admin-secret",
    )
    assert forward is False
    assert inject is True


def test_proxy_forwards_user_token_instead_of_machine_bearer(monkeypatch) -> None:
    seen: dict[str, str] = {}

    def fake_request(method, target, headers=None, body=None, timeout=0):
        seen.update(headers or {})
        return 200, {"Content-Type": "application/json"}, b'{"ok":true}'

    monkeypatch.setattr(app_gateway, "pooled_request", fake_request)
    status, _headers, _payload = app_gateway.proxy(
        {
            "service_id": "market-studio",
            "upstream": "http://127.0.0.1:19792",
            "inject_bearer": True,
            "upstream_bearer": "machine-token",
        },
        method="GET",
        rest_path="api/tickers",
        query="",
        req_headers={"Authorization": "Bearer user-token"},
        body=b"",
        forward_client_auth=True,
    )
    assert status == 200
    assert seen.get("Authorization") == "Bearer user-token"


def test_guard_allows_market_gateway_without_fleet_bearer(tmp_path) -> None:
    from fleet_server import store

    db = tmp_path / "fleet.sqlite"
    store.connect(db).close()
    dec = evaluate(
        db_path=db,
        data_dir=tmp_path,
        method="GET",
        path="/v1/app-gateways/market-studio/api/tickers",
        headers={"Authorization": "Bearer user-token"},
        peer="203.0.113.50:9",
        body=b"",
        expected_token="fleet-secret",
        loopback_skips_auth=False,
        listen_host="0.0.0.0",
    )
    assert dec.allow is True
