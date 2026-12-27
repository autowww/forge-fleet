"""fleet-deployer catalog, tokens, inventory, queue, and dummy execute."""

from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from fleet_server import inbound_tokens, lifecycle, store
from fleet_server.fleet_deployer.catalog import load_catalog, save_catalog, seed_catalog
from fleet_server.fleet_deployer.compatibility import evaluate
from fleet_server.fleet_deployer.executors import execute_apt, execute_fleet_app_zip, execute_systemd_user
from fleet_server.fleet_deployer.inventory import inventory_payload
from fleet_server.fleet_deployer.plans import CONFIRM_PHRASE, create_plan, execute_plan, rollback_plan
from fleet_server.fleet_deployer.runtime import read_runtime
from fleet_server.main import FleetHandler


def _http(url: str, *, token: str | None = None, method: str = "GET", body: dict | None = None) -> tuple[int, dict]:
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, method=method)
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    if body is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8")
            return int(resp.status), json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        try:
            parsed = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            parsed = {"error": raw}
        return int(exc.code), parsed


def test_seed_catalog_is_dummy_only(tmp_path: Path) -> None:
    doc = seed_catalog(tmp_path)
    ids = [row["app_id"] for row in doc["apps"]]
    assert ids == ["dummy-deployer"]
    assert "market-studio" not in ids
    loaded = load_catalog(tmp_path)
    assert loaded["apps"][0]["deploy_channel"] == "compose"


def test_catalog_rejects_market_studio(tmp_path: Path) -> None:
    seed_catalog(tmp_path)
    try:
        save_catalog(
            tmp_path,
            {
                "schema_version": 1,
                "apps": [
                    {
                        "app_id": "market-studio",
                        "host": "local",
                        "runtime_kind": "compose",
                        "deploy_channel": "compose",
                        "version_probe": "runtime",
                    }
                ],
            },
        )
        raise AssertionError("market-studio must stay unmigrated")
    except ValueError as exc:
        assert "app_not_migrated" in str(exc)


def test_inventory_marks_market_unmigrated(tmp_path: Path) -> None:
    seed_catalog(tmp_path)
    inv = inventory_payload(tmp_path)
    by_id = {row["app_id"]: row for row in inv["apps"]}
    assert by_id["dummy-deployer"]["migrated"] is True
    assert by_id["market-studio"]["migrated"] is False
    assert by_id["dummy-deployer"]["compose_root"] is None


def test_compatibility_provider_stale_and_unknown(tmp_path: Path) -> None:
    save_catalog(
        tmp_path,
        {
            "schema_version": 1,
            "apps": [
                {
                    "app_id": "dummy-provider",
                    "host": "local",
                    "runtime_kind": "git",
                    "deploy_channel": "git",
                    "version_probe": "runtime",
                    "requires": [],
                },
                {
                    "app_id": "dummy-consumer",
                    "host": "local",
                    "runtime_kind": "compose",
                    "deploy_channel": "compose",
                    "version_probe": "runtime",
                    "requires": [{"app_id": "dummy-provider", "range": ">=2.0.0"}],
                },
            ],
        },
    )
    unknown = evaluate(tmp_path)
    assert unknown["verdict"] == "unknown"
    from fleet_server.fleet_deployer.runtime import write_runtime

    write_runtime(tmp_path, "dummy-provider", version="1.0.0", git_sha="aaa", channel="git")
    write_runtime(tmp_path, "dummy-consumer", version="1.0.0", git_sha="bbb", channel="compose")
    stale = evaluate(tmp_path, desired={"dummy-consumer": "1.1.0"})
    assert stale["verdict"] == "provider_stale"


def test_plan_orders_provider_first_and_holds_breaking(tmp_path: Path) -> None:
    save_catalog(
        tmp_path,
        {
            "schema_version": 1,
            "apps": [
                {
                    "app_id": "dummy-provider",
                    "host": "local",
                    "runtime_kind": "git",
                    "deploy_channel": "git",
                    "version_probe": "runtime",
                    "requires": [],
                },
                {
                    "app_id": "dummy-consumer",
                    "host": "local",
                    "runtime_kind": "compose",
                    "deploy_channel": "compose",
                    "version_probe": "runtime",
                    "requires": [{"app_id": "dummy-provider", "range": ">=2.0.0"}],
                },
            ],
        },
    )
    from fleet_server.fleet_deployer.runtime import write_runtime

    write_runtime(tmp_path, "dummy-provider", version="2.0.0", git_sha="p2", channel="git")
    write_runtime(tmp_path, "dummy-consumer", version="1.0.0", git_sha="c1", channel="compose")
    plan = create_plan(
        tmp_path,
        {
            "apps": [
                {"app_id": "dummy-consumer", "desired_version": "1.1.0"},
                {"app_id": "dummy-provider", "desired_version": "2.1.0"},
            ]
        },
        initiator_token_id="t1",
    )
    deploy_ids = [s["app_id"] for s in plan["steps"] if s.get("kind") == "deploy"]
    assert deploy_ids == ["dummy-provider", "dummy-consumer"]
    held = create_plan(
        tmp_path,
        {"apps": [{"app_id": "dummy-provider", "desired_version": "1.0.0"}]},
        initiator_token_id="t1",
    )
    assert held["status"] == "held"
    blocked = execute_plan(tmp_path, held["plan_id"], token_id="t1")
    assert blocked.get("error") == "breaking_change"


