"""On-disk locations for fleet-deployer state."""

from __future__ import annotations

from pathlib import Path


def etc_dir(data_dir: Path) -> Path:
    return Path(data_dir).resolve() / "etc" / "fleet-deployer"


def state_dir(data_dir: Path) -> Path:
    return Path(data_dir).resolve() / "fleet-deployer"


def catalog_file(data_dir: Path) -> Path:
    return etc_dir(data_dir) / "apps.json"


def plans_dir(data_dir: Path) -> Path:
    return state_dir(data_dir) / "plans"


def slots_dir(data_dir: Path) -> Path:
    return state_dir(data_dir) / "slots"


def runtime_dir(data_dir: Path, app_id: str) -> Path:
    return state_dir(data_dir) / "runtime" / app_id


def audit_file(data_dir: Path) -> Path:
    return state_dir(data_dir) / "audit.jsonl"
