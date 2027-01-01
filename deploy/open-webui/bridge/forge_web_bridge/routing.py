"""Provider routing: round-robin between GPT and Gemini, automatic fallback on rate-limit.

Architecture
------------
The web bridge is configured for a single primary provider (chatgpt or gemini) via
``FORGE_WEB_BRIDGE_PROVIDER``.  When ``FORGE_WEB_BRIDGE_GEMINI_UPSTREAM`` points at
a Gemini bridge, this module lets the ChatGPT bridge also route to Gemini — both as
a round-robin partner (spreading load and keeping ChatGPT's pacing limit clear) and
as a fallback when ChatGPT is rate-limited.

Model equivalence
-----------------
"Same level" pairs are defined by *capability tier* (fast, standard, high) rather
than exact credit cost, because the two model families price very differently.  The
table ``MODEL_PAIR`` maps each ChatGPT consumer alias to its Gemini equivalent and
vice-versa.  When a fallback happens the bridge swaps the model id so the caller
receives an answer at the same quality tier.

Two InflightGates
-----------------
``InflightGate`` tracks pacing delay and rate-limit windows **per provider**.  The
ChatGPT gate uses the primary env vars (``FORGE_WEB_BRIDGE_PACING_S`` etc.).  The
Gemini gate reads ``FORGE_WEB_BRIDGE_GEMINI_PACING_S`` (default 3 s) and
``FORGE_WEB_BRIDGE_GEMINI_RL_STATE_PATH``.

Round-robin
-----------
``ProviderRouter.pick()`` returns (preferred, fallback) each call, alternating the
preferred provider unless one side is in a rate-limit window (in which case the
available side is always preferred).
"""

from __future__ import annotations

import os
import threading
from typing import Any

from forge_web_bridge.guard import InflightGate, RateLimitState, env_int


# ---------------------------------------------------------------------------
# Same-level model pairs
# ---------------------------------------------------------------------------

# ChatGPT consumer alias → Gemini consumer alias (same capability tier)
_GPT_TO_GEMINI: dict[str, str] = {
    # Fast / Instant tier
    "chatgpt-6-sol-instant": "gemini-fast",
    "chatgpt-6-sol-light": "gemini-fast",
    # Standard reasoning tier
    "chatgpt-6-sol-medium": "gemini-neon-medium",
    "chatgpt-6-sol-high": "gemini-thinking",
    "chatgpt-6-sol-extra-high": "gemini-thinking",
    "chatgpt-6-sol-max": "gemini-thinking",
    "chatgpt-6-astra-light": "gemini-neon-medium",
    "chatgpt-6-astra-medium": "gemini-thinking",
    # High / Pro tier
    "chatgpt-6-astra-high": "gemini-pro",
    "chatgpt-6-astra-extra-high": "gemini-pro",
    "chatgpt-6-astra-max": "gemini-pro",
}

_GEMINI_TO_GPT: dict[str, str] = {
    "gemini-fast": "chatgpt-6-sol-instant",
    "gemini-neon-medium": "chatgpt-6-astra-light",
    "gemini-thinking": "chatgpt-6-astra-medium",
    "gemini-pro": "chatgpt-6-astra-high",
}

# Full bidirectional mapping
MODEL_PAIR: dict[str, str] = {**_GPT_TO_GEMINI, **_GEMINI_TO_GPT}


def equivalent_model(model: str, *, to_provider: str) -> str | None:
    """Return the same-level model id for ``to_provider``, or None if unknown.

    ``to_provider`` must be ``"chatgpt"`` or ``"gemini"``.
    """
    mid = (model or "").strip()
    table = _GEMINI_TO_GPT if to_provider == "chatgpt" else _GPT_TO_GEMINI
    # Direct lookup first.
    if mid in table:
        return table[mid]
    # Also accept base IDs like "granite-chatgpt-primary" or "granite-gemini-primary".
    if mid.startswith("granite-chatgpt"):
        if to_provider == "gemini":
            return "gemini-thinking"
        return None
    if mid.startswith("granite-gemini"):
        if to_provider == "chatgpt":
            return "chatgpt-6-astra-medium"
        return None
    return None


