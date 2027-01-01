"""Per-account admission control for the web bridge.

One bridge process fronts exactly one signed-in web tab, which can only answer one
prompt at a time. ``InflightGate`` serialises prompts, bounds the waiting queue, and
applies a wall-clock timeout to each provider call so a stuck tab cannot pin the
process.

Pacing and rate-limit harness
------------------------------
``pacing_s`` (env: ``FORGE_WEB_BRIDGE_PACING_S``, default ``4``) enforces a minimum
gap between consecutive provider calls to avoid "too many requests" rapid-fire
rejections — the ecosystem uplift worker sends calls back-to-back and the ChatGPT
web account has a per-account pacing limit that is separate from the hourly quota.

``RateLimitState`` tracks hourly usage-limit windows so that, after one call hits a
429 from the provider, subsequent callers either wait out a short remaining window or
fail fast with ``ProviderRateLimited`` when the window would exceed the call timeout.
The state is persisted to a JSON sidecar file (env: ``FORGE_WEB_BRIDGE_RL_STATE_PATH``,
default ``/tmp/forge-web-bridge-rl.json``) so restarts do not lose the block window.

No playwright here — this module is unit-testable on its own.
"""

from __future__ import annotations

import json
import os
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, TypeVar

T = TypeVar("T")

REQUEST_ID_HEADER = "x-forge-request-id"


def env_int(name: str, default: int, *, minimum: int = 0) -> int:
    raw = os.getenv(name, "").strip()
    try:
        value = int(raw) if raw else default
    except ValueError:
        value = default
    return max(minimum, value)


def env_flag(name: str, default: bool) -> bool:
    raw = os.getenv(name, "").strip().lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on"}


def request_id_from(header_value: str | None) -> str:
    """Echo a sane caller-supplied id, else mint one. Never trust arbitrary bytes into logs."""
    cand = (header_value or "").strip()
    if cand and len(cand) <= 128 and all(ch.isalnum() or ch in "-_.:" for ch in cand):
        return cand
    return f"fwb_{uuid.uuid4().hex}"


class QueueFull(RuntimeError):
    pass


class ProviderTimeout(TimeoutError):
    pass


class ProviderRateLimited(RuntimeError):
    """Provider is inside a known rate-limit window; caller should retry later."""

    def __init__(self, wait_s: int, retry_after_s: int) -> None:
        super().__init__(
            f"provider rate-limited for {wait_s}s (retry_after={retry_after_s}s)"
        )
        self.wait_s = max(1, int(wait_s))
        self.retry_after_s = max(1, int(retry_after_s))


class RateLimitState:
    """In-memory (+ optional JSON file) record of a provider rate-limit window.

    Thread-safe. The JSON file is written on every ``mark()`` so that the block
    window survives a bridge process restart.
    """

    def __init__(self, *, state_path: str | None = None) -> None:
        self._lock = threading.Lock()
        self._blocked_until: float = 0.0
        self._retry_after_s: int = 0
        self._path = state_path
        if state_path:
            self._load()

    def mark(self, retry_after_s: int) -> None:
        """Record a new rate-limit window starting now (wall-clock)."""
        until = time.time() + max(60, int(retry_after_s))
        with self._lock:
            self._blocked_until = until
            self._retry_after_s = max(60, int(retry_after_s))
        self._save()

    def wait_s(self) -> float:
        """Seconds remaining in the current rate-limit window (0.0 if clear)."""
        with self._lock:
            return max(0.0, self._blocked_until - time.time())

    def retry_after_s(self) -> int:
        """The ``retry_after`` value from the most recent rate-limit mark (0 if none)."""
        with self._lock:
            return self._retry_after_s

    def _save(self) -> None:
        if not self._path:
            return
        try:
            payload = json.dumps(
                {
                    "blocked_until": self._blocked_until,
                    "retry_after_s": self._retry_after_s,
                }
            )
            with open(self._path, "w", encoding="utf-8") as fh:
                fh.write(payload)
        except Exception:
            pass

    def _load(self) -> None:
        try:
            with open(self._path, encoding="utf-8") as fh:
                data = json.load(fh)
            with self._lock:
                self._blocked_until = float(data.get("blocked_until") or 0.0)
                self._retry_after_s = int(data.get("retry_after_s") or 0)
        except Exception:
            pass


@dataclass
class GateStats:
    inflight: int
    waiting: int
    max_queue: int
    timeout_s: int
    pacing_s: float = 0.0
    rl_wait_s: float = 0.0
    rl_retry_after_s: int = 0


