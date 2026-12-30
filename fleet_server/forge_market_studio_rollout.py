"""Admin-triggered Forge Market Studio compose rollout on the Fleet host."""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from fleet_server import rollout_slot, rollout_status
from fleet_server.market_studio_rollout_env import rollout_identity

ROLLOUT_CONTRACT = 3
ROLLOUT_CONTRACT_FEATURES = (
    "backend_label_guard",
    "migrate_from_source",
    "status_filter_pause",
    "health_label_compare",
)


def rollout_contract_payload() -> dict[str, Any]:
    return {
        "ok": True,
        "contract": ROLLOUT_CONTRACT,
        "features": list(ROLLOUT_CONTRACT_FEATURES),
        "required_for_studio": ROLLOUT_CONTRACT,
    }


_ROLLOUT_ENV_KEYS = (
    "FORGE_MARKET_ROOT",
    "FORGE_MARKET_STUDIO_ROOT",
    "FORGE_MARKET_COMPOSE_FILES",
    "FORGE_MARKET_STUDIO_HOST_PORT",
    "FORGE_MARKET_DOCKERFILE",
    "FORGE_MARKET_GIT_REF",
    "FORGE_MARKET_GIT_FALLBACK_ROOT",
    "FORGE_MARKET_DOCKER_BUILD_NO_CACHE",
    "FORGE_MARKET_SEC_CONTACT",
    "FORGE_MARKET_RUN_SCHEMA_MIGRATE",
    "FORGE_MARKET_ENV",
    "FORGE_MARKET_SKIP_BUILD",
    "FORGE_MARKET_SKIP_UI_BUILD",
    "FORGE_MARKET_KITCHENSINK_ROOT",
    "FORGE_MARKET_APP_IMAGE",
    "FORGE_MARKET_GIT_SHA",
    "FORGE_MARKET_PURGE_SYMBOLS",
    "FORGE_MARKET_CONFIRM_COVERAGE_V2_DROP",
    "FORGE_MARKET_CONFIRM_BARS_V2_DROP",
    "FORGE_MARKET_CONFIRM_OBS_DICTIONARY",
    "FORGE_MARKET_JOB_DRAIN_MODE",
    "FORGE_MARKET_PAUSE_SCHEDULER",
    "FORGE_MARKET_JOB_PAUSE_TIMEOUT_SEC",
    "FORGE_MARKET_JOB_DRAIN_TIMEOUT_SEC",
    "FORGE_MARKET_SKIP_GIT_SYNC",
    "FORGE_MARKET_GIT_HARD_RESET",
    "FORGE_MARKET_SKIP_BACKUP",
    "FORGE_MARKET_CONFIRM_ATTR_V3_DROP",
    "FORGE_MARKET_CONFIRM_DICTIONARY_DROPS",
    "FORGE_MARKET_CONFIRM_LEGACY_ROLLUP_DROP",
    "FORGE_MARKET_DROP_LEGACY_ROLLUPS",
    "FORGE_MARKET_CONFIRM_NARRATIVE_LLM_STATUS_DICT",
    "FORGE_MARKET_CONFIRM_FILINGS_FORM_DICT",
    "FORGE_MARKET_CONFIRM_NARRATIVE_OBS_DICT",
    "FORGE_MARKET_CONFIRM_STOCK_PRICES_TICKER_ID",
    "FORGE_MARKET_CONFIRM_KPI_OBS_DICT",
    "FORGE_MARKET_CONFIRM_INGEST_ARTIFACT_STATUS_DICT",
    "FORGE_MARKET_CONFIRM_EXPAND_TEXT_DROPS",
    "FORGE_MARKET_CONFIRM_STOCK_PRICES_TICKER_DROP",
    "FORGE_MARKET_CONFIRM_KPI_OBS_TEXT_DROP",
    "FORGE_MARKET_PERIOD_COMPLETION_V3",
    "FORGE_MARKET_VERIFY_SUITES",
    "FORGE_MARKET_BACKEND_VERSION",
    "FORGE_MARKET_HARVEST_CATCH_UP",
    "FORGE_MARKET_ASYNC_ROLLUP",
    "FORGE_MARKET_HARVEST_DERIVE_ON_UPLOAD",
    "FORGE_MARKET_STUDIO_PRIORITY_WORKERS",
    "FORGE_MARKET_SEC_FIC_UI",
    "FORGE_MARKET_SEC_FIC_ANALYZE",
)


def _fleet_user_env_file() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))) / "forge-fleet" / "forge-fleet.env"


