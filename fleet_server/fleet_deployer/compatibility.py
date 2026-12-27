"""Compatibility verdicts for fleet-deployer plans."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fleet_server.fleet_deployer.catalog import load_catalog
from fleet_server.fleet_deployer.inventory import inventory_payload
from fleet_server.fleet_deployer.versions import satisfies_range

RANK = {"compatible": 0, "provider_stale": 1, "breaking_change": 2, "unknown": 3}


def _worse(left: str, right: str) -> str:
    return left if RANK.get(left, 3) >= RANK.get(right, 3) else right


def _live_versions(data_dir: Path) -> dict[str, str | None]:
    inv = inventory_payload(data_dir)
    out: dict[str, str | None] = {}
    for row in inv.get("apps") or []:
        if isinstance(row, dict) and row.get("app_id"):
            ver = row.get("version")
            out[str(row["app_id"])] = str(ver) if ver else None
    return out


def evaluate(
    data_dir: Path,
    *,
    desired: dict[str, str] | None = None,
) -> dict[str, Any]:
    catalog = load_catalog(data_dir)
    live = _live_versions(data_dir)
    wanted = dict(desired or {})
    pairs: list[dict[str, Any]] = []
    verdict = "compatible"
    for app in catalog["apps"]:
        consumer = app["app_id"]
        consumer_ver = wanted.get(consumer) or live.get(consumer)
        for req in app.get("requires") or []:
            provider = req["app_id"]
            rng = req["range"]
            provider_ver = wanted.get(provider) or live.get(provider)
            if not provider_ver or not consumer_ver:
                pair_verdict = "unknown"
            else:
                sat = satisfies_range(provider_ver, rng)
                if sat is None:
                    pair_verdict = "unknown"
                elif sat:
                    pair_verdict = "compatible"
                elif provider not in wanted and consumer in wanted:
                    pair_verdict = "provider_stale"
                else:
                    pair_verdict = "breaking_change"
            pairs.append(
                {
                    "consumer": consumer,
                    "provider": provider,
                    "range": rng,
                    "consumer_version": consumer_ver,
                    "provider_version": provider_ver,
                    "verdict": pair_verdict,
                }
            )
            verdict = _worse(verdict, pair_verdict)
    return {"ok": True, "verdict": verdict, "pairs": pairs}
