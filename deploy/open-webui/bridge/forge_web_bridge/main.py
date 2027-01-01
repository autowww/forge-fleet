"""OpenAI-compatible HTTP bridge for Granite web-account CDP sessions."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from typing import Any

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from forge_web_bridge.catalog import openai_models_payload, resolve_requested_model
from forge_web_bridge.conversation import continues_conversation, follow_up_prompt
from forge_web_bridge.tenant_cdp import resolve_cdp_for_request, tenant_uses_selector
from forge_web_bridge.guard import (
    REQUEST_ID_HEADER,
    InflightGate,
    ProviderRateLimited,
    ProviderTimeout,
    QueueFull,
    env_flag,
    request_id_from,
)
from forge_web_bridge.routing import (
    ProviderRouter,
    equivalent_model,
    provider_of,
    _gemini_gate_from_env,
)

app = FastAPI(title="forge-web-bridge", version="0.2.0")

_gate = InflightGate.from_env()
_gemini_gate = _gemini_gate_from_env()
_router = ProviderRouter(_gate, _gemini_gate)

_models_cache: dict[str, tuple[float, list[str]]] = {}
_MODELS_CACHE_TTL = float(os.getenv("FORGE_WEB_BRIDGE_MODELS_CACHE_TTL", "120"))


class ChatMessage(BaseModel):
    role: str
    content: str | list[Any] = ""


class ChatCompletionRequest(BaseModel):
    model: str | None = None
    messages: list[ChatMessage] = Field(default_factory=list)
    stream: bool = False


def _settings() -> dict[str, str]:
    return {
        "provider": os.getenv("FORGE_WEB_BRIDGE_PROVIDER", "chatgpt").strip().lower(),
        "cdp_url": os.getenv("FORGE_WEB_BRIDGE_CDP_URL", "http://127.0.0.1:9230").strip().rstrip("/"),
        "model_id": os.getenv("FORGE_WEB_BRIDGE_MODEL_ID", "granite-web-bridge").strip(),
        "bearer": os.getenv("FORGE_WEB_BRIDGE_BEARER", "").strip(),
    }


def _bearer_required() -> bool:
    """Fail closed by default: the bridge binds 0.0.0.0 on Granite so Docker can reach it."""
    return env_flag("FORGE_WEB_BRIDGE_REQUIRE_BEARER", True)


def _check_bearer(authorization: str | None) -> None:
    expected = _settings()["bearer"]
    if not expected:
        if _bearer_required():
            raise HTTPException(
                status_code=503,
                detail="bearer_not_configured: set FORGE_WEB_BRIDGE_BEARER (or FORGE_WEB_BRIDGE_REQUIRE_BEARER=0 for loopback dev)",
            )
        return
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="missing bearer")
    got = authorization.removeprefix("Bearer ").strip()
    if got != expected:
        raise HTTPException(status_code=401, detail="invalid bearer")


def _last_user_text(messages: list[ChatMessage]) -> str:
    for msg in reversed(messages):
        if msg.role != "user":
            continue
        if isinstance(msg.content, str):
            return msg.content.strip()
        if isinstance(msg.content, list):
            parts: list[str] = []
            for block in msg.content:
                if isinstance(block, dict) and block.get("type") == "text":
                    parts.append(str(block.get("text") or ""))
            return "\n".join(parts).strip()
    return ""


def _resolve_variant(provider: str, base_id: str, model: str) -> dict[str, Any] | None:
    return resolve_requested_model(provider, base_id, model)


def _cdp_tabs_blocked(cdp_url: str) -> bool:
    """True when the signed-in tab is still on a Cloudflare check, so a scrape would stall."""
    import urllib.request

    base = cdp_url.rstrip("/")
    try:
        with urllib.request.urlopen(f"{base}/json/list", timeout=2) as response:
            rows = json.loads(response.read().decode("utf-8"))
    except (OSError, json.JSONDecodeError, ValueError):
        return False
    if not isinstance(rows, list):
        return False
    for row in rows:
        if not isinstance(row, dict) or row.get("type") != "page":
            continue
        blob = f"{row.get('url') or ''} {row.get('title') or ''}".lower()
        if "challenges.cloudflare.com" in blob or "just a moment" in blob:
            return True
    return False


def _live_web_model_labels(cfg: dict[str, str]) -> list[str]:
    import time as _time

    key = cfg["cdp_url"]
    if _cdp_tabs_blocked(key):
        return []
    now = _time.time()
    cached = _models_cache.get(key)
    if cached and (now - cached[0]) < _MODELS_CACHE_TTL:
        return cached[1]
    labels: list[str] = []
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return labels
    provider = cfg["provider"]
    try:
        with sync_playwright() as pw:
            if provider == "chatgpt":
                from forge_lcdl.playwright.connectors.chatgpt import connect_chatgpt_tab
                from forge_lcdl.playwright.connectors.web_ui_models import list_chatgpt_web_models
                from forge_lcdl.result import Err

                attached = connect_chatgpt_tab(pw, cfg["cdp_url"])
                if isinstance(attached, Err):
                    return labels
                sess = attached.value
                try:
                    labels = list_chatgpt_web_models(sess.page)
                finally:
                    sess.close_tab()
            elif provider == "gemini":
                from forge_lcdl.playwright.connectors.gemini import connect_gemini_tab
                from forge_lcdl.playwright.connectors.web_ui_models import list_gemini_web_models
                from forge_lcdl.result import Err

                attached = connect_gemini_tab(pw, cfg["cdp_url"])
                if isinstance(attached, Err):
                    return labels
                sess = attached.value
                try:
                    labels = list_gemini_web_models(sess.page)
                finally:
                    sess.close_tab()
    except Exception:
        labels = []
    _models_cache[key] = (now, labels)
    return labels


def _local_gemini(model: str) -> bool:
    """Use the ChatGPT bridge's own Chrome when Granite's Gemini CDP is not the path."""
    if not str(model or "").startswith("gemini-"):
        return False
    if _settings()["provider"] != "chatgpt":
        return False
    return os.getenv("FORGE_WEB_BRIDGE_GEMINI_LOCAL", "").strip().lower() in ("1", "true", "yes")


def _run_provider(
    prompt: str,
    *,
    model: str,
    cdp_url: str | None = None,
    continue_thread: bool = False,
    provider: str | None = None,
) -> str:
    """Playwright sync API hangs on the uvicorn thread. Run it in a child process."""
    cfg = _settings()
    cdp = (cdp_url or cfg["cdp_url"]).strip()
    payload = json.dumps(
        {
            "prompt": prompt,
            "model": model,
            "provider": provider or cfg["provider"],
            "cdp_url": cdp,
            "model_id": cfg["model_id"],
            "continue_thread": continue_thread,
        }
    )
    timeout_s = int(os.getenv("FORGE_WEB_BRIDGE_TIMEOUT_S", "150"))
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "forge_web_bridge.run_once"],
            input=payload,
            text=True,
            capture_output=True,
            timeout=timeout_s,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise HTTPException(status_code=504, detail=f"provider call exceeded {timeout_s}s") from exc
    raw = (proc.stdout or "").strip()
    try:
        parsed = json.loads(raw) if raw else {}
    except json.JSONDecodeError as exc:
        detail = (proc.stderr or raw or "bridge runner returned no result")[-500:]
        raise HTTPException(status_code=502, detail=detail) from exc
    if not parsed.get("ok"):
        detail = str(parsed.get("detail") or "").strip()
        if not detail:
            detail = (proc.stderr or "bridge runner failed").strip()[-500:]
        status = int(parsed.get("status") or 502)
        extra = {}
        if parsed.get("retry_after"):
            extra["Retry-After"] = str(int(parsed["retry_after"]))
        raise HTTPException(status_code=status, detail=detail, headers=extra)
    return str(parsed.get("text") or "").strip()


def _completion_payload(text: str, model: str, *, request_id: str | None = None) -> dict[str, Any]:
    now = int(time.time())
    return {
        "id": f"chatcmpl-{request_id or uuid.uuid4().hex}",
        "object": "chat.completion",
        "created": now,
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": text},
                "finish_reason": "stop",
            }
        ],
    }


def _stream_chunks(text: str, model: str, *, request_id: str | None = None):
    chunk_id = f"chatcmpl-{request_id or uuid.uuid4().hex}"
    created = int(time.time())
    first = {
        "id": chunk_id,
        "object": "chat.completion.chunk",
        "created": created,
        "model": model,
        "choices": [{"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}],
    }
    yield f"data: {json.dumps(first)}\n\n".encode()
    body = {
        "id": chunk_id,
        "object": "chat.completion.chunk",
        "created": created,
        "model": model,
        "choices": [{"index": 0, "delta": {"content": text}, "finish_reason": None}],
    }
    yield f"data: {json.dumps(body)}\n\n".encode()
    done = {
        "id": chunk_id,
        "object": "chat.completion.chunk",
        "created": created,
        "model": model,
        "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
    }
    yield f"data: {json.dumps(done)}\n\n".encode()
    yield b"data: [DONE]\n\n"


@app.get("/health")
def health() -> dict[str, Any]:
    cfg = _settings()
    st = _gate.stats()
    gemini_upstream = os.getenv("FORGE_WEB_BRIDGE_GEMINI_UPSTREAM", "").strip().rstrip("/")
    return {
        "ok": True,
        "provider": cfg["provider"],
        "model": cfg["model_id"],
        "cdp_url": cfg["cdp_url"],
        "bearer_configured": bool(cfg["bearer"]),
        "bearer_required": _bearer_required(),
        "inflight": st.inflight,
        "waiting": st.waiting,
        "max_queue": st.max_queue,
        "timeout_s": st.timeout_s,
        "pacing_s": st.pacing_s,
        "rl_wait_s": round(st.rl_wait_s),
        "rl_retry_after_s": st.rl_retry_after_s,
        "gemini_upstream_configured": bool(gemini_upstream),
        "routing": _router.stats(),
    }


@app.get("/v1/models")
def models(
    authorization: str | None = Header(default=None),
    x_openwebui_user_email: str | None = Header(default=None, alias="X-OpenWebUI-User-Email"),
) -> dict[str, Any]:
    _check_bearer(authorization)
    cfg = _settings()
    payload = openai_models_payload(cfg["provider"], cfg["model_id"])
    if cfg["provider"] == "chatgpt" and os.getenv("FORGE_WEB_BRIDGE_ANNOUNCE_ALL", "").strip().lower() in (
        "1",
        "true",
        "yes",
    ):
        gemini = openai_models_payload("gemini", "granite-gemini-primary")
        have = {row.get("id") for row in payload.get("data") or []}
        payload["data"] = list(payload.get("data") or []) + [
            row for row in gemini.get("data") or [] if row.get("id") not in have
        ]
        payload["data"].sort(
            key=lambda row: int((row.get("credits_per_1000000_tokens") or {}).get("burn_rank") or 999)
        )
    tenant_id = f"tenant-{cfg['provider']}"
    payload.setdefault("data", [])
    allowed = {tenant_id}
    if x_openwebui_user_email and (x_openwebui_user_email or "").strip():
        from forge_web_bridge.tenant_cdp import resolve_tenant_cdp

        hit = resolve_tenant_cdp(x_openwebui_user_email, cfg["provider"])
        if hit.get("connected"):
            allowed.add(tenant_id)
    if os.getenv("FORGE_WEB_BRIDGE_TENANT_ONLY", "").strip().lower() in ("1", "true", "yes"):
        payload["data"] = [row for row in payload.get("data") or [] if row.get("id") in allowed or str(row.get("id", "")).startswith("tenant-")]
    if x_openwebui_user_email and not any(str(row.get("id")) == tenant_id for row in payload.get("data") or []):
        payload["data"] = [row for row in payload.get("data") or [] if not str(row.get("id", "")).startswith("granite-")]
    return payload


def _gemini_upstream_url() -> str:
    return os.getenv("FORGE_WEB_BRIDGE_GEMINI_UPSTREAM", "").strip().rstrip("/")


def _call_via_gemini_upstream(prompt: str, *, model: str, messages: list[dict]) -> str:
    """Send one prompt to the Gemini bridge (upstream HTTP call, no gate).

    Raises HTTPException so the gate catches it and propagates rate-limit 429s.
    """
    upstream = _gemini_upstream_url()
    if not upstream:
        raise HTTPException(status_code=503, detail="Gemini upstream bridge not configured")
    bearer = os.getenv("FORGE_WEB_BRIDGE_GEMINI_UPSTREAM_BEARER", "").strip()
    choice = resolve_requested_model("gemini", "granite-gemini-primary", model)
    legacy = model
    ids = list((choice or {}).get("ids") or [])
    if len(ids) > 1:
        legacy = str(ids[1])
    payload = json.dumps({"model": legacy, "messages": messages, "stream": False}).encode()
    req = urllib.request.Request(
        f"{upstream}/chat/completions",
        data=payload,
        headers={
            "Authorization": f"Bearer {bearer}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=180) as response:
            data = json.loads(response.read().decode())
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:500]
        ra = exc.headers.get("Retry-After") if exc.headers else None
        extra = {"Retry-After": str(ra)} if ra and exc.code == 429 else {}
        raise HTTPException(status_code=exc.code, detail=detail or exc.reason, headers=extra) from exc
    except OSError as exc:
        raise HTTPException(status_code=503, detail=f"Gemini upstream unavailable: {exc}") from exc
    try:
        return str(data["choices"][0]["message"]["content"])
    except (KeyError, IndexError, TypeError) as exc:
        raise HTTPException(status_code=502, detail="Gemini upstream returned no message") from exc


def _extract_retry_after(exc: HTTPException) -> int:
    raw = (exc.headers or {}).get("Retry-After")
    try:
        return max(60, int(raw)) if raw else 3600
    except (TypeError, ValueError):
        return 3600


def _run_gpt_gated(
    prompt: str,
    model: str,
    cdp_url: str,
    *,
    continue_thread: bool,
    provider: str | None = None,
) -> str:
    """Run a GPT call through _gate; record rate-limit on 429; raise on error."""
    try:
        return _gate.run(
            lambda: _run_provider(prompt, model=model, cdp_url=cdp_url,
                                  continue_thread=continue_thread, provider=provider)
        )
    except (QueueFull, ProviderRateLimited, ProviderTimeout):
        raise
    except HTTPException as exc:
        if exc.status_code == 429:
            _gate.mark_rate_limited(_extract_retry_after(exc))
        raise


def _run_gemini_gated(prompt: str, model: str, messages: list[dict]) -> str:
    """Run a Gemini call through _gemini_gate; record rate-limit on 429; raise on error."""
    try:
        return _gemini_gate.run(
            lambda: _call_via_gemini_upstream(prompt, model=model, messages=messages)
        )
    except (QueueFull, ProviderRateLimited, ProviderTimeout):
        raise
    except HTTPException as exc:
        if exc.status_code == 429:
            _gemini_gate.mark_rate_limited(_extract_retry_after(exc))
        raise


def _run_routed(
    prompt: str,
    model: str,
    cdp_url: str,
    *,
    continue_thread: bool,
    messages: list[dict],
) -> tuple[str, str]:
    """Route to GPT or Gemini via the round-robin router; fall back on rate-limit.

    Returns ``(text, model_used)``.  Falls back to the other provider when the
    preferred one is rate-limited or its gate raises ``ProviderRateLimited``.
    Raises on non-rate-limit errors or when both providers fail.
    """
    preferred_idx, fallback_idx = _router.pick()
    gemini_messages = list(messages)
    if continues_conversation(messages):
        gemini_messages = [{"role": "user", "content": follow_up_prompt(messages)}]

    def _try_provider(idx: int) -> tuple[str, str]:
        if idx == 0:  # GPT
            return _run_gpt_gated(prompt, model, cdp_url, continue_thread=continue_thread), model
        else:  # Gemini
            gem_model = equivalent_model(model, to_provider="gemini") or "gemini-thinking"
            return _run_gemini_gated(prompt, gem_model, gemini_messages), gem_model

    # Try preferred provider.
    first_exc: Exception | None = None
    try:
        return _try_provider(preferred_idx)
    except ProviderRateLimited as exc:
        first_exc = exc
    except HTTPException as exc:
        if exc.status_code != 429:
            raise
        first_exc = exc
    except QueueFull as exc:
        first_exc = exc

    # Preferred is blocked; try fallback.
    try:
        return _try_provider(fallback_idx)
    except ProviderRateLimited as exc:
        raise HTTPException(
            status_code=429,
            detail=f"both GPT and Gemini are rate-limited: {exc}",
            headers={"Retry-After": str(exc.retry_after_s)},
        ) from exc
    except HTTPException as exc:
        if exc.status_code != 429:
            raise
        raise HTTPException(
            status_code=429,
            detail=f"both providers rate-limited ({first_exc}; {exc.detail})",
            headers={"Retry-After": _extract_retry_after(exc)},
        ) from exc
    except QueueFull:
        if first_exc is not None:
            raise first_exc  # type: ignore[raise]
        raise


@app.post("/v1/chat/completions")
def chat_completions(
    body: ChatCompletionRequest,
    authorization: str | None = Header(default=None),
    x_forge_request_id: str | None = Header(default=None, alias=REQUEST_ID_HEADER),
    x_openwebui_user_email: str | None = Header(default=None, alias="X-OpenWebUI-User-Email"),
):
    _check_bearer(authorization)
    request_id = request_id_from(x_forge_request_id)
    headers = {REQUEST_ID_HEADER: request_id}
    local_gemini = _local_gemini(body.model or "")
    gemini_up = _gemini_upstream_url()

    # ── Gemini model explicitly requested ─────────────────────────────────────
    # Route through _gemini_gate for pacing / rate-limit tracking.  Fall back to
    # GPT with the equivalent model when Gemini is rate-limited.
    if not local_gemini and (body.model or "").startswith("gemini-") and _settings()["provider"] == "chatgpt":
        if not gemini_up:
            raise HTTPException(
                status_code=503,
                detail="Gemini upstream bridge not configured (set FORGE_WEB_BRIDGE_GEMINI_UPSTREAM)",
                headers=headers,
            )
        prompt = _last_user_text(body.messages)
        if not prompt:
            raise HTTPException(status_code=400, detail="messages must include a user prompt", headers=headers)
        messages = [item.model_dump() for item in body.messages]
        if continues_conversation(messages):
            messages = [{"role": "user", "content": follow_up_prompt(messages)}]
        model_used = body.model or "gemini-thinking"
        try:
            text = _run_gemini_gated(prompt, model_used, messages)
        except (ProviderRateLimited, HTTPException) as exc:
            # Gemini rate-limited → fall back to GPT equivalent
            status = getattr(exc, "status_code", 429) if isinstance(exc, HTTPException) else 429
            if status != 429:
                if isinstance(exc, HTTPException):
                    exc.headers = {**(exc.headers or {}), **headers}
                raise
            gpt_model = equivalent_model(model_used, to_provider="chatgpt") or "chatgpt-6-astra-medium"
            cfg = _settings()
            try:
                text = _run_gpt_gated(prompt, gpt_model, cfg["cdp_url"], continue_thread=False)
                model_used = gpt_model
            except (ProviderRateLimited, HTTPException, QueueFull, ProviderTimeout) as fb_exc:
                ra = getattr(exc, "retry_after_s", None) or _extract_retry_after(exc) if isinstance(exc, (ProviderRateLimited, HTTPException)) else 3600
                raise HTTPException(
                    status_code=429,
                    detail=f"Gemini and GPT fallback both unavailable: {fb_exc}",
                    headers={**headers, "Retry-After": str(ra)},
                ) from fb_exc
        except QueueFull as exc:
            raise HTTPException(status_code=429, detail=str(exc), headers={**headers, "Retry-After": "5"})
        except ProviderTimeout as exc:
            raise HTTPException(status_code=504, detail=str(exc), headers=headers)
        if body.stream:
            return StreamingResponse(
                _stream_chunks(text, model_used, request_id=request_id),
                media_type="text/event-stream", headers=headers,
            )
        return JSONResponse(_completion_payload(text, model_used, request_id=request_id), headers=headers)

    # ── Prompt extraction for GPT / local-gemini paths ─────────────────────────
    prompt = _last_user_text(body.messages)
    if not prompt:
        raise HTTPException(status_code=400, detail="messages must include a user prompt", headers=headers)
    model = body.model or _settings()["model_id"]
    cfg = _settings()

    # ── Tenant path (no routing changes) ──────────────────────────────────────
    use_tenant = tenant_uses_selector(model) or os.getenv("FORGE_WEB_BRIDGE_TENANT_ONLY", "").strip().lower() in (
        "1",
        "true",
        "yes",
    )
    if use_tenant and not (x_openwebui_user_email or "").strip():
        raise HTTPException(
            status_code=403,
            detail="Sign in to Open WebUI with Google, then connect ChatGPT or Gemini in Lenses /setup.",
            headers=headers,
        )
    cdp_url = cfg["cdp_url"]
    if use_tenant or tenant_uses_selector(model):
        cdp_url, err = resolve_cdp_for_request(
            user_email=x_openwebui_user_email,
            model=model,
            default_provider=cfg["provider"],
            default_cdp=cfg["cdp_url"],
        )
        if err:
            raise HTTPException(status_code=403, detail=err, headers=headers)

    # ── GPT path with round-robin routing + Gemini fallback ───────────────────
    continue_thread = continues_conversation([item.model_dump() for item in body.messages])
    messages = [item.model_dump() for item in body.messages]
    model_used = model
    try:
        if gemini_up and not local_gemini and not use_tenant:
            text, model_used = _run_routed(prompt, model, cdp_url,
                                           continue_thread=continue_thread, messages=messages)
        else:
            text = _run_gpt_gated(prompt, model, cdp_url,
                                  continue_thread=continue_thread,
                                  provider="gemini" if local_gemini else None)
    except QueueFull as exc:
        raise HTTPException(status_code=429, detail=str(exc), headers={**headers, "Retry-After": "5"})
    except ProviderRateLimited as exc:
        raise HTTPException(
            status_code=429, detail=str(exc),
            headers={**headers, "Retry-After": str(exc.retry_after_s)},
        )
    except ProviderTimeout as exc:
        raise HTTPException(status_code=504, detail=str(exc), headers=headers)
    except HTTPException as exc:
        exc.headers = {**(exc.headers or {}), **headers}
        raise

    if body.stream:
        return StreamingResponse(
            _stream_chunks(text, model_used, request_id=request_id),
            media_type="text/event-stream", headers=headers,
        )
    return JSONResponse(_completion_payload(text, model_used, request_id=request_id), headers=headers)


def main() -> None:
    import uvicorn

    host = os.getenv("FORGE_WEB_BRIDGE_LISTEN_HOST", "127.0.0.1")
    port = int(os.getenv("FORGE_WEB_BRIDGE_LISTEN_PORT", "9240"))
    uvicorn.run(app, host=host, port=port, log_level="info")