def provider_of(model: str) -> str:
    """Guess the provider for a model id (``"chatgpt"``, ``"gemini"``, or ``"unknown"``)."""
    mid = (model or "").strip().lower()
    if mid.startswith("chatgpt-") or mid.startswith("granite-chatgpt"):
        return "chatgpt"
    if mid.startswith("gemini-") or mid.startswith("granite-gemini"):
        return "gemini"
    return "unknown"


# ---------------------------------------------------------------------------
# Per-provider InflightGate factory
# ---------------------------------------------------------------------------

def _gemini_gate_from_env() -> InflightGate:
    """Create a separate InflightGate for Gemini proxy calls."""
    pacing = float(os.getenv("FORGE_WEB_BRIDGE_GEMINI_PACING_S", "3") or "3")
    rl_path = os.getenv(
        "FORGE_WEB_BRIDGE_GEMINI_RL_STATE_PATH",
        "/tmp/forge-web-bridge-gemini-rl.json",
    )
    return InflightGate(
        max_queue=env_int("FORGE_WEB_BRIDGE_MAX_QUEUE", 4),
        timeout_s=env_int("FORGE_WEB_BRIDGE_TIMEOUT_S", 180, minimum=1),
        pacing_s=pacing,
        rl=RateLimitState(state_path=rl_path),
    )


# ---------------------------------------------------------------------------
# ProviderRouter
# ---------------------------------------------------------------------------

class ProviderRouter:
    """Round-robin between a primary (GPT) gate and a secondary (Gemini) gate.

    ``pick()`` returns *(preferred_idx, fallback_idx)* — 0 for GPT, 1 for Gemini.
    If one provider is in a rate-limit window the other is always chosen as preferred
    (no rotation while one side is blocked).
    """

    def __init__(self, primary: InflightGate, secondary: InflightGate) -> None:
        self._gates = [primary, secondary]
        self._names = ["chatgpt", "gemini"]
        self._lock = threading.Lock()
        self._next_idx: int = 0  # alternates 0 / 1 each clean pick

    @property
    def primary(self) -> InflightGate:
        return self._gates[0]

    @property
    def secondary(self) -> InflightGate:
        return self._gates[1]

    def gate(self, idx: int) -> InflightGate:
        return self._gates[idx]

    def name(self, idx: int) -> str:
        return self._names[idx]

    def pick(self) -> tuple[int, int]:
        """Return ``(preferred_idx, fallback_idx)`` for this call.

        Round-robins between 0 and 1 when both providers are clear.  If only one is
        clear its index is returned as preferred regardless of the rotation counter.
        """
        gpt_blocked = self._gates[0].rl.wait_s() > 0
        gem_blocked = self._gates[1].rl.wait_s() > 0

        if gpt_blocked and not gem_blocked:
            return 1, 0
        if gem_blocked and not gpt_blocked:
            return 0, 1
        # Both clear (or both blocked — prefer primary in that case).
        with self._lock:
            idx = self._next_idx
            self._next_idx = 1 - self._next_idx
        return idx, 1 - idx

    def stats(self) -> dict[str, Any]:
        return {
            "next_preferred": self._names[self._next_idx],
            "gpt": {
                "pacing_s": self._gates[0].pacing_s,
                "rl_wait_s": round(self._gates[0].rl.wait_s()),
                "rl_retry_after_s": self._gates[0].rl.retry_after_s(),
            },
            "gemini": {
                "pacing_s": self._gates[1].pacing_s,
                "rl_wait_s": round(self._gates[1].rl.wait_s()),
                "rl_retry_after_s": self._gates[1].rl.retry_after_s(),
            },
        }
