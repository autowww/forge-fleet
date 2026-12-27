"""Docker image and builder-cache inventory for cleanup review dialogs."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
from datetime import datetime, timezone
from typing import Any, Callable

DockerRunner = Callable[[list[str], float], tuple[bool, str]]

_SIZE_RE = re.compile(r"([\d.]+)\s*([KMGT]?I?B)", re.IGNORECASE)
_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_CACHE_TTL_S = 30.0


def _default_run(args: list[str], timeout: float = 120.0) -> tuple[bool, str]:
    if shutil.which("docker") is None:
        return False, "docker_not_found"
    try:
        proc = subprocess.run(
            ["docker", *args],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired) as ex:
        return False, str(ex)[:800]
    if proc.returncode != 0:
        return False, (proc.stderr or proc.stdout or "docker_failed")[:800]
    return True, (proc.stdout or "").strip()


def parse_size_token(token: str) -> int | None:
    text = str(token or "").strip()
    if not text or text in {"0", "0B", "—", "-"}:
        return 0 if text in {"0", "0B"} else None
    match = _SIZE_RE.search(text.replace(",", ""))
    if not match:
        return None
    value = float(match.group(1))
    unit = match.group(2).upper().replace("I", "")
    mult = {"B": 1, "KB": 1024, "MB": 1024**2, "GB": 1024**3, "TB": 1024**4}.get(unit, 1)
    return int(value * mult)


def parse_docker_time(raw: str) -> float | None:
    text = str(raw or "").strip()
    if not text:
        return None
    cleaned = text.replace(" UTC", "").strip()
    for fmt in (
        "%Y-%m-%d %H:%M:%S %z",
        "%Y-%m-%dT%H:%M:%SZ",
        "%Y-%m-%dT%H:%M:%S%z",
    ):
        try:
            parsed = datetime.strptime(cleaned, fmt)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.timestamp()
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _iso(ts: float | None) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _short_id(image_id: str) -> str:
    text = str(image_id or "").strip()
    if text.startswith("sha256:"):
        text = text[7:]
    return text[:12]


def _ids_match(left: str, right: str) -> bool:
    a = _short_id(left)
    b = _short_id(right)
    if not a or not b:
        return False
    return a.startswith(b) or b.startswith(a) or str(left).strip() == str(right).strip()


def _parse_json_lines(raw: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for line in (raw or "").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            parsed = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            rows.append(parsed)
    return rows


def _container_usage(run: DockerRunner) -> dict[str, Any]:
    ok, out = run(["ps", "-a", "--no-trunc", "--format", "{{json .}}"], 60.0)
    running_ids: set[str] = set()
    last_used: dict[str, float] = {}
    containers_by_image: dict[str, list[dict[str, str]]] = {}
    if not ok:
        return {
            "ok": False,
            "error": out,
            "running_ids": running_ids,
            "last_used": last_used,
            "containers_by_image": containers_by_image,
        }
    for row in _parse_json_lines(out):
        image_id = str(row.get("ImageID") or row.get("Image") or "").strip()
        state = str(row.get("State") or "").strip().lower()
        created = parse_docker_time(str(row.get("CreatedAt") or row.get("Created") or ""))
        name = str(row.get("Names") or row.get("Name") or "").strip()
        if not image_id:
            continue
        key = _short_id(image_id)
        containers_by_image.setdefault(key, []).append(
            {"name": name, "state": state, "image_id": image_id}
        )
        if created is not None:
            prev = last_used.get(key)
            if prev is None or created > prev:
                last_used[key] = created
        if state == "running":
            running_ids.add(key)
            running_ids.add(image_id)
    return {
        "ok": True,
        "running_ids": running_ids,
        "last_used": last_used,
        "containers_by_image": containers_by_image,
    }


def _image_in_use(image_id: str, running_ids: set[str]) -> bool:
    key = _short_id(image_id)
    if key in running_ids or image_id in running_ids:
        return True
    return any(_ids_match(image_id, rid) for rid in running_ids)


def list_docker_images(
    *,
    until_hours: float = 168.0,
    unused_all: bool = True,
    run: DockerRunner | None = None,
) -> dict[str, Any]:
    runner = run or _default_run
    ok, out = runner(["image", "ls", "-a", "--no-trunc", "--format", "{{json .}}"], 120.0)
    if not ok:
        return {"ok": False, "error": out, "images": [], "candidates": []}
    usage = _container_usage(runner)
    cutoff = time.time() - max(0.0, float(until_hours)) * 3600.0
    images: list[dict[str, Any]] = []
    candidates: list[dict[str, Any]] = []
    for row in _parse_json_lines(out):
        image_id = str(row.get("ID") or "").strip()
        repo = str(row.get("Repository") or "").strip()
        tag = str(row.get("Tag") or "").strip()
        created_raw = str(row.get("CreatedAt") or "")
        created_ts = parse_docker_time(created_raw)
        size_bytes = parse_size_token(str(row.get("Size") or ""))
        dangling = repo in {"", "<none>"} or tag in {"", "<none>"}
        key = _short_id(image_id)
        in_use_running = _image_in_use(image_id, usage.get("running_ids") or set())
        containers = (usage.get("containers_by_image") or {}).get(key) or []
        last_used_ts = (usage.get("last_used") or {}).get(key)
        unused = not containers
        older = created_ts is not None and created_ts < cutoff
        keep_reason = ""
        purge = False
        if in_use_running:
            keep_reason = "used_by_running_container"
        elif not older:
            keep_reason = "newer_than_until"
        elif dangling:
            purge = True
        elif unused_all and unused:
            purge = True
        elif unused:
            keep_reason = "tagged_unused_not_in_dangling_mode"
        else:
            keep_reason = "referenced_by_stopped_container"
        item = {
            "id": image_id,
            "short_id": key,
            "repository": repo or "<none>",
            "tag": tag or "<none>",
            "ref": f"{repo or '<none>'}:{tag or '<none>'}",
            "size_bytes": size_bytes,
            "created_at": _iso(created_ts) or created_raw or None,
            "created_ts": created_ts,
            "last_container_used_at": _iso(last_used_ts),
            "last_container_used_unknown": last_used_ts is None,
            "dangling": dangling,
            "unused": unused,
            "in_use_running": in_use_running,
            "containers": containers,
            "purge_candidate": purge,
            "keep_reason": keep_reason,
        }
        images.append(item)
        if purge:
            candidates.append(item)
    candidates.sort(key=lambda r: int(r.get("size_bytes") or 0), reverse=True)
    return {
        "ok": True,
        "until_hours": until_hours,
        "unused_all": unused_all,
        "images": images,
        "candidates": candidates,
        "candidate_count": len(candidates),
        "candidate_bytes": sum(int(c.get("size_bytes") or 0) for c in candidates),
        "container_scan_ok": bool(usage.get("ok")),
        "container_scan_error": None if usage.get("ok") else usage.get("error"),
        "truncated": False,
    }


def list_builder_cache(*, run: DockerRunner | None = None) -> dict[str, Any]:
    runner = run or _default_run
    ok, out = runner(["buildx", "du", "--verbose"], 120.0)
    if not ok:
        ok, out = runner(["builder", "du", "--verbose"], 120.0)
    if not ok:
        return {"ok": False, "error": out, "records": [], "candidates": []}
    records: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    for line in (out or "").splitlines():
        stripped = line.strip()
        if not stripped:
            if current:
                records.append(current)
                current = None
            continue
        if stripped.lower().startswith("id:"):
            if current:
                records.append(current)
            current = {"id": stripped.split(":", 1)[1].strip()}
            continue
        if current is None:
            continue
        if ":" not in stripped:
            continue
        key, value = stripped.split(":", 1)
        key_n = key.strip().lower().replace(" ", "_")
        val = value.strip()
        if key_n in {"created_at", "created"}:
            current["created_at"] = val
            current["created_ts"] = parse_docker_time(val)
        elif key_n in {"last_used_at", "last_used", "last_accessed"}:
            current["last_used_at"] = val
            current["last_used_ts"] = parse_docker_time(val)
        elif key_n == "size":
            current["size"] = val
            current["size_bytes"] = parse_size_token(val)
        elif key_n == "reclaimable":
            current["reclaimable"] = val.lower() in {"true", "yes", "1"}
        elif key_n in {"description", "usage_count", "type", "shared"}:
            current[key_n] = val
    if current:
        records.append(current)
    candidates = [r for r in records if r.get("reclaimable")]
    return {
        "ok": True,
        "records": records,
        "candidates": candidates,
        "candidate_count": len(candidates),
        "candidate_bytes": sum(int(c.get("size_bytes") or 0) for c in candidates),
        "truncated": False,
    }


def cached_inventory(*, until_hours: float = 168.0, unused_all: bool = True) -> dict[str, Any]:
    key = f"{until_hours}:{int(bool(unused_all))}"
    now = time.monotonic()
    hit = _CACHE.get(key)
    if hit and now - hit[0] < _CACHE_TTL_S:
        return {**hit[1], "cached": True}
    images = list_docker_images(until_hours=until_hours, unused_all=unused_all)
    builder = list_builder_cache()
    payload = {"ok": bool(images.get("ok")), "images": images, "builder": builder}
    _CACHE[key] = (now, payload)
    return payload


def remove_images_by_ids(
    image_ids: list[str],
    *,
    protected_image_ids: set[str] | None = None,
    run: DockerRunner | None = None,
) -> dict[str, Any]:
    runner = run or _default_run
    ids = [str(i).strip() for i in image_ids if str(i).strip()]
    if not ids:
        return {"ok": False, "error": "reviewed_image_ids_required", "removed": []}
    usage = _container_usage(runner)
    running = set(usage.get("running_ids") or set())
    protected = set(protected_image_ids or [])
    removed: list[str] = []
    skipped: list[dict[str, str]] = []
    errors: list[dict[str, str]] = []
    for image_id in ids:
        if _image_in_use(image_id, running) or any(_ids_match(image_id, p) for p in protected):
            skipped.append({"id": image_id, "reason": "protected_or_running"})
            continue
        ok, out = runner(["image", "rm", image_id], 120.0)
        if ok:
            removed.append(image_id)
        else:
            errors.append({"id": image_id, "error": out})
    _CACHE.clear()
    return {
        "ok": not errors and not skipped,
        "removed": removed,
        "skipped": skipped,
        "errors": errors,
        "bytes_freed": None,
    }
