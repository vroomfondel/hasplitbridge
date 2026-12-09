"""Tests of the reconnect back-off."""

import pytest

from hasplitbridge.backoff import BackoffPolicy
from hasplitbridge.backoff import backoff_delay


def test_the_wait_grows_exponentially_and_is_capped() -> None:
    policy = BackoffPolicy(base=1.0, factor=2.0, cap=30.0, jitter=0.0)
    assert [backoff_delay(n, policy, lambda: 0.5) for n in range(8)] == [1.0, 2.0, 4.0, 8.0, 16.0, 30.0, 30.0, 30.0]


def test_jitter_stays_within_its_bounds_and_below_the_cap() -> None:
    policy = BackoffPolicy(base=10.0, factor=2.0, cap=20.0, jitter=0.5)
    assert backoff_delay(0, policy, lambda: 0.0) == pytest.approx(5.0)
    assert backoff_delay(0, policy, lambda: 0.5) == pytest.approx(10.0)
    assert backoff_delay(0, policy, lambda: 0.999999) == pytest.approx(15.0, abs=0.001)
    assert backoff_delay(5, policy, lambda: 0.999999) == 20.0


def test_a_huge_attempt_number_does_not_overflow() -> None:
    policy = BackoffPolicy(base=1.0, factor=1000.0, cap=60.0, jitter=0.0)
    assert backoff_delay(10_000, policy, lambda: 0.5) == 60.0
    assert backoff_delay(-3, policy, lambda: 0.5) == 1.0