class InflightGate:
    """One in-flight call; at most ``max_queue`` callers waiting; each call bounded by
    ``timeout_s``.

    ``pacing_s`` adds a minimum delay between consecutive provider calls to avoid
    rapid-fire "too many requests" rejections from ChatGPT's per-account pacing limit.

    ``rl`` tracks an active usage-limit window.  After ``mark_rate_limited()`` is
    called (typically when a 429 with Retry-After arrives), subsequent calls either:

    * wait out the remaining window (when it is shorter than ``timeout_s``), or
    * raise ``ProviderRateLimited`` immediately (when waiting would exceed ``timeout_s``).
    """

    def __init__(
        self,
        *,
        max_queue: int,
        timeout_s: int,
        pacing_s: float = 0.0,
        rl: RateLimitState | None = None,
    ) -> None:
        self.max_queue = max(0, int(max_queue))
        self.timeout_s = max(1, int(timeout_s))
        self.pacing_s = max(0.0, float(pacing_s))
        self._lock = threading.Lock()
        self._state = threading.Lock()
        self._inflight = 0
        self._waiting = 0
        self._last_call_end: float = 0.0
        self.rl: RateLimitState = rl if rl is not None else RateLimitState()

    @classmethod
    def from_env(cls) -> "InflightGate":
        return cls(
            max_queue=env_int("FORGE_WEB_BRIDGE_MAX_QUEUE", 4),
            timeout_s=env_int("FORGE_WEB_BRIDGE_TIMEOUT_S", 180, minimum=1),
            pacing_s=float(os.getenv("FORGE_WEB_BRIDGE_PACING_S", "4") or "4"),
            rl=RateLimitState(
                state_path=os.getenv(
                    "FORGE_WEB_BRIDGE_RL_STATE_PATH", "/tmp/forge-web-bridge-rl.json"
                )
            ),
        )

    def stats(self) -> GateStats:
        with self._state:
            return GateStats(
                inflight=self._inflight,
                waiting=self._waiting,
                max_queue=self.max_queue,
                timeout_s=self.timeout_s,
                pacing_s=self.pacing_s,
                rl_wait_s=self.rl.wait_s(),
                rl_retry_after_s=self.rl.retry_after_s(),
            )

    def mark_rate_limited(self, retry_after_s: int) -> None:
        """Record that the provider is rate-limited for ``retry_after_s`` seconds.

        Call this when a 429 with Retry-After arrives from the provider so that
        subsequent queued requests do not waste their timeout hitting the same limit.
        """
        self.rl.mark(retry_after_s)

    def run(self, fn: Callable[[], T]) -> T:
        with self._state:
            if self._inflight + self._waiting >= self.max_queue + 1:
                raise QueueFull(f"bridge queue full (max_queue={self.max_queue})")
            self._waiting += 1
        acquired = False
        try:
            self._lock.acquire()
            acquired = True
            with self._state:
                self._waiting -= 1
                self._inflight += 1
            try:
                # ── rate-limit check ──────────────────────────────────────────
                rl_wait = self.rl.wait_s()
                if rl_wait > 0:
                    if rl_wait >= self.timeout_s:
                        raise ProviderRateLimited(int(rl_wait), self.rl.retry_after_s())
                    # Short remaining window — wait it out, then run.
                    time.sleep(rl_wait + 1.0)
                # ── pacing delay ─────────────────────────────────────────────
                if self.pacing_s > 0:
                    with self._state:
                        last_end = self._last_call_end
                    gap = self.pacing_s - (time.time() - last_end)
                    if gap > 0:
                        time.sleep(gap)
                # ── provider call ─────────────────────────────────────────────
                try:
                    return _call_with_timeout(fn, self.timeout_s)
                finally:
                    with self._state:
                        self._last_call_end = time.time()
            finally:
                with self._state:
                    self._inflight -= 1
        finally:
            if acquired:
                self._lock.release()
            else:
                with self._state:
                    self._waiting -= 1


def _call_with_timeout(fn: Callable[[], T], timeout_s: int) -> T:
    box: dict[str, Any] = {}

    def _target() -> None:
        try:
            box["value"] = fn()
        except BaseException as exc:  # propagate to caller thread
            box["error"] = exc

    worker = threading.Thread(target=_target, name="forge-web-bridge-provider", daemon=True)
    worker.start()
    worker.join(timeout_s)
    if worker.is_alive():
        raise ProviderTimeout(f"provider call exceeded {timeout_s}s")
    if "error" in box:
        raise box["error"]
    return box["value"]
