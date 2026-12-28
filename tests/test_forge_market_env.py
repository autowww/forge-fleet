"""Allowlisted Market Studio env keys written through POST /v1/admin/forge-market-env."""

from __future__ import annotations

from pathlib import Path

import pytest

from fleet_server import forge_market_env

TOKEN = "fme_" + "a" * 43


@pytest.fixture
def cfg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    path = tmp_path / "forge-fleet" / "forge-market-granite.env"
    path.parent.mkdir(parents=True)
    path.write_text("# kept\nLLM_BASE_URL=http://127.0.0.1:8080\nFORGE_MARKET_SEC_FIC_UI=1\n", encoding="utf-8")
    return path


def test_set_writes_allowlisted_keys_and_keeps_other_lines(cfg: Path) -> None:
    code, out = forge_market_env.update(
        {"set": {"FORGE_ECOSYSTEM_BROKER_URL": "https://ecosystems.forgedc.net", "FORGE_ECOSYSTEM_BROKER_TOKEN": TOKEN}}
    )
    assert code == 200 and out["changed"] == ["FORGE_ECOSYSTEM_BROKER_TOKEN", "FORGE_ECOSYSTEM_BROKER_URL"]
    text = cfg.read_text()
    assert text.startswith("# kept\nLLM_BASE_URL=http://127.0.0.1:8080\nFORGE_MARKET_SEC_FIC_UI=1\n")
    assert f"FORGE_ECOSYSTEM_BROKER_TOKEN={TOKEN}\n" in text
    assert cfg.stat().st_mode & 0o777 == 0o600


def test_responses_never_echo_the_token(cfg: Path) -> None:
    _, out = forge_market_env.update({"set": {"FORGE_ECOSYSTEM_BROKER_TOKEN": TOKEN}})
    assert TOKEN not in repr(out) and TOKEN not in repr(forge_market_env.status())
    keys = forge_market_env.status()["keys"]
    assert keys["FORGE_ECOSYSTEM_BROKER_TOKEN"]["set"] is True and "value" not in keys["FORGE_ECOSYSTEM_BROKER_TOKEN"]
    assert len(keys["FORGE_ECOSYSTEM_BROKER_TOKEN"]["fingerprint"]) == 8
    assert keys["FORGE_ECOSYSTEM_BROKER_URL"] == {"set": False}


def test_cold_token_is_secret_and_https_url_is_required(cfg: Path) -> None:
    token = "A" * 32
    code, out = forge_market_env.update(
        {
            "set": {
                "FORGE_COLD_BASE_URL": "https://cold.forgedc.net",
                "FORGE_COLD_SPACE_ID": "ibkr",
                "FORGE_COLD_DATA_TOKEN": token,
            }
        }
    )
    assert code == 200
    assert token not in repr(out) and token not in repr(forge_market_env.status())
    keys = forge_market_env.status()["keys"]
    assert keys["FORGE_COLD_BASE_URL"]["value"] == "https://cold.forgedc.net"
    assert keys["FORGE_COLD_DATA_TOKEN"]["set"] is True and "value" not in keys["FORGE_COLD_DATA_TOKEN"]
    bad, err = forge_market_env.update({"set": {"FORGE_COLD_BASE_URL": "http://cold.forgedc.net"}})
    assert bad == 400 and err["error"] == "invalid_value"
    market_token = "B" * 32
    code, out = forge_market_env.update(
        {
            "set": {
                "FORGE_COLD_MARKET_SPACE_ID": "market-cold",
                "FORGE_COLD_MARKET_DATA_TOKEN": market_token,
                "FORGE_COLD_NEWS_SPACE_ID": "news-cold",
                "FORGE_COLD_NEWS_DATA_TOKEN": market_token,
            }
        }
    )
    assert code == 200
    assert market_token not in repr(out) and market_token not in repr(forge_market_env.status())
    keys = forge_market_env.status()["keys"]
    assert keys["FORGE_COLD_MARKET_SPACE_ID"]["value"] == "market-cold"
    assert keys["FORGE_COLD_NEWS_DATA_TOKEN"]["set"] is True and "value" not in keys["FORGE_COLD_NEWS_DATA_TOKEN"]


def test_mlx_bearer_is_secret_and_https_url_is_required(cfg: Path) -> None:
    token = "C" * 32
    code, out = forge_market_env.update(
        {"set": {"FORGE_MLX_BASE_URL": "https://mlx.forgedc.net", "FORGE_MLX_BEARER": token}}
    )
    assert code == 200
    assert token not in repr(out) and token not in repr(forge_market_env.status())
    keys = forge_market_env.status()["keys"]
    assert keys["FORGE_MLX_BASE_URL"]["value"] == "https://mlx.forgedc.net"
    assert keys["FORGE_MLX_BEARER"]["set"] is True and "value" not in keys["FORGE_MLX_BEARER"]
    bad, err = forge_market_env.update({"set": {"FORGE_MLX_BASE_URL": "http://mlx.forgedc.net"}})
    assert bad == 400 and err["error"] == "invalid_value"