def _merge_env_file(env: dict[str, str], path: Path) -> None:
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        key = key.strip()
        val = val.strip().strip("'\"")
        if key and key not in env:
            env[key] = val


def _rollout_env(overrides: dict[str, Any] | None = None) -> dict[str, str]:
    env = os.environ.copy()
    _merge_env_file(env, _fleet_user_env_file())
    if overrides:
        _apply_rollout_overrides(env, overrides)
    return env


def _apply_rollout_overrides(env: dict[str, str], overrides: dict[str, Any]) -> None:
    alias = {
        "forge_market_root": "FORGE_MARKET_ROOT",
        "forge_market_studio_root": "FORGE_MARKET_STUDIO_ROOT",
        "forge_market_compose_files": "FORGE_MARKET_COMPOSE_FILES",
        "forge_market_studio_host_port": "FORGE_MARKET_STUDIO_HOST_PORT",
        "forge_market_dockerfile": "FORGE_MARKET_DOCKERFILE",
        "forge_market_git_ref": "FORGE_MARKET_GIT_REF",
        "forge_market_git_fallback_root": "FORGE_MARKET_GIT_FALLBACK_ROOT",
        "forge_market_docker_build_no_cache": "FORGE_MARKET_DOCKER_BUILD_NO_CACHE",
        "forge_market_sec_contact": "FORGE_MARKET_SEC_CONTACT",
        "forge_market_run_schema_migrate": "FORGE_MARKET_RUN_SCHEMA_MIGRATE",
        "run_schema_migrate": "FORGE_MARKET_RUN_SCHEMA_MIGRATE",
        "forge_market_env": "FORGE_MARKET_ENV",
        "forge_market_skip_build": "FORGE_MARKET_SKIP_BUILD",
        "forge_market_skip_ui_build": "FORGE_MARKET_SKIP_UI_BUILD",
        "forge_market_kitchensink_root": "FORGE_MARKET_KITCHENSINK_ROOT",
        "forge_market_app_image": "FORGE_MARKET_APP_IMAGE",
        "forge_market_git_sha": "FORGE_MARKET_GIT_SHA",
        "forge_market_purge_symbols": "FORGE_MARKET_PURGE_SYMBOLS",
        "forge_market_confirm_coverage_v2_drop": "FORGE_MARKET_CONFIRM_COVERAGE_V2_DROP",
        "forge_market_confirm_bars_v2_drop": "FORGE_MARKET_CONFIRM_BARS_V2_DROP",
        "forge_market_confirm_obs_dictionary": "FORGE_MARKET_CONFIRM_OBS_DICTIONARY",
        "forge_market_job_drain_mode": "FORGE_MARKET_JOB_DRAIN_MODE",
        "forge_market_pause_scheduler": "FORGE_MARKET_PAUSE_SCHEDULER",
        "forge_market_job_pause_timeout_sec": "FORGE_MARKET_JOB_PAUSE_TIMEOUT_SEC",
        "forge_market_job_drain_timeout_sec": "FORGE_MARKET_JOB_DRAIN_TIMEOUT_SEC",
        "forge_market_skip_git_sync": "FORGE_MARKET_SKIP_GIT_SYNC",
        "forge_market_git_hard_reset": "FORGE_MARKET_GIT_HARD_RESET",
        "skip_backup": "FORGE_MARKET_SKIP_BACKUP",
        "forge_market_skip_backup": "FORGE_MARKET_SKIP_BACKUP",
        "confirm_attr_v3_drop": "FORGE_MARKET_CONFIRM_ATTR_V3_DROP",
        "forge_market_confirm_attr_v3_drop": "FORGE_MARKET_CONFIRM_ATTR_V3_DROP",
        "confirm_dictionary_drops": "FORGE_MARKET_CONFIRM_DICTIONARY_DROPS",
        "forge_market_confirm_dictionary_drops": "FORGE_MARKET_CONFIRM_DICTIONARY_DROPS",
        "forge_market_confirm_narrative_llm_status_dict": "FORGE_MARKET_CONFIRM_NARRATIVE_LLM_STATUS_DICT",
        "forge_market_confirm_filings_form_dict": "FORGE_MARKET_CONFIRM_FILINGS_FORM_DICT",
        "forge_market_confirm_narrative_obs_dict": "FORGE_MARKET_CONFIRM_NARRATIVE_OBS_DICT",
        "forge_market_confirm_stock_prices_ticker_id": "FORGE_MARKET_CONFIRM_STOCK_PRICES_TICKER_ID",
        "forge_market_confirm_kpi_obs_dict": "FORGE_MARKET_CONFIRM_KPI_OBS_DICT",
        "forge_market_confirm_ingest_artifact_status_dict": "FORGE_MARKET_CONFIRM_INGEST_ARTIFACT_STATUS_DICT",
        "forge_market_confirm_expand_text_drops": "FORGE_MARKET_CONFIRM_EXPAND_TEXT_DROPS",
        "forge_market_confirm_stock_prices_ticker_drop": "FORGE_MARKET_CONFIRM_STOCK_PRICES_TICKER_DROP",
        "forge_market_confirm_kpi_obs_text_drop": "FORGE_MARKET_CONFIRM_KPI_OBS_TEXT_DROP",
        "forge_market_confirm_legacy_rollup_drop": "FORGE_MARKET_CONFIRM_LEGACY_ROLLUP_DROP",
        "forge_market_confirm_duplicate_table_drop": "FORGE_MARKET_CONFIRM_DUPLICATE_TABLE_DROP",
        "forge_market_confirm_issuer_facts_drop": "FORGE_MARKET_CONFIRM_ISSUER_FACTS_DROP",
        "forge_market_confirm_archive_drop": "FORGE_MARKET_CONFIRM_ARCHIVE_DROP",
        "forge_market_confirm_stock_prices_drop": "FORGE_MARKET_CONFIRM_STOCK_PRICES_DROP",
        "forge_market_confirm_rule_pack_drop": "FORGE_MARKET_CONFIRM_RULE_PACK_DROP",
        "confirm_legacy_rollup_drop": "FORGE_MARKET_CONFIRM_LEGACY_ROLLUP_DROP",
        "forge_market_drop_legacy_rollups": "FORGE_MARKET_DROP_LEGACY_ROLLUPS",
        "forge_market_period_completion_v3": "FORGE_MARKET_PERIOD_COMPLETION_V3",
        "verify_suites": "FORGE_MARKET_VERIFY_SUITES",
        "forge_market_backend_version": "FORGE_MARKET_BACKEND_VERSION",
        "forge_market_harvest_catch_up": "FORGE_MARKET_HARVEST_CATCH_UP",
        "forge_market_async_rollup": "FORGE_MARKET_ASYNC_ROLLUP",
        "forge_market_harvest_derive_on_upload": "FORGE_MARKET_HARVEST_DERIVE_ON_UPLOAD",
        "forge_market_studio_priority_workers": "FORGE_MARKET_STUDIO_PRIORITY_WORKERS",
        # FM-SEC-FIC-001 feature flags — rollout request can flip them without host edits.
        "forge_market_sec_fic_ui": "FORGE_MARKET_SEC_FIC_UI",
        "forge_market_sec_fic_analyze": "FORGE_MARKET_SEC_FIC_ANALYZE",
    }
    catch_up = overrides.get("forge_market_harvest_catch_up") or overrides.get("FORGE_MARKET_HARVEST_CATCH_UP")
    if catch_up is not None and str(catch_up).strip().lower() in ("1", "true", "yes", "on"):
        env["FORGE_MARKET_HARVEST_CATCH_UP"] = "1"
        env["FORGE_MARKET_ASYNC_ROLLUP"] = str(
            overrides.get("forge_market_async_rollup")
            or overrides.get("FORGE_MARKET_ASYNC_ROLLUP")
            or "1"
        )
        env["FORGE_MARKET_HARVEST_DERIVE_ON_UPLOAD"] = str(
            overrides.get("forge_market_harvest_derive_on_upload")
            or overrides.get("FORGE_MARKET_HARVEST_DERIVE_ON_UPLOAD")
            or "0"
        )
        env["FORGE_MARKET_STUDIO_PRIORITY_WORKERS"] = str(
            overrides.get("forge_market_studio_priority_workers")
            or overrides.get("FORGE_MARKET_STUDIO_PRIORITY_WORKERS")
            or "8"
        )
    for src, dst in alias.items():
        raw = overrides.get(src)
        if raw is None:
            raw = overrides.get(dst)
        if raw is None:
            continue
        if dst == "FORGE_MARKET_RUN_SCHEMA_MIGRATE":
            if isinstance(raw, bool):
                env[dst] = "1" if raw else "0"
            else:
                val = str(raw).strip()
                if val.lower() in ("1", "true", "yes", "on"):
                    env[dst] = "1"
                elif val.lower() in ("0", "false", "no", "off"):
                    env[dst] = "0"
                elif val:
                    env[dst] = val
            continue
        if dst in {
            "FORGE_MARKET_PAUSE_SCHEDULER",
            "FORGE_MARKET_SKIP_BUILD",
            "FORGE_MARKET_SKIP_UI_BUILD",
            "FORGE_MARKET_SKIP_GIT_SYNC",
            "FORGE_MARKET_GIT_HARD_RESET",
            "FORGE_MARKET_SKIP_BACKUP",
        }:
            if isinstance(raw, bool):
                env[dst] = "1" if raw else "0"
            else:
                val = str(raw).strip().lower()
                if val in ("1", "true", "yes", "on"):
                    env[dst] = "1"
                elif val in ("0", "false", "no", "off"):
                    env[dst] = "0"
                elif val:
                    env[dst] = str(raw).strip()
            continue
        val = str(raw).strip()
        if val:
            env[dst] = val
    if "verify_suites" in overrides and overrides.get("verify_suites") is not None:
        raw_suites = overrides.get("verify_suites")
        if isinstance(raw_suites, list):
            env["FORGE_MARKET_VERIFY_SUITES"] = json.dumps([str(s) for s in raw_suites if str(s).strip()])
        elif isinstance(raw_suites, str) and raw_suites.strip():
            env["FORGE_MARKET_VERIFY_SUITES"] = raw_suites.strip()


