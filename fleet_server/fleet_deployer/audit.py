"""Append-only fleet-deployer audit log. Never records raw tokens."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fleet_server.fleet_deployer.paths import audit_file, state_dir


def record(data_dir: Path, event: dict[str, Any]) -> None:
    state_dir(data_dir).mkdir(parents=True, exist_ok=True)
    row = dict(event)
    row["ts"] = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    row.pop("token", None)
    row.pop("bearer", None)
    path = audit_file(data_dir)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, sort_keys=True) + "\n")
