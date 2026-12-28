"""Allowlisted keys in the Fleet user's forge-market-granite.env, for Market Studio on this host.

The Market Studio rollout sources that file before ``docker compose``, and the compose file passes
these keys into the app container. Values never leave this module: reads report only whether a key
is set and a short fingerprint. Changes take effect on the next Market Studio rollout.
"""

from __future__ import annotations

import hashlib
import os
import re
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

ENV_FILENAME = "forge-market-granite.env"


def _https_url(value: str) -> bool:
    return bool(re.fullmatch(r"https://[A-Za-z0-9.-]+(:[0-9]{1,5})?/?", value))


def _cold_id(value: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z0-9._-]{1,64}", value))


def _cold_token(value: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z0-9_-]{16,200}", value))


ALLOWED_KEYS: dict[str, Callable[[str], bool]] = {
    "FORGE_ECOSYSTEM_BROKER_URL": _https_url,
    "FORGE_ECOSYSTEM_BROKER_TOKEN": lambda v: bool(re.fullmatch(r"fme_[A-Za-z0-9_-]{16,200}", v)),
    "FORGE_ECOSYSTEM_SOURCE": lambda v: v in {"auto", "broker", "git"},
    "FORGE_COLD_BASE_URL": _https_url,
    "FORGE_COLD_SPACE_ID": _cold_id,
    "FORGE_COLD_DATA_TOKEN": _cold_token,
    "FORGE_COLD_MARKET_SPACE_ID": _cold_id,
    "FORGE_COLD_MARKET_DATA_TOKEN": _cold_token,
    "FORGE_COLD_NEWS_SPACE_ID": _cold_id,
    "FORGE_COLD_NEWS_DATA_TOKEN": _cold_token,
    "FORGE_MLX_BASE_URL": _https_url,
    "FORGE_MLX_BEARER": lambda v: bool(re.fullmatch(r"[A-Za-z0-9._~+/=-]{16,200}", v)),
}
SECRET_KEYS = {
    "FORGE_ECOSYSTEM_BROKER_TOKEN",
    "FORGE_COLD_DATA_TOKEN",
    "FORGE_COLD_MARKET_DATA_TOKEN",
    "FORGE_COLD_NEWS_DATA_TOKEN",
    "FORGE_MLX_BEARER",
}

_lock = threading.Lock()


def env_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME", "").strip() or str(Path.home() / ".config")
    return Path(base) / "forge-fleet" / ENV_FILENAME


def _parse(path: Path) -> list[tuple[str | None, str]]:
    """(key or None, raw line) for every line, so unrelated lines survive a rewrite untouched."""
    if not path.is_file():
        return []
    rows: list[tuple[str | None, str]] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        stripped = line.strip()
        key = None
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key = stripped.split("=", 1)[0].strip().removeprefix("export ").strip()
        rows.append((key, line))
    return rows


def _value(line: str) -> str:
    return line.split("=", 1)[1].strip().strip("'\"")


def _describe(rows: list[tuple[str | None, str]]) -> dict[str, Any]:
    current = {key: _value(line) for key, line in rows if key in ALLOWED_KEYS}
    keys: dict[str, Any] = {}
    for key in ALLOWED_KEYS:
        if key not in current:
            keys[key] = {"set": False}
            continue
        value = current[key]
        row: dict[str, Any] = {"set": True, "fingerprint": hashlib.sha256(value.encode()).hexdigest()[:8]}
        if key not in SECRET_KEYS:
            row["value"] = value
        keys[key] = row
    return {"ok": True, "path": str(env_path()), "keys": keys, "applies_on": "next Market Studio rollout"}


def status() -> dict[str, Any]:
    return _describe(_parse(env_path()))


def update(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    to_set = body.get("set") or {}
    to_unset = body.get("unset") or []
    if not isinstance(to_set, dict) or not isinstance(to_unset, list):
        return 400, {"ok": False, "error": "bad_request", "detail": "body is {\"set\": {KEY: value}, \"unset\": [KEY]}"}
    unknown = sorted({str(k) for k in [*to_set, *to_unset]} - set(ALLOWED_KEYS))
    if unknown:
        return 400, {"ok": False, "error": "key_not_allowed", "keys": unknown, "allowed": sorted(ALLOWED_KEYS)}
    invalid = sorted(
        key
        for key, value in to_set.items()
        if not isinstance(value, str) or any(c in value for c in "\n\r\"'$`\\ ") or not ALLOWED_KEYS[key](value)
    )
    if invalid:
        return 400, {"ok": False, "error": "invalid_value", "keys": invalid}
    path = env_path()
    with _lock:
        rows = [(key, line) for key, line in _parse(path) if key not in to_set and key not in to_unset]
        rows.extend((key, f"{key}={value}") for key, value in sorted(to_set.items()))
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = path.with_name(path.name + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write("".join(line + "\n" for _, line in rows))
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
        out = _describe(rows)
    out["changed"] = sorted({*to_set, *map(str, to_unset)})
    return 200, out
