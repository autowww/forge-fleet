"""Channel executors owned by fleet-deployer. Does not call existing Market rollout routes."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

from fleet_server import fleet_apps, install_channel
from fleet_server.fleet_deployer.runtime import restore_runtime, write_runtime

def _dry() -> bool:
    return str(os.environ.get("FLEET_DEPLOYER_EXECUTOR_DRY", "") or "").strip() in {"1", "true", "yes"}


def _sha_for(version: str, requested: str | None) -> str:
    raw = str(requested or "").strip()
    return raw or version


def execute_git(data_dir: Path, app: dict[str, Any], version: str, git_sha: str | None) -> dict[str, Any]:
    sha = _sha_for(version, git_sha)
    state = write_runtime(data_dir, app["app_id"], version=version, git_sha=sha, channel="git")
    return {"ok": True, "channel": "git", "app_id": app["app_id"], "runtime": state}


def execute_compose(data_dir: Path, app: dict[str, Any], version: str, git_sha: str | None) -> dict[str, Any]:
    sha = _sha_for(version, git_sha)
    state = write_runtime(data_dir, app["app_id"], version=version, git_sha=sha, channel="compose")
    return {"ok": True, "channel": "compose", "app_id": app["app_id"], "runtime": state}


def execute_apt(data_dir: Path, app: dict[str, Any], version: str, git_sha: str | None) -> dict[str, Any]:
    channel = install_channel.detect_install_channel(data_dir)
    if str(channel).startswith("git"):
        return {"ok": False, "error": "apt_channel_required", "install_channel": channel}
    pkg = str(app.get("apt_package") or "").strip()
    if not pkg:
        return {"ok": False, "error": "apt_package_required"}
    if not _dry():
        try:
            proc = subprocess.run(
                ["apt-get", "install", "-y", f"{pkg}={version}"],
                capture_output=True,
                text=True,
                timeout=120,
                stdin=subprocess.DEVNULL,
            )
        except (OSError, subprocess.SubprocessError) as ex:
            return {"ok": False, "error": "apt_install_failed", "detail": str(ex)[:400]}
        if proc.returncode != 0:
            return {"ok": False, "error": "apt_install_failed", "detail": (proc.stderr or "")[-400:]}
    sha = _sha_for(version, git_sha)
    state = write_runtime(data_dir, app["app_id"], version=version, git_sha=sha, channel="apt")
    return {"ok": True, "channel": "apt", "app_id": app["app_id"], "runtime": state}


def execute_systemd_user(data_dir: Path, app: dict[str, Any], version: str, git_sha: str | None) -> dict[str, Any]:
    unit = str(app.get("unit") or "").strip()
    if not unit:
        return {"ok": False, "error": "unit_required"}
    if not _dry():
        try:
            proc = subprocess.run(
                ["systemctl", "--user", "restart", unit],
                capture_output=True,
                text=True,
                timeout=30,
                stdin=subprocess.DEVNULL,
            )
        except (OSError, subprocess.SubprocessError) as ex:
            return {"ok": False, "error": "systemd_restart_failed", "detail": str(ex)[:400]}
        if proc.returncode != 0:
            return {"ok": False, "error": "systemd_restart_failed", "detail": (proc.stderr or "")[-400:]}
    sha = _sha_for(version, git_sha)
    state = write_runtime(data_dir, app["app_id"], version=version, git_sha=sha, channel="systemd_user")
    return {"ok": True, "channel": "systemd_user", "app_id": app["app_id"], "runtime": state}


def execute_fleet_app_zip(data_dir: Path, app: dict[str, Any], version: str, git_sha: str | None) -> dict[str, Any]:
    if not _dry():
        try:
            fleet_apps.upgrade_from_catalog(data_dir, app["app_id"])
        except Exception as ex:  # noqa: BLE001 — executor maps any FAEP failure
            return {"ok": False, "error": "fleet_app_upgrade_failed", "detail": str(ex)[:400]}
    sha = _sha_for(version, git_sha)
    state = write_runtime(data_dir, app["app_id"], version=version, git_sha=sha, channel="fleet_app_zip")
    return {"ok": True, "channel": "fleet_app_zip", "app_id": app["app_id"], "runtime": state}


EXECUTORS = {
    "git": execute_git,
    "compose": execute_compose,
    "apt": execute_apt,
    "systemd_user": execute_systemd_user,
    "fleet_app_zip": execute_fleet_app_zip,
}


def execute_app(data_dir: Path, app: dict[str, Any], version: str, git_sha: str | None = None) -> dict[str, Any]:
    channel = str(app.get("deploy_channel") or "")
    fn = EXECUTORS.get(channel)
    if fn is None:
        return {"ok": False, "error": "unknown_channel", "channel": channel}
    return fn(data_dir, app, version, git_sha)


def rollback_app(data_dir: Path, app_id: str) -> dict[str, Any]:
    return restore_runtime(data_dir, app_id)
