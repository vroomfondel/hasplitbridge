"""Tests for the sliding-window rate limiter."""

import math
import threading

import pytest

from hasplitbridge.ratelimit import CommandRateLimiter
from hasplitbridge.ratelimit import RateLimitRegistry
from hasplitbridge.ratelimit import SlidingWindow


def test_under_the_limit() -> None:
    """Fewer commands than the count are allowed.

    Raises:
        AssertionError: If a command is rejected.
    """
    window = SlidingWindow(3, 10.0)
    assert window.allow(0.0)
    assert window.allow(1.0)


def test_exactly_at_the_limit_and_over() -> None:
    """The count-th command passes, the next is rejected.

    Raises:
        AssertionError: If the decision is wrong.
    """
    window = SlidingWindow(3, 10.0)
    assert [window.allow(t) for t in (0.0, 1.0, 2.0)] == [True, True, True]
    assert window.allow(3.0) is False


def test_rejected_attempts_do_not_extend_the_block() -> None:
    """Rejected commands are not counted, so the block ends when the oldest accepted one expires.

    Raises:
        AssertionError: If the block is extended.
    """
    window = SlidingWindow(1, 10.0)
    assert window.allow(0.0)
    for t in (1.0, 5.0, 9.0, 9.99):
        assert window.allow(t) is False
    assert window.allow(10.0)


def test_allowed_again_after_the_window() -> None:
    """After the window has passed all commands are allowed again.

    Raises:
        AssertionError: If the decision is wrong.
    """
    window = SlidingWindow(2, 5.0)
    assert window.allow(0.0) and window.allow(1.0)
    assert window.allow(4.9) is False
    assert window.allow(5.0)
    assert window.allow(5.5) is False
    assert window.allow(6.0)


def test_count_one() -> None:
    """With count 1 only one command per window passes.

    Raises:
        AssertionError: If the decision is wrong.
    """
    window = SlidingWindow(1, 1.0)
    assert window.allow(0.0)
    assert window.allow(0.5) is False
    assert window.allow(1.0)


def test_fractional_seconds() -> None:
    """Fractional windows work.

    Raises:
        AssertionError: If the decision is wrong.
    """
    window = SlidingWindow(2, 0.25)
    assert window.allow(0.0) and window.allow(0.1)
    assert window.allow(0.2) is False
    assert window.allow(0.25)


def test_non_monotonic_now_never_exceeds_count() -> None:
    """Time going backwards neither crashes nor allows more than count commands.

    Raises:
        AssertionError: If more than count commands pass.
    """
    window = SlidingWindow(2, 10.0)
    assert window.allow(100.0)
    assert window.allow(50.0)
    assert window.allow(0.0) is False
    assert window.allow(-5.0) is False
    assert window.allow(109.0) is False
    assert window.allow(110.0)


def test_memory_is_bounded() -> None:
    """The window never stores more than count time stamps.

    Raises:
        AssertionError: If the deque grows.
    """
    window = SlidingWindow(3, 1000.0)
    for t in range(100):
        window.allow(float(t))
    assert len(window._accepted) == 3


@pytest.mark.parametrize(
    ("count", "seconds"), [(0, 1.0), (-1, 1.0), (1, 0.0), (1, -1.0), (1, math.nan), (1, math.inf), (1, -math.inf)]
)
def test_invalid_parameters(count: int, seconds: float) -> None:
    """Invalid parameters raise ValueError in the window and the registry.

    Args:
        count: Invalid or valid count.
        seconds: Invalid or valid seconds.

    Raises:
        AssertionError: If no ValueError is raised.
    """
    with pytest.raises(ValueError):
        SlidingWindow(count, seconds)
    with pytest.raises(ValueError):
        RateLimitRegistry[str]().allow("k", count, seconds, 0.0)


@pytest.mark.parametrize("now", [math.nan, math.inf, -math.inf])
def test_invalid_now(now: float) -> None:
    """A non-finite time stamp raises ValueError.

    Args:
        now: A non-finite time.

    Raises:
        AssertionError: If no ValueError is raised.
    """
    with pytest.raises(ValueError):
        SlidingWindow(1, 1.0).allow(now)
    with pytest.raises(ValueError):
        RateLimitRegistry[str]().allow("k", 1, 1.0, now)


def test_registry_independent_keys() -> None:
    """Keys do not interfere.

    Raises:
        AssertionError: If a key is affected by another.
    """
    registry = RateLimitRegistry[tuple[str, str]]()
    assert registry.allow(("example", "g1"), 1, 10.0, 0.0)
    assert registry.allow(("example", "g1"), 1, 10.0, 1.0) is False
    assert registry.allow(("example", "g2"), 1, 10.0, 1.0)
    assert registry.allow(("second_example", "g1"), 1, 10.0, 1.0)


def test_registry_changed_parameters_restart_window() -> None:
    """Changed limit parameters start a fresh window for the key.

    Raises:
        AssertionError: If the old state is kept.
    """
    registry = RateLimitRegistry[str]()
    assert registry.allow("k", 1, 10.0, 0.0)
    assert registry.allow("k", 1, 10.0, 1.0) is False
    assert registry.allow("k", 2, 10.0, 1.0)


def test_command_limiter_no_limit() -> None:
    """Without any limit everything is allowed.

    Raises:
        AssertionError: If a command is rejected.
    """
    limiter = CommandRateLimiter()
    assert all(limiter.allow("example", "g", None, None, float(t)) for t in range(100))


def test_command_limiter_satellite_budget_shared() -> None:
    """Grants without own limit share the satellite budget.

    Raises:
        AssertionError: If the decision is wrong.
    """
    limiter = CommandRateLimiter()
    sat = (2, 10.0)
    assert limiter.allow("example", "g1", sat, None, 0.0)
    assert limiter.allow("example", "g2", sat, None, 1.0)
    assert limiter.allow("example", "g3", sat, None, 2.0) is False
    assert limiter.allow("second_example", "g1", sat, None, 2.0)


def test_command_limiter_grant_limit_replaces_satellite_limit() -> None:
    """A grant's own limit applies instead of the satellite limit and does not consume its budget.

    Raises:
        AssertionError: If the decision is wrong.
    """
    limiter = CommandRateLimiter()
    sat = (1, 10.0)
    grant = (3, 10.0)
    assert [limiter.allow("example", "g1", sat, grant, float(t)) for t in range(4)] == [True, True, True, False]
    assert limiter.allow("example", "g2", sat, None, 5.0)
    assert limiter.allow("example", "g2", sat, None, 6.0) is False


def test_command_limiter_stricter_grant_limit_applies() -> None:
    """A grant limit stricter than the satellite limit is the only one enforced.

    Raises:
        AssertionError: If the decision is wrong.
    """
    limiter = CommandRateLimiter()
    assert limiter.allow("example", "g1", (10, 10.0), (1, 10.0), 0.0)
    assert limiter.allow("example", "g1", (10, 10.0), (1, 10.0), 1.0) is False


def test_thread_safety_smoke() -> None:
    """Concurrent callers never get more than count commands through.

    Raises:
        AssertionError: If more than count commands are allowed.
    """
    registry = RateLimitRegistry[str]()
    results: list[bool] = []
    guard = threading.Lock()

    def worker() -> None:
        """Send many commands at the same instant."""
        local = [registry.allow("k", 50, 1000.0, 1.0) for _ in range(200)]
        with guard:
            results.extend(local)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(results) == 1600
    assert sum(results) == 50
