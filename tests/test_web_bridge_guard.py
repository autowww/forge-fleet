from __future__ import annotations

import threading
import time

import pytest

from forge_web_bridge.guard import (
    InflightGate,
    ProviderRateLimited,
    ProviderTimeout,
    QueueFull,
    RateLimitState,
    request_id_from,
)


def test_request_id_echo_and_mint() -> None:
    assert request_id_from("abc-123_x.y:z") == "abc-123_x.y:z"
    assert request_id_from(None).startswith("fwb_")
    assert request_id_from("bad id with spaces").startswith("fwb_")
    assert request_id_from("x" * 200).startswith("fwb_")


def test_gate_serialises_and_runs() -> None:
    gate = InflightGate(max_queue=2, timeout_s=5)
    assert gate.run(lambda: 42) == 42
    st = gate.stats()
    assert (st.inflight, st.waiting) == (0, 0)


def test_gate_rejects_when_queue_full() -> None:
    gate = InflightGate(max_queue=0, timeout_s=5)
    started = threading.Event()
    release = threading.Event()

    def slow() -> str:
        started.set()
        release.wait(5)
        return "done"

    results: dict[str, object] = {}
    t = threading.Thread(target=lambda: results.__setitem__("first", gate.run(slow)))
    t.start()
    assert started.wait(2)
    with pytest.raises(QueueFull):
        gate.run(lambda: "second")
    release.set()
    t.join(5)
    assert results["first"] == "done"


def test_gate_times_out_stuck_provider() -> None:
    gate = InflightGate(max_queue=1, timeout_s=1)
    with pytest.raises(ProviderTimeout):
        gate.run(lambda: time.sleep(3))


def test_gate_propagates_provider_errors() -> None:
    gate = InflightGate(max_queue=1, timeout_s=5)

    def boom() -> None:
        raise ValueError("nope")

    with pytest.raises(ValueError):
        gate.run(boom)
    assert gate.stats().inflight == 0


# ── RateLimitState ───────────────────────────────────────────────────────────

def test_rate_limit_state_clear_by_default() -> None:
    rl = RateLimitState()
    assert rl.wait_s() == 0.0
    assert rl.retry_after_s() == 0


def test_rate_limit_state_mark_and_wait() -> None:
    rl = RateLimitState()
    rl.mark(120)
    wait = rl.wait_s()
    assert 118 <= wait <= 121  # a second or two of tolerance
    assert rl.retry_after_s() == 120


def test_rate_limit_state_persists_to_file(tmp_path) -> None:
    path = str(tmp_path / "rl.json")
    rl = RateLimitState(state_path=path)
    rl.mark(300)

    # A fresh instance reading the same file should see the block.
    rl2 = RateLimitState(state_path=path)
    assert rl2.wait_s() > 0
    assert rl2.retry_after_s() == 300


def test_rate_limit_state_missing_file_is_fine(tmp_path) -> None:
    path = str(tmp_path / "does_not_exist.json")
    rl = RateLimitState(state_path=path)
    assert rl.wait_s() == 0.0


# ── InflightGate pacing ──────────────────────────────────────────────────────

def test_gate_stats_includes_pacing_and_rl() -> None:
    gate = InflightGate(max_queue=2, timeout_s=5, pacing_s=2.5)
    st = gate.stats()
    assert st.pacing_s == 2.5
    assert st.rl_wait_s == 0.0
    assert st.rl_retry_after_s == 0


def test_gate_pacing_enforces_minimum_gap() -> None:
    """Two consecutive calls must be at least pacing_s apart."""
    gate = InflightGate(max_queue=2, timeout_s=10, pacing_s=0.15)
    timestamps: list[float] = []

    def record() -> None:
        timestamps.append(time.time())

    gate.run(record)
    gate.run(record)
    assert len(timestamps) == 2
    assert timestamps[1] - timestamps[0] >= 0.12  # a little below nominal for CI slack


# ── InflightGate rate-limit harness ─────────────────────────────────────────

def test_gate_fast_fail_when_rl_exceeds_timeout() -> None:
    """When the rate-limit window is longer than timeout_s, fail immediately."""
    rl = RateLimitState()
    rl.mark(3600)  # 1-hour window
    gate = InflightGate(max_queue=2, timeout_s=5, rl=rl)
    with pytest.raises(ProviderRateLimited) as exc_info:
        gate.run(lambda: "should not run")
    assert exc_info.value.retry_after_s == 3600


def test_gate_mark_rate_limited_updates_rl() -> None:
    gate = InflightGate(max_queue=2, timeout_s=5)
    gate.mark_rate_limited(180)
    st = gate.stats()
    assert st.rl_wait_s > 0
    assert st.rl_retry_after_s == 180


def test_gate_clears_after_rl_window() -> None:
    """Once the rate-limit window expires, calls succeed again."""
    rl = RateLimitState()
    gate = InflightGate(max_queue=2, timeout_s=10, rl=rl)
    # Simulate an already-expired window by patching blocked_until directly.
    rl._blocked_until = time.time() - 1  # already in the past
    result = gate.run(lambda: "ok")
    assert result == "ok"