def _rollout_service_id(env: dict[str, str]) -> str:
    sid, _ = rollout_identity(env.get("FORGE_MARKET_ENV", "prod"))
    return sid


def rollout_log_path(*, env: dict[str, str] | None = None) -> Path:
    env = env or _rollout_env()
    raw = str(env.get("FLEET_FORGE_MARKET_STUDIO_ROLLOUT_LOG", "") or "").strip()
    if raw:
        return Path(raw)
    sid = _rollout_service_id(env)
    return rollout_status.LOG_DIR / f"{sid}.log"


def _log_tail(log_path: Path, *, lines: int = 80) -> str:
    if not log_path.is_file():
        return ""
    text = log_path.read_text(encoding="utf-8", errors="replace")
    parts = text.splitlines()
    return "\n".join(parts[-lines:])


def _record_rollout_failure(
    env: dict[str, str],
    log_path: Path,
    *,
    failed_step: str,
    error: str,
) -> dict[str, Any]:
    sid = _rollout_service_id(env)
    status_path = rollout_status.STATUS_DIR / f"{sid}.json"
    if status_path.is_file():
        try:
            existing = json.loads(status_path.read_text(encoding="utf-8"))
            if isinstance(existing, dict) and existing.get("failed"):
                return rollout_status.read_rollout_status(sid)
        except (OSError, json.JSONDecodeError):
            pass
    rollout_status.write_rollout_failure(
        sid,
        failed_step=failed_step,
        error=error,
        log_tail=_log_tail(log_path),
    )
    return rollout_status.read_rollout_status(sid)


