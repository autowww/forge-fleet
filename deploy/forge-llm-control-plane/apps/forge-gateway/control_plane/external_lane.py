"""Open WebUI OpenAI-compatible external lane (ChatGPT / Gemini bridges)."""

from __future__ import annotations

import asyncio
import json
import os
import time
from typing import Any

import httpx

from runners.loader import load_runner_config

CHATGPT_TASKS = frozenset(
    {
        "code_generate",
        "code_repo",
        "code_complete",
        "code_review",
        "testgen",
        "reason_deep",
        "agent",
        "planner",
        "code_search",
    }
)


def external_model_for_task(task_id: str) -> str:
    cfg = load_runner_config()
    if task_id in CHATGPT_TASKS:
        return cfg.external.chatgpt_model
    return cfg.external.gemini_model


def openwebui_base_url() -> str:
    env = (os.environ.get("FORGE_LLM_OPENWEBUI_BASE_URL") or "").strip().rstrip("/")
    if env:
        return env
    cfg = load_runner_config()
    return cfg.external.openwebui_base_url.rstrip("/")


def is_external_model(model: str) -> bool:
    """ChatGPT and Gemini ids run on Mercury Open WebUI, not on host Ollama."""
    cfg = load_runner_config()
    if model in (cfg.external.chatgpt_model, cfg.external.gemini_model):
        return True
    return model.startswith(("granite-chatgpt", "granite-gemini", "chatgpt-", "gemini-"))


def openwebui_chat_url(base: str) -> str:
    root = base.rstrip("/")
    if root.endswith("/v1") or root.endswith("/api"):
        return f"{root}/chat/completions"
    return f"{root}/api/chat/completions"


def openwebui_job_url(base: str) -> str:
    root = base.rstrip("/")
    if root.endswith("/v1"):
        root = root[:-3]
    if root.endswith("/api"):
        return f"{root}/forge/completions"
    return f"{root}/api/forge/completions"


def _chat_payload(model: str, content: str, job_id: str) -> bytes:
    return json.dumps(
        {
            "id": job_id,
            "object": "chat.completion",
            "model": model,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": content},
                    "finish_reason": "stop",
                }
            ],
        }
    ).encode()


async def _poll_openwebui_job(
    client: httpx.AsyncClient,
    job_url: str,
    job_id: str,
    headers: dict[str, str],
    model: str,
    timeout: float,
) -> tuple[int, bytes, dict[str, str]]:
    deadline = time.monotonic() + timeout
    json_headers = {"content-type": "application/json"}
    while time.monotonic() < deadline:
        await asyncio.sleep(min(15.0, max(1.0, deadline - time.monotonic())))
        response = await client.get(f"{job_url}/{job_id}", headers=headers)
        if response.status_code >= 400:
            return response.status_code, response.content, json_headers
        record = response.json()
        state = str(record.get("status") or "")
        if state == "done":
            served = str(record.get("model") or model)
            return 200, _chat_payload(served, str(record.get("content") or ""), job_id), json_headers
        if state in {"error", "limited"}:
            code = 429 if state == "limited" else 502
            detail = json.dumps({"error": str(record.get("error") or state)}).encode()
            return code, detail, json_headers
    return 504, b'{"error":"openwebui completion timed out"}', json_headers


async def openai_chat_via_openwebui(
    *,
    model: str,
    body: dict[str, Any],
    timeout: float = 600.0,
) -> tuple[int, bytes, dict[str, str]]:
    base = openwebui_base_url()
    if not base:
        return 503, b'{"error":"openwebui_base_url not configured"}', {"content-type": "application/json"}
    payload = {**body, "model": model, "stream": False}
    headers: dict[str, str] = {"Content-Type": "application/json"}
    token = (os.environ.get("FORGE_LLM_OPENWEBUI_API_KEY") or "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    encoded = json.dumps(payload).encode()
    async with httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=30.0)) as client:
        started = await client.post(openwebui_job_url(base), content=encoded, headers=headers)
        if started.status_code == 202:
            record = started.json()
            job_id = str(record.get("id") or "")
            if job_id:
                return await _poll_openwebui_job(
                    client, openwebui_job_url(base), job_id, headers, model, timeout
                )
        if started.status_code not in {404, 405, 501}:
            return started.status_code, started.content, {"content-type": "application/json"}
        direct = await client.post(
            openwebui_chat_url(base),
            content=encoded,
            headers=headers,
            timeout=httpx.Timeout(timeout, connect=30.0),
        )
        return direct.status_code, direct.content, {"content-type": "application/json"}
