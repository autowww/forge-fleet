"""Tests for Market Studio rollout scheduler (mock subprocess)."""

from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import patch

from fleet_server import forge_market_studio_rollout as fmsr


def test_rollout_script_path(tmp_path: Path) -> None:
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    script = scripts / "rollout-forge-market-studio.sh"
    script.write_text("#!/bin/bash\n", encoding="utf-8")
    assert fmsr._rollout_script(tmp_path) == script


def test_schedule_rollout_conflict_when_slot_held(tmp_path: Path, monkeypatch) -> None:
    from fleet_server import rollout_slot

    slots = tmp_path / "slots"
    monkeypatch.setattr(rollout_slot, "SLOTS_DIR", slots)
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    script = scripts / "rollout-forge-market-studio.sh"
    script.write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
    rollout_slot.try_acquire("market-studio", "busy", environment="prod", holder_kind="legacy")
    out = fmsr.schedule_rollout(tmp_path, overrides={"forge_market_env": "prod"})
    assert out["ok"] is False
    assert out["error"] == "rollout_in_progress"


def test_schedule_rollout_starts_thread(tmp_path: Path, monkeypatch) -> None:
    from fleet_server import rollout_slot

    monkeypatch.setattr(rollout_slot, "SLOTS_DIR", tmp_path / "slots")
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    script = scripts / "rollout-forge-market-studio.sh"
    script.write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")

    with patch("fleet_server.forge_market_studio_rollout.subprocess.run") as mock_run:
        out = fmsr.schedule_rollout(tmp_path)
    assert out["ok"] is True
    assert out.get("scheduled") is True
    assert "rollout-forge-market-studio.sh" in str(out.get("script"))
    mock_run.assert_not_called()


def test_run_rollout_sync_success(tmp_path: Path, monkeypatch) -> None:
    from fleet_server import rollout_slot

    monkeypatch.setattr(rollout_slot, "SLOTS_DIR", tmp_path / "slots")
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    script = scripts / "rollout-forge-market-studio.sh"
    script.write_text("#!/bin/bash\n", encoding="utf-8")
    cp = subprocess.CompletedProcess(args=[], returncode=0, stdout="done\n", stderr="")
    with patch("fleet_server.forge_market_studio_rollout.subprocess.run", return_value=cp) as mock_run:
        out = fmsr.run_rollout_sync(tmp_path, timeout_sec=30)
    assert out["ok"] is True
    assert mock_run.call_count == 1
    assert "rollout-forge-market-studio.sh" in mock_run.call_args[0][0][1]


def test_run_rollout_sync_missing_script(tmp_path: Path, monkeypatch) -> None:
    from fleet_server import repo_root as fleet_roots

    monkeypatch.setattr(
        fleet_roots,
        "rollout_root_candidates",
        lambda runtime=None: [tmp_path],
    )
    try:
        fmsr.run_rollout_sync(tmp_path)
    except FileNotFoundError as ex:
        assert "rollout_script_missing" in str(ex)
    else:
        raise AssertionError("expected FileNotFoundError")


def test_rollout_script_recovers_non_git_fallback() -> None:
    script = Path(__file__).resolve().parents[1] / "scripts" / "rollout-forge-market-studio.sh"
    text = script.read_text(encoding="utf-8")
    assert "replacing non-git forge-market path" in text


def test_rollout_script_recreates_postgres_when_image_changes() -> None:
    script = Path(__file__).resolve().parents[1] / "scripts" / "rollout-forge-market-studio.sh"
    text = script.read_text(encoding="utf-8")
    assert "pulling postgres image" in text
    assert "recreating postgres container" in text
    assert "--force-recreate postgres" in text
    assert "docker volume rm" not in text


def test_rollout_script_starts_market_app_without_recreating_postgres() -> None:
    script = Path(__file__).resolve().parents[1] / "scripts" / "rollout-forge-market-studio.sh"
    text = script.read_text(encoding="utf-8")
    assert "reuse existing postgres" in text
    assert "connecting ${app_container} to postgres network" in text
    assert "releasing studio host port" in text
    assert "removing existing market-app container" in text
    assert "--no-deps market-app" in text


def test_rollout_script_stops_market_app_before_migrate() -> None:
    script = Path(__file__).resolve().parents[1] / "scripts" / "rollout-forge-market-studio.sh"
    text = script.read_text(encoding="utf-8")
    assert "stopping market-app before postgres schema migrate" in text
    assert "postgres:5432" in text
    assert "_postgres_docker_network" in text
    assert "docker run --rm --network" in text
    assert "_migrate_database_url_for_run" in text
    assert "_resolve_migrate_image" in text


