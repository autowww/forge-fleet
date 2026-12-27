"""Version parse and range checks for fleet-deployer compatibility."""

from __future__ import annotations

import re
from typing import Any

_SEMVER = re.compile(r"^v?(\d+)(?:\.(\d+))?(?:\.(\d+))?")


def parse_version(raw: str | None) -> tuple[int, int, int] | None:
    text = str(raw or "").strip()
    if not text:
        return None
    m = _SEMVER.match(text)
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2) or 0), int(m.group(3) or 0))


def _cmp(left: tuple[int, int, int], right: tuple[int, int, int]) -> int:
    return (left > right) - (left < right)


def satisfies_range(version: str | None, spec: str | None) -> bool | None:
    parsed = parse_version(version)
    if parsed is None or not spec:
        return None
    tokens = [t for t in str(spec).split() if t.strip()]
    if not tokens:
        return None
    for token in tokens:
        op = "=="
        value = token
        for candidate in (">=", "<=", "==", ">", "<"):
            if token.startswith(candidate):
                op = candidate
                value = token[len(candidate) :]
                break
        other = parse_version(value)
        if other is None:
            return None
        c = _cmp(parsed, other)
        ok = {
            "==": c == 0,
            ">=": c >= 0,
            "<=": c <= 0,
            ">": c > 0,
            "<": c < 0,
        }[op]
        if not ok:
            return False
    return True


def version_payload(version: str | None, sha: str | None = None) -> dict[str, Any]:
    return {"version": version or None, "git_sha": sha or None}