def test_dummy_execute_and_rollback(tmp_path: Path) -> None:
    seed_catalog(tmp_path)
    plan = create_plan(
        tmp_path,
        {"apps": [{"app_id": "dummy-deployer", "desired_version": "1.2.3", "git_sha": "abc1234"}]},
        initiator_token_id="t1",
    )
    assert plan["status"] == "queued"
    done = execute_plan(tmp_path, plan["plan_id"], token_id="t1")
    assert done["status"] == "complete"
    rt = read_runtime(tmp_path, "dummy-deployer")
    assert rt["version"] == "1.2.3"
    assert rt["git_sha"] == "abc1234"
    plan2 = create_plan(
        tmp_path,
        {"apps": [{"app_id": "dummy-deployer", "desired_version": "1.2.4", "git_sha": "def5678"}]},
        initiator_token_id="t1",
    )
    execute_plan(tmp_path, plan2["plan_id"], token_id="t1")
    rollback_plan(tmp_path, plan2["plan_id"], token_id="t1")
    rt2 = read_runtime(tmp_path, "dummy-deployer")
    assert rt2["version"] == "1.2.3"
    refused = create_plan(
        tmp_path,
        {"apps": [{"app_id": "market-studio", "desired_version": "9.9.9"}]},
        initiator_token_id="t1",
    )
    assert refused.get("error") == "app_not_migrated"


def test_apt_executor_refuses_git_channel(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("FLEET_INSTALL_CHANNEL", "git_user")
    out = execute_apt(
        tmp_path,
        {"app_id": "dummy-apt", "apt_package": "dummy-apt"},
        "1.0.0",
        None,
    )
    assert out["ok"] is False
    assert out["error"] == "apt_channel_required"
    src = Path(__file__).resolve().parents[1] / "fleet_server" / "fleet_deployer" / "executors.py"
    text = src.read_text(encoding="utf-8")
    assert "git pull" not in text
    assert "import forge_market_studio_rollout" not in text
    assert "/v1/admin/forge-market-studio-rollout" not in text


def test_systemd_and_fleet_app_executors_dry(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("FLEET_DEPLOYER_EXECUTOR_DRY", "1")
    sysd = execute_systemd_user(
        tmp_path,
        {"app_id": "dummy-unit", "unit": "dummy-unit.service"},
        "3.0.0",
        "sss",
    )
    assert sysd["ok"] is True
    faep = execute_fleet_app_zip(tmp_path, {"app_id": "dummy-faep"}, "0.1.0", None)
    assert faep["ok"] is True
    missing = execute_systemd_user(tmp_path, {"app_id": "dummy-unit"}, "3.0.0", None)
    assert missing["error"] == "unit_required"


def test_http_tokens_and_admin_bearer_cannot_plan(tmp_path: Path) -> None:
    data_dir = tmp_path / "fleetdata"
    data_dir.mkdir()
    db = data_dir / "fleet.sqlite"
    store.connect(db).close()
    admin = "admin-bearer-token-value-32chars"
    _tid, initiator = inbound_tokens.issue_token(
        data_dir,
        label="ci",
        scopes=["deploy:read", "deploy:plan", "deploy:execute", "deploy:confirm"],
    )
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), FleetHandler)
    httpd.db_path = db
    httpd.fleet_data_dir = str(data_dir)
    httpd.listen_host = "127.0.0.1"
    httpd.expected_token = admin
    httpd.loopback_bind_skips_auth = False
    httpd.fleet_started_epoch = time.time()
    lifecycle.mark_startup_ready()
    port = httpd.server_address[1]
    th = threading.Thread(target=httpd.serve_forever, daemon=True)
    th.start()
    try:
        base = f"http://127.0.0.1:{port}"
        code, body = _http(f"{base}/v1/fleet-deployer/health", token=initiator)
        assert code == 200
        assert body.get("service") == "fleet-deployer"
        code, body = _http(
            f"{base}/v1/fleet-deployer/plans",
            token=admin,
            method="POST",
            body={"apps": [{"app_id": "dummy-deployer", "desired_version": "1.0.0"}]},
        )
        assert code == 403
        assert body.get("error") == "deployer_scope_required"
        code, plan = _http(
            f"{base}/v1/fleet-deployer/plans",
            token=initiator,
            method="POST",
            body={"apps": [{"app_id": "dummy-deployer", "desired_version": "1.0.0"}]},
        )
        assert code == 200
        assert plan.get("plan_id")
        code, market = _http(
            f"{base}/v1/admin/forge-market-studio-rollout-contract",
            token=admin,
        )
        assert code == 200
        assert market.get("ok") is True
    finally:
        httpd.shutdown()
        httpd.server_close()