def test_rollout_script_source_deploy_refreshes_runtime_trees() -> None:
    """lmeta flows and tools/ workers are read at runtime; a source-only deploy
    that leaves them at the image build-time copy makes flow fixes no-ops."""
    script = Path(__file__).resolve().parents[1] / "scripts" / "rollout-forge-market-studio.sh"
    text = script.read_text(encoding="utf-8")
    for tree in ("src", "config", "studio-server"):
        assert f'docker cp "${{FORGE_MARKET_ROOT}}/{tree}/." "${{container}}:/app/{tree}/"' in text
    assert "for extra in lmeta tools; do" in text
    assert '"${container}:/app/${extra}/"' in text


def test_rollout_script_supports_dev_env_and_digest_promotion() -> None:
    script = Path(__file__).resolve().parents[1] / "scripts" / "rollout-forge-market-studio.sh"
    text = script.read_text(encoding="utf-8")
    assert "FORGE_MARKET_ENV" in text
    assert "forge-market-studio-dev" in text
    assert "FORGE_MARKET_SKIP_BUILD" in text
    assert "FORGE_MARKET_APP_IMAGE" in text
    assert "FORGE_MARKET_GIT_SHA" in text
    assert "digest=" in text


def test_rollout_env_keys_include_delivery_pipeline_vars() -> None:
    assert "FORGE_MARKET_ENV" in fmsr._ROLLOUT_ENV_KEYS
    assert "FORGE_MARKET_SKIP_BUILD" in fmsr._ROLLOUT_ENV_KEYS
    assert "FORGE_MARKET_APP_IMAGE" in fmsr._ROLLOUT_ENV_KEYS
    assert "FORGE_MARKET_GIT_SHA" in fmsr._ROLLOUT_ENV_KEYS


def test_rollout_env_applies_harvest_catch_up_profile(monkeypatch) -> None:
    monkeypatch.setenv("FORGE_MARKET_ASYNC_ROLLUP", "0")
    env = fmsr._rollout_env({"forge_market_harvest_catch_up": "1", "forge_market_env": "prod"})
    assert env["FORGE_MARKET_HARVEST_CATCH_UP"] == "1"
    assert env["FORGE_MARKET_ASYNC_ROLLUP"] == "1"
    assert env["FORGE_MARKET_HARVEST_DERIVE_ON_UPLOAD"] == "0"
    assert env["FORGE_MARKET_STUDIO_PRIORITY_WORKERS"] == "8"


def test_rollout_passes_sec_fic_flags_end_to_end() -> None:
    """FM-SEC-FIC-001: request body -> rollout env -> compose .env persist -> container environment."""
    env = fmsr._rollout_env({"forge_market_sec_fic_ui": "1", "forge_market_sec_fic_analyze": "1"})
    assert env["FORGE_MARKET_SEC_FIC_UI"] == "1"
    assert env["FORGE_MARKET_SEC_FIC_ANALYZE"] == "1"
    assert "FORGE_MARKET_SEC_FIC_UI" in fmsr._ROLLOUT_ENV_KEYS
    root = Path(__file__).resolve().parents[1]
    script = (root / "scripts" / "rollout-forge-market-studio.sh").read_text(encoding="utf-8")
    compose = (root / "deploy" / "forge-market-studio" / "compose.yaml").read_text(encoding="utf-8")
    for key in ("FORGE_MARKET_SEC_FIC_UI", "FORGE_MARKET_SEC_FIC_ANALYZE"):
        assert f"{key} \\" in script or f"{key}; do" in script, f"{key} missing from compose .env persist loop"
        assert f"{key}: ${{{key}:-0}}" in compose, f"{key} missing from compose environment"


def test_rollout_script_includes_schema_migrate() -> None:
    script = Path(__file__).resolve().parents[1] / "scripts" / "rollout-forge-market-studio.sh"
    text = script.read_text(encoding="utf-8")
    assert "run_postgres_schema_migrate" in text
    assert "forge_market.db.migrate upgrade" in text


def test_dev_deploy_stack_files_exist() -> None:
    root = Path(__file__).resolve().parents[1] / "deploy" / "forge-market-studio-dev"
    assert (root / "compose.yaml").exists()
    assert (root / "compose.granite.yaml").is_file()
    assert (root / ".env.example").is_file()
    granite = (root / "compose.granite.yaml").read_text(encoding="utf-8")
    assert "19793" in granite
    assert "15433" in granite
    assert "FORGE_MARKET_GRANITE_EDGE" in granite
    assert "IBKR_FLEX" not in granite
    register = Path(__file__).resolve().parents[1] / "scripts" / "register-market-studio-dev-gateway.sh"
    assert register.is_file()
    assert "market-studio-dev" in register.read_text(encoding="utf-8")