def test_replacing_and_unsetting_a_key(cfg: Path) -> None:
    forge_market_env.update({"set": {"FORGE_ECOSYSTEM_SOURCE": "git"}})
    forge_market_env.update({"set": {"FORGE_ECOSYSTEM_SOURCE": "broker"}})
    assert cfg.read_text().count("FORGE_ECOSYSTEM_SOURCE=") == 1
    assert forge_market_env.status()["keys"]["FORGE_ECOSYSTEM_SOURCE"]["value"] == "broker"
    code, _ = forge_market_env.update({"unset": ["FORGE_ECOSYSTEM_SOURCE"]})
    assert code == 200 and "FORGE_ECOSYSTEM_SOURCE" not in cfg.read_text()
    assert "LLM_BASE_URL=" in cfg.read_text()


@pytest.mark.parametrize(
    "body, error",
    [
        ({"set": {"LLM_BASE_URL": "https://x"}}, "key_not_allowed"),
        ({"unset": ["POSTGRES_PASSWORD"]}, "key_not_allowed"),
        ({"set": {"FORGE_ECOSYSTEM_BROKER_URL": "http://ecosystems.forgedc.net"}}, "invalid_value"),
        ({"set": {"FORGE_ECOSYSTEM_BROKER_URL": "https://a.net\nPOSTGRES_PASSWORD=x"}}, "invalid_value"),
        ({"set": {"FORGE_ECOSYSTEM_BROKER_TOKEN": "fme_short"}}, "invalid_value"),
        ({"set": {"FORGE_ECOSYSTEM_BROKER_TOKEN": TOKEN + "$(id)"}}, "invalid_value"),
        ({"set": {"FORGE_ECOSYSTEM_SOURCE": "anything"}}, "invalid_value"),
        ({"set": ["FORGE_ECOSYSTEM_SOURCE"]}, "bad_request"),
    ],
)
def test_rejects_keys_outside_the_allowlist_and_bad_values(cfg: Path, body: dict, error: str) -> None:
    before = cfg.read_text()
    code, out = forge_market_env.update(body)
    assert code == 400 and out["error"] == error
    assert cfg.read_text() == before


def test_http_route_requires_the_fleet_bearer(cfg: Path, tmp_path: Path) -> None:
    import json
    import threading
    import time
    import urllib.error
    import urllib.request
    from http.server import ThreadingHTTPServer

    from fleet_server import lifecycle, store
    from fleet_server.main import FleetHandler

    data_dir = tmp_path / "fleetdata"
    data_dir.mkdir()
    db = data_dir / "fleet.sqlite"
    store.connect(db).close()
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), FleetHandler)
    httpd.db_path = db
    httpd.fleet_data_dir = str(data_dir)
    httpd.listen_host = "127.0.0.1"
    httpd.expected_token = "fleet-secret"
    httpd.loopback_bind_skips_auth = False
    httpd.fleet_started_epoch = time.time()
    lifecycle.mark_startup_ready()
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{httpd.server_address[1]}/v1/admin/forge-market-env"

    def call(method: str, token: str | None, body: dict | None = None) -> tuple[int, dict]:
        req = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body is not None else None)
        req.add_header("Content-Type", "application/json")
        if token:
            req.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read() or b"{}")

    try:
        assert call("GET", None)[0] in {401, 404}
        assert call("POST", None, {"set": {"FORGE_ECOSYSTEM_SOURCE": "git"}})[0] in {401, 404}
        assert call("POST", "wrong", {"set": {"FORGE_ECOSYSTEM_SOURCE": "git"}})[0] in {401, 404}
        assert "FORGE_ECOSYSTEM_SOURCE" not in cfg.read_text()
        code, out = call("POST", "fleet-secret", {"set": {"FORGE_ECOSYSTEM_BROKER_TOKEN": TOKEN}})
        assert code == 200 and TOKEN not in json.dumps(out)
        code, out = call("GET", "fleet-secret")
        assert code == 200 and out["keys"]["FORGE_ECOSYSTEM_BROKER_TOKEN"]["set"] is True
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=10)


def test_compose_passes_the_keys_into_the_app_container() -> None:
    compose = (Path(__file__).resolve().parents[1] / "deploy" / "forge-market-studio" / "compose.yaml").read_text()
    for key in forge_market_env.ALLOWED_KEYS:
        assert f"{key}: ${{{key}:-" in compose