def read_rollout_log(*, max_bytes: int = 16000) -> dict[str, Any]:
    p = rollout_log_path()
    if not p.is_file():
        return {"ok": True, "log_path": str(p), "log": "", "exists": False}
    data = p.read_bytes()
    if len(data) > max_bytes:
        data = data[-max_bytes:]
    return {
        "ok": True,
        "log_path": str(p),
        "exists": True,
        "log": data.decode("utf-8", errors="replace"),
    }


def _rollout_script(repo_root: Path) -> Path:
    from fleet_server import repo_root as fleet_roots

    _root, script = fleet_roots.resolve_rollout_script(
        fleet_roots.MARKET_STUDIO_ROLLOUT_SCRIPT,
        runtime=repo_root,
    )
    return script


def _rollout_cwd(repo_root: Path) -> Path:
    from fleet_server import repo_root as fleet_roots

    root, _ = fleet_roots.resolve_rollout_script(
        fleet_roots.MARKET_STUDIO_ROLLOUT_SCRIPT,
        runtime=repo_root,
    )
    return root


def schedule_rollout(repo_root: Path, *, overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    script = _rollout_script(repo_root)
    rollout_cwd = _rollout_cwd(repo_root)
    env = _rollout_env(overrides)
    log_path = rollout_log_path(env=env)
    service_id = _rollout_service_id(env)
    env_id = rollout_slot.normalize_env_id(env.get("FORGE_MARKET_ENV", "prod"))
    holder = rollout_slot.new_legacy_holder()
    acquired = rollout_slot.try_acquire(
        service_id,
        holder,
        environment=env_id,
        holder_kind="legacy",
    )
    if not acquired.get("ok"):
        return acquired
    log_path.parent.mkdir(parents=True, exist_ok=True)

    def _run() -> None:
        time.sleep(0.5)
        rc = 1
        try:
            try:
                with log_path.open("a", encoding="utf-8") as fh:
                    fh.write(f"\n--- rollout {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} ---\n")
                    fh.flush()
                    r = subprocess.run(
                        ["bash", str(script)],
                        cwd=str(rollout_cwd),
                        env=env,
                        stdout=fh,
                        stderr=subprocess.STDOUT,
                        timeout=int(env.get("FLEET_FORGE_MARKET_STUDIO_ROLLOUT_TIMEOUT_SEC", "1800")),
                        stdin=subprocess.DEVNULL,
                        check=False,
                    )
                    rc = int(r.returncode)
            except subprocess.TimeoutExpired as exc:
                with log_path.open("a", encoding="utf-8") as fh:
                    fh.write(f"rollout failed: timeout after {exc.timeout}s\n")
                _record_rollout_failure(
                    env,
                    log_path,
                    failed_step="timeout",
                    error=f"rollout_timeout after {exc.timeout}s",
                )
                return
            except (OSError, subprocess.SubprocessError) as exc:
                with log_path.open("a", encoding="utf-8") as fh:
                    fh.write(f"rollout failed: {exc}\n")
                _record_rollout_failure(
                    env,
                    log_path,
                    failed_step="launcher",
                    error=str(exc)[:800],
                )
                return
            if rc != 0:
                _record_rollout_failure(
                    env,
                    log_path,
                    failed_step="rollout_script",
                    error=f"rollout script exited with code {rc}",
                )
        finally:
            rollout_slot.release(service_id, holder)

    threading.Thread(target=_run, daemon=True).start()
    return {
        "ok": True,
        "scheduled": True,
        "service_id": service_id,
        "script": str(script),
        "log_path": str(log_path),
        "overrides": {k: env.get(k) for k in _ROLLOUT_ENV_KEYS if env.get(k)},
        "note": (
            "Rollout runs in background; poll "
            f"GET /v1/managed-services/{service_id}/maintenance-status for progress and failures."
        ),
    }


def run_rollout_sync(repo_root: Path, *, timeout_sec: int = 1800, overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    script = _rollout_script(repo_root)
    rollout_cwd = _rollout_cwd(repo_root)
    env = _rollout_env(overrides)
    log_path = rollout_log_path(env=env)
    service_id = _rollout_service_id(env)
    env_id = rollout_slot.normalize_env_id(env.get("FORGE_MARKET_ENV", "prod"))
    holder = rollout_slot.new_legacy_holder()
    acquired = rollout_slot.try_acquire(
        service_id,
        holder,
        environment=env_id,
        holder_kind="legacy",
    )
    if not acquired.get("ok"):
        return acquired
    try:
        try:
            r = subprocess.run(
                ["bash", str(script)],
                cwd=str(rollout_cwd),
                env=env,
                capture_output=True,
                text=True,
                timeout=timeout_sec,
                stdin=subprocess.DEVNULL,
            )
        except subprocess.TimeoutExpired as exc:
            with log_path.open("a", encoding="utf-8") as fh:
                fh.write(f"rollout failed: timeout after {exc.timeout}s\n")
            status = _record_rollout_failure(
                env,
                log_path,
                failed_step="timeout",
                error=f"rollout_timeout after {exc.timeout}s",
            )
            return {
                "ok": False,
                "error": "rollout_timeout",
                "timeout_sec": timeout_sec,
                "service_id": service_id,
                "maintenance_status": status,
            }
        out: dict[str, Any] = {
            "ok": r.returncode == 0,
            "returncode": r.returncode,
            "stdout": (r.stdout or "")[-16000:],
            "stderr": (r.stderr or "")[-8000:],
            "overrides": {k: env.get(k) for k in _ROLLOUT_ENV_KEYS if env.get(k)},
            "service_id": service_id,
            "log_path": str(log_path),
        }
        if r.returncode != 0:
            with log_path.open("a", encoding="utf-8") as fh:
                fh.write(f"rollout failed: script exit {r.returncode}\n")
                if r.stdout:
                    fh.write(r.stdout[-4000:])
                if r.stderr:
                    fh.write(r.stderr[-4000:])
            out["maintenance_status"] = _record_rollout_failure(
                env,
                log_path,
                failed_step="rollout_script",
                error=f"rollout script exited with code {r.returncode}",
            )
        else:
            out["maintenance_status"] = rollout_status.read_rollout_status(service_id)
        return out
    finally:
        rollout_slot.release(service_id, holder)
