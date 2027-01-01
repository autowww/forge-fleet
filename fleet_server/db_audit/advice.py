"""Offline structured advice validator. No model calls in v1."""

from __future__ import annotations

import json
import re
from typing import Any

from fleet_server.db_audit.catalog import _require
from fleet_server.db_audit.evaluate import unique_object

_UNSAFE = re.compile(
    r"https?://|[<>;{}$\x60]|\b(select|insert|update|truncate|grant|drop|alter|delete|create|vacuum|reindex|curl|exec|bash)\b",
    re.I,
)


def validate_advice(raw: str, packet: dict[str, Any]) -> dict[str, Any]:
    _require(isinstance(raw, str) and len(raw.encode("utf-8")) <= 4096, "size")
    parsed = json.loads(raw, object_pairs_hook=unique_object)
    _require(
        isinstance(parsed, dict)
        and set(parsed) == {"case", "choice", "refs", "alternative", "rationale", "uncertainty", "next_check"},
        "shape",
    )
    _require(parsed["case"] == packet["case"], "case")
    labels = set(packet["options"])
    _require(parsed["choice"] in labels | {"hold"}, "choice")
    _require(parsed["alternative"] in labels | {"none"} and parsed["choice"] != parsed["alternative"], "alternative")
    _require(parsed["next_check"] in packet["allowed_checks"], "unlisted check")
    refs = parsed["refs"]
    _require(
        isinstance(refs, list)
        and 0 < len(refs) <= 8
        and all(isinstance(item, str) and item in packet["facts"] for item in refs)
        and len(set(refs)) == len(refs),
        "references",
    )
    for key in ("rationale", "uncertainty"):
        text = parsed[key]
        _require(isinstance(text, str) and 1 <= len(text.strip()) <= 400 and text.isprintable(), "plain text")
        _require(_UNSAFE.search(text) is None, "unsafe text")
    return parsed
