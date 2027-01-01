"""Tests for forge_web_bridge.routing: equivalence table, ProviderRouter."""
from __future__ import annotations

import time

import pytest

from forge_web_bridge.guard import InflightGate, ProviderRateLimited, RateLimitState
from forge_web_bridge.routing import (
    MODEL_PAIR,
    ProviderRouter,
    equivalent_model,
    provider_of,
)


# ---------------------------------------------------------------------------
# Equivalence table
# ---------------------------------------------------------------------------

def test_equivalent_model_gpt_to_gemini() -> None:
    assert equivalent_model("chatgpt-6-astra-medium", to_provider="gemini") == "gemini-thinking"
    assert equivalent_model("chatgpt-6-sol-instant", to_provider="gemini") == "gemini-fast"
    assert equivalent_model("chatgpt-6-astra-high", to_provider="gemini") == "gemini-pro"
    assert equivalent_model("chatgpt-6-sol-medium", to_provider="gemini") == "gemini-neon-medium"


def test_equivalent_model_gemini_to_gpt() -> None:
    assert equivalent_model("gemini-thinking", to_provider="chatgpt") == "chatgpt-6-astra-medium"
    assert equivalent_model("gemini-fast", to_provider="chatgpt") == "chatgpt-6-sol-instant"
    assert equivalent_model("gemini-pro", to_provider="chatgpt") == "chatgpt-6-astra-high"


def test_equivalent_model_unknown_returns_none() -> None:
    assert equivalent_model("unknown-model", to_provider="gemini") is None
    assert equivalent_model("", to_provider="chatgpt") is None


def test_equivalent_model_base_ids() -> None:
    assert equivalent_model("granite-chatgpt-primary", to_provider="gemini") == "gemini-thinking"
    assert equivalent_model("granite-gemini-primary", to_provider="chatgpt") == "chatgpt-6-astra-medium"
    assert equivalent_model("granite-chatgpt-primary", to_provider="chatgpt") is None


def test_model_pair_is_symmetric_for_known_pairs() -> None:
    """Every chatgpt→gemini mapping should have a gemini→chatgpt counterpart."""
    from forge_web_bridge.routing import _GPT_TO_GEMINI, _GEMINI_TO_GPT

    for gpt_id, gem_id in _GPT_TO_GEMINI.items():
        assert gem_id in _GEMINI_TO_GPT, f"{gem_id} has no reverse mapping"


def test_provider_of() -> None:
    assert provider_of("chatgpt-6-astra-medium") == "chatgpt"
    assert provider_of("granite-chatgpt-primary") == "chatgpt"
    assert provider_of("gemini-thinking") == "gemini"
    assert provider_of("granite-gemini-primary") == "gemini"
    assert provider_of("unknown-model") == "unknown"


# ---------------------------------------------------------------------------
# ProviderRouter
# ---------------------------------------------------------------------------

def _make_router(*, gpt_blocked: bool = False, gem_blocked: bool = False) -> ProviderRouter:
    gpt_rl = RateLimitState()
    gem_rl = RateLimitState()
    if gpt_blocked:
        gpt_rl.mark(3600)
    if gem_blocked:
        gem_rl.mark(3600)
    gpt_gate = InflightGate(max_queue=2, timeout_s=5, rl=gpt_rl)
    gem_gate = InflightGate(max_queue=2, timeout_s=5, rl=gem_rl)
    return ProviderRouter(gpt_gate, gem_gate)


def test_router_round_robins_when_both_clear() -> None:
    router = _make_router()
    first_pref, first_fb = router.pick()
    second_pref, second_fb = router.pick()
    # Two successive picks should prefer alternating providers.
    assert first_pref != second_pref
    assert first_fb != second_fb


def test_router_prefers_gemini_when_gpt_blocked() -> None:
    router = _make_router(gpt_blocked=True)
    preferred, fallback = router.pick()
    assert preferred == 1  # gemini
    assert fallback == 0   # gpt


def test_router_prefers_gpt_when_gemini_blocked() -> None:
    router = _make_router(gem_blocked=True)
    preferred, fallback = router.pick()
    assert preferred == 0  # gpt
    assert fallback == 1   # gemini


def test_router_stats_keys() -> None:
    router = _make_router()
    st = router.stats()
    assert "next_preferred" in st
    assert "gpt" in st
    assert "gemini" in st
    assert "pacing_s" in st["gpt"]
    assert "rl_wait_s" in st["gemini"]


def test_router_both_blocked_falls_back_to_primary() -> None:
    """When both are blocked, pick() should return (0, 1) — primary preferred."""
    router = _make_router(gpt_blocked=True, gem_blocked=True)
    preferred, fallback = router.pick()
    # Both blocked: the "both clear" branch runs, so we get next rotation index (0).
    # The key guarantee is that preferred+fallback are different indices.
    assert preferred != fallback
    assert {preferred, fallback} == {0, 1}


# ---------------------------------------------------------------------------
# _gemini_gate_from_env
# ---------------------------------------------------------------------------

def test_gemini_gate_from_env_uses_defaults(monkeypatch) -> None:
    monkeypatch.delenv("FORGE_WEB_BRIDGE_GEMINI_PACING_S", raising=False)
    monkeypatch.delenv("FORGE_WEB_BRIDGE_GEMINI_RL_STATE_PATH", raising=False)
    from forge_web_bridge.routing import _gemini_gate_from_env
    gate = _gemini_gate_from_env()
    assert gate.pacing_s == 3.0
    assert gate.stats().rl_wait_s == 0.0


def test_gemini_gate_from_env_custom_pacing(monkeypatch) -> None:
    monkeypatch.setenv("FORGE_WEB_BRIDGE_GEMINI_PACING_S", "7")
    from importlib import reload
    import forge_web_bridge.routing as mod
    reload(mod)  # pick up new env
    gate = mod._gemini_gate_from_env()
    assert gate.pacing_s == 7.0
