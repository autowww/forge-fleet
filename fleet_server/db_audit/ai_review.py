"""Optional AI opinion on a deterministic finding, through Open WebUI.

The catalog decides which rules may be reviewed. Models get numbers and opaque ids only, pick
from fixed options, and their answer must pass ``validate_advice``. Nothing here can change a
verdict, level, threshold or coverage.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Callable

from fleet_server.db_audit.advice import validate_advice
from fleet_server.db_audit.catalog import load_registry
from fleet_server.db_audit.schema_version import write_json

PREFERENCES = ("auto", "gpt", "gemini")
LABELS = {"gpt": "ChatGPT", "gemini": "Gemini"}
KEEP = 300
BUDGET_S = 600
_LOCK = threading.Lock()
_ACTIVE: set[str] = set()
_SLOTS = threading.BoundedSemaphore(2)

ChatFn = Callable[[str, list[dict[str, str]]], str]

PLAYBOOK: dict[str, dict[str, dict[str, str]]] = {
    "CAT-009": {
        "options": {
            "A": "Check whether a build is still running or was interrupted",
            "B": "Plan a rebuild and prove the lookup plan on a clone first",
            "C": "Confirm nothing depends on the index and propose retiring it",
        },
    },
    "CAT-010": {
        "options": {
            "A": "Collect usage over a full business cycle before proposing anything",
            "B": "Rehearse keeping one index per group on a clone and compare plans",
            "C": "Keep the duplicates and record the reason",
        },
    },
    "FLT-006": {
        "options": {
            "A": "Treat the change as an unplanned deployment and trace its origin",
            "B": "Confirm it was an approved release and move the baseline",
            "C": "Wait for the rollout to finish and audit again",
        },
    },
    "PG-006": {
        "options": {
            "A": "Review transaction lock order from sanitized traces",
            "B": "Look for overlapping background jobs first",
            "C": "Keep watching, the rate is low",
        },
    },
}


class Limited(RuntimeError):
    def __init__(self, retry_after: int) -> None:
        super().__init__("usage_limit")
        self.retry_after = retry_after


# ── Settings ────────────────────────────────────────────────


def _settings_path(data_dir: Path) -> Path:
    return data_dir / "etc" / "db-audit-ai.json"


def _settings(data_dir: Path) -> dict[str, Any]:
    try:
        doc = json.loads(_settings_path(data_dir).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return doc if isinstance(doc, dict) else {}


def _api_key(data_dir: Path) -> tuple[str, str]:
    env = (os.environ.get("FORGE_LLM_OPENWEBUI_API_KEY") or "").strip()
    if env:
        return env, "environment"
    saved = str(_settings(data_dir).get("api_key") or "").strip()
    return (saved, "saved") if saved else ("", "none")


def models() -> dict[str, str]:
    return {
        "gpt": (os.environ.get("FORGE_DB_AUDIT_GPT_MODEL") or "granite-chatgpt-primary").strip(),
        "gemini": (os.environ.get("FORGE_DB_AUDIT_GEMINI_MODEL") or "granite-gemini-primary").strip(),
    }


def save_settings(data_dir: Path, body: dict[str, Any]) -> dict[str, Any]:
    extra = set(body) - {"preference", "api_key"}
    if extra:
        raise ValueError("unsupported_field:" + ",".join(sorted(extra)))
    doc = _settings(data_dir)
    if "preference" in body:
        if body["preference"] not in PREFERENCES:
            raise ValueError("invalid_preference")
        doc["preference"] = body["preference"]
    if "api_key" in body:
        key = str(body["api_key"] or "").strip()
        if key and (len(key) > 400 or not key.isascii() or not key.isprintable() or " " in key):
            raise ValueError("invalid_api_key")
        doc["api_key"] = key
    write_json(_settings_path(data_dir), doc)
    return public_state(data_dir)


# ── Review log ──────────────────────────────────────────────


def _log_path(data_dir: Path) -> Path:
    return data_dir / "db-audit" / "ai-reviews.json"


def list_reviews(data_dir: Path) -> list[dict[str, Any]]:
    try:
        rows = json.loads(_log_path(data_dir).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    for row in rows:
        if row["state"] == "running" and row["id"] not in _ACTIVE:
            row.update(state="failed", error="interrupted")
    return rows


def _save(data_dir: Path, review: dict[str, Any]) -> None:
    with _LOCK:
        rows = [row for row in list_reviews(data_dir) if row["id"] != review["id"]]
        rows.append(review)
        rows.sort(key=lambda row: row["created"], reverse=True)
        write_json(_log_path(data_dir), rows[:KEEP])


def provider_stats(reviews: list[dict[str, Any]], now: float | None = None) -> dict[str, dict[str, Any]]:
    now = now or time.time()
    out = {name: {"used_24h": 0, "failed_1h": 0, "running": 0, "cooldown_until": 0.0, "last_used": 0.0} for name in LABELS}
    for review in reviews:
        for item in review.get("attempts") or []:
            row = out.get(item["provider"])
            if row is None:
                continue
            at = item["at"]
            row["last_used"] = max(row["last_used"], at)
            if item["outcome"] == "running":
                row["running"] += review["state"] == "running"
            if now - at < 86400:
                row["used_24h"] += 1
            if item["outcome"] not in {"ok", "running"} and now - at < 3600:
                row["failed_1h"] += 1
            if item["outcome"] == "limited":
                row["cooldown_until"] = max(row["cooldown_until"], at + item.get("retry_after", 3600))
    return out


def provider_order(preference: str, stats: dict[str, dict[str, Any]], now: float | None = None) -> list[str]:
    """Automatic order: not rate limited, least busy, fewest recent failures, least used today."""
    now = now or time.time()

    def load(name: str) -> tuple[Any, ...]:
        row = stats[name]
        return (row["cooldown_until"] > now, row["running"], row["failed_1h"], row["used_24h"], row["last_used"], name)

    order = sorted(stats, key=load)
    if preference in stats:
        order.sort(key=lambda name: name != preference)
    return order


def public_state(data_dir: Path) -> dict[str, Any]:
    key, source = _api_key(data_dir)
    reviews = list_reviews(data_dir)
    stats = provider_stats(reviews)
    return {
        "ok": True,
        "configured": bool(key),
        "key_source": source,
        "preference": _settings(data_dir).get("preference") or "auto",
        "next": provider_order("auto", stats)[0],
        "providers": [
            {"id": name, "label": LABELS[name], "model": model, **stats[name]} for name, model in models().items()
        ],
        "reviews": reviews[:100],
    }


# ── Packet ──────────────────────────────────────────────────


def build_packet(result: dict[str, Any]) -> dict[str, Any]:
    """Names never enter the packet: only catalog text, numbers and ids made up here."""
    rule = load_registry()[result["rule"]]
    options = PLAYBOOK.get(rule["id"], {}).get("options") or {
        "A": rule["proposal"],
        "B": "Collect another sample before acting",
        "C": "Accept the current state and record the reason",
    }
    facts = {
        "F1": f"Measured value {int(result['value'])}",
        "F2": f"Flagged when the value is {rule['predicate']}",
    }
    for item in result.get("objects") or []:
        nums = item.get("nums")
        if not nums or len(facts) >= 12:
            continue
        text = ", ".join(f"{key} {' / '.join(str(int(v)) for v in vals)}" for key, vals in sorted(nums.items()))
        facts[f"F{len(facts) + 1}"] = f"Group {len(facts) - 1}: {text}"
    return {
        "case": f"{rule['id']}-{hashlib.sha256(result['subject'].encode()).hexdigest()[:8]}",
        "measure": rule["measure"],
        "options": options,
        "facts": facts,
        "allowed_checks": {
            "V1": rule["verify"],
            "V2": "Run the audit again and compare the two samples",
            "V3": "Ask the owner about planned changes",
        },
    }


def _messages(packet: dict[str, Any]) -> list[dict[str, str]]:
    system = (
        "You give a second opinion on one database audit finding. The verdict is already decided and you cannot change it. "
        "Choose between the listed options using only the listed facts. Reply with one JSON object and nothing else. "
        'Keys, all required: "case" (copy it), "choice" (an option id, or "hold" if the facts are not enough), '
        '"refs" (1 to 8 fact ids you relied on), "alternative" (another option id, or "none"), '
        '"rationale" and "uncertainty" (plain sentences, at most 350 characters each), "next_check" (one id from allowed_checks). '
        "In the two sentences do not write commands, code, links, line breaks or any of these characters: < > ; { } $ `. "
        "Also avoid these words there: select, insert, update, truncate, grant, drop, alter, delete, create, vacuum, reindex, execute, exec."
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": json.dumps(packet, sort_keys=True)}]


def _json_object(text: str) -> str:
    start, end = text.find("{"), text.rfind("}")
    return text[start : end + 1] if 0 <= start < end else text


# ── Transport ───────────────────────────────────────────────


def _request(url: str, key: str, body: dict[str, Any] | None, timeout: float) -> dict[str, Any]:
    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8") if body is not None else None,
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "forge-fleet-db-audit",
        },
        method="POST" if body is not None else "GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            doc = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 429:
            raise Limited(3600) from exc
        raise RuntimeError("key_rejected" if exc.code in {401, 403} else f"http_{exc.code}") from exc
    except (OSError, ValueError) as exc:
        raise RuntimeError("unreachable") from exc
    if not isinstance(doc, dict):
        raise RuntimeError("bad_response")
    return doc


def openwebui_chat(key: str) -> ChatFn:
    """Submit a completion job and poll it; the job API outlasts the proxy timeout."""
    base = (os.environ.get("FORGE_LLM_OPENWEBUI_BASE_URL") or "https://webui.forgedc.net").strip().rstrip("/")
    if not base.startswith(("https://", "http://127.0.0.1")):
        raise RuntimeError("insecure_base_url")

    def chat(model: str, messages: list[dict[str, str]]) -> str:
        url = f"{base}/api/forge/completions"
        job = _request(url, key, {"model": model, "messages": messages, "stream": False}, 30)
        job_id = str(job.get("id") or "")
        if not job_id:
            raise RuntimeError("bad_response")
        deadline = time.monotonic() + BUDGET_S
        while time.monotonic() < deadline:
            state = str(job.get("status") or "")
            if state == "done":
                return str(job.get("content") or "")
            if state == "limited":
                raise Limited(int(job.get("retry_after") or 3600))
            if state == "error":
                raise RuntimeError("model_error")
            time.sleep(4)
            job = _request(f"{url}/{job_id}", key, None, 30)
        raise RuntimeError("timeout")

    return chat


# ── Review ──────────────────────────────────────────────────


def start_review(
    data_dir: Path,
    result: dict[str, Any] | None,
    *,
    run_id: str,
    preference: str = "",
    force: bool = False,
    chat: ChatFn | None = None,
    wait: bool = False,
) -> dict[str, Any]:
    if result is None:
        raise ValueError("not_found")
    if result["status"] != "FINDING" or result.get("ai_route") not in {"decision", "conflict"}:
        raise ValueError("not_reviewable")
    preference = preference or _settings(data_dir).get("preference") or "auto"
    if preference not in PREFERENCES:
        raise ValueError("invalid_preference")
    if chat is None:
        key, _source = _api_key(data_dir)
        if not key:
            raise ValueError("ai_not_configured")
        chat = openwebui_chat(key)
    packet = build_packet(result)
    version = result.get("schema_version") or {}
    digest = hashlib.sha256(
        json.dumps([packet, version.get("fingerprint")], sort_keys=True).encode("utf-8")
    ).hexdigest()
    for row in list_reviews(data_dir):
        if row["packet_sha256"] != digest:
            continue
        reusable = row["state"] == "done" and not force and (preference == "auto" or row.get("provider") == preference)
        if row["state"] == "running" or reusable:
            return row
    review: dict[str, Any] = {
        "id": uuid.uuid4().hex[:16],
        "run_id": run_id,
        "rule": result["rule"],
        "subject": result["subject"],
        "schema_version": {key: version.get(key) for key in ("seq", "fingerprint")} if version else None,
        "packet": packet,
        "packet_sha256": digest,
        "preference": preference,
        "state": "running",
        "attempts": [],
        "created": time.time(),
    }
    _ACTIVE.add(review["id"])
    _save(data_dir, review)
    if wait:
        _run(data_dir, review, chat)
    else:
        snapshot = json.loads(json.dumps(review))
        threading.Thread(target=_run, args=(data_dir, review, chat), name="db-audit-ai", daemon=True).start()
        return snapshot
    return review


def _run(data_dir: Path, review: dict[str, Any], chat: ChatFn) -> None:
    try:
        with _SLOTS:
            others = [row for row in list_reviews(data_dir) if row["id"] != review["id"]]
            for provider in provider_order(review["preference"], provider_stats(others)):
                # One repeat on the same model when only the answer format was wrong.
                for _ in range(2):
                    attempt = {"provider": provider, "model": models()[provider], "outcome": "running", "at": time.time()}
                    review["attempts"].append(attempt)
                    _save(data_dir, review)
                    try:
                        text = chat(attempt["model"], _messages(review["packet"]))
                        advice = validate_advice(_json_object(text), review["packet"])
                        attempt["outcome"] = "ok"
                        review.update(state="done", provider=provider, model=attempt["model"], advice=advice)
                        return
                    except Limited as exc:
                        attempt.update(outcome="limited", retry_after=exc.retry_after)
                        break
                    except (ValueError, TypeError, KeyError) as exc:
                        attempt.update(outcome="invalid", detail=str(exc)[:80])
                    except RuntimeError as exc:
                        attempt["outcome"] = str(exc)[:80] or "failed"
                        break
                    finally:
                        attempt["seconds"] = round(time.time() - attempt["at"], 1)
            review.update(state="failed", error=review["attempts"][-1]["outcome"])
    except Exception:  # noqa: BLE001 - a background review must always reach a final state
        review.update(state="failed", error="internal_error")
    finally:
        review["finished"] = time.time()
        _save(data_dir, review)
        _ACTIVE.discard(review["id"])
