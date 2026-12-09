"""Reconnect back-off: a pure function with an injectable random source."""

import math
from collections.abc import Callable
from typing import Annotated

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field


class BackoffPolicy(BaseModel):
    """Parameters of the exponential back-off.

    Attributes:
        base: Wait before the first retry in seconds.
        factor: Growth per further attempt.
        cap: Upper bound of any wait in seconds (jitter included).
        jitter: Relative spread, the wait is multiplied by a factor in ``[1 - jitter, 1 + jitter]``.
        stable_after: A connection that lasted at least this long resets the attempt counter (seconds).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    base: Annotated[float, Field(gt=0, allow_inf_nan=False)] = 1.0
    factor: Annotated[float, Field(ge=1, allow_inf_nan=False)] = 2.0
    cap: Annotated[float, Field(gt=0, allow_inf_nan=False)] = 60.0
    jitter: Annotated[float, Field(ge=0, le=1)] = 0.2
    stable_after: Annotated[float, Field(ge=0, allow_inf_nan=False)] = 60.0


def backoff_delay(attempt: int, policy: BackoffPolicy, rand: Callable[[], float]) -> float:
    """Compute the wait before retry number ``attempt``.

    The wait is ``base * factor ** attempt`` times a jitter factor, never above ``cap``.

    Args:
        attempt: Zero-based number of the retry.
        policy: The parameters.
        rand: Random source returning a float in ``[0, 1)``; injected so tests are deterministic.

    Returns:
        The wait in seconds, at most ``policy.cap``.
    """
    try:
        raw = min(policy.base * policy.factor ** max(attempt, 0), policy.cap)
    except OverflowError:  # a huge exponent: the cap applies anyway
        raw = policy.cap
    spread = 1.0 + policy.jitter * (2.0 * rand() - 1.0)
    delay = raw * spread
    return min(policy.cap, delay) if math.isfinite(delay) else policy.cap
