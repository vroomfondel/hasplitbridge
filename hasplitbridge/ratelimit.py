"""Sliding-window command rate limiting (pure: time is always passed in).

Semantics: at most ``count`` commands per sliding window of ``seconds``. A command over the limit is rejected, never
delayed or queued, and a rejected command does not count towards the limit. Without a configured limit every command
is allowed.

Levels: there is a limit per satellite and an optional limit per grant. A grant's own limit applies INSTEAD of the
satellite limit for that grant: a command to such a grant is checked only against the grant's limit and does not use
the satellite budget. Commands to grants without their own limit share the satellite budget.
"""

import math
import threading
from collections import deque
from collections.abc import Hashable

LimitSpec = tuple[int, float]
"""A configured limit as ``(count, seconds)``."""


def _validate(count: int, seconds: float) -> None:
    """Validate limit parameters.

    Args:
        count: Maximum number of commands per window.
        seconds: Window length in seconds.

    Raises:
        ValueError: If count is below 1, or seconds is not a finite number above 0.
    """
    if isinstance(count, bool) or count < 1:
        raise ValueError(f"count must be an integer >= 1, got {count!r}")
    if not math.isfinite(seconds) or seconds <= 0:
        raise ValueError(f"seconds must be finite and > 0, got {seconds!r}")


def _validate_now(now: float) -> None:
    """Validate a time stamp.

    Args:
        now: Monotonic seconds supplied by the caller.

    Raises:
        ValueError: If now is NaN or infinite.
    """
    if not math.isfinite(now):
        raise ValueError(f"now must be finite, got {now!r}")


class SlidingWindow:
    """Deterministic sliding-window limiter holding at most ``count`` time stamps.

    Not thread-safe by itself; use :class:`RateLimitRegistry` for concurrent callers. A time stamp older than the
    newest accepted one is treated as equal to it, so time going backwards never allows more than ``count`` commands
    in any window.
    """

    def __init__(self, count: int, seconds: float) -> None:
        """Create a limiter.

        Args:
            count: Maximum number of commands per window, at least 1.
            seconds: Window length in seconds, finite and above 0.

        Raises:
            ValueError: If count or seconds is invalid.
        """
        _validate(count, seconds)
        self._count = count
        self._seconds = seconds
        self._accepted: deque[float] = deque(maxlen=count)

    @property
    def count(self) -> int:
        """The configured maximum number of commands per window.

        Returns:
            The count.
        """
        return self._count

    @property
    def seconds(self) -> float:
        """The configured window length.

        Returns:
            The window length in seconds.
        """
        return self._seconds

    def allow(self, now: float) -> bool:
        """Decide whether a command at ``now`` is allowed and record it if so.

        Args:
            now: Current monotonic time in seconds.

        Returns:
            True if the command is allowed (and counted), False if it is rejected (and not counted).

        Raises:
            ValueError: If now is NaN or infinite.
        """
        _validate_now(now)
        if self._accepted and now < self._accepted[-1]:
            now = self._accepted[-1]
        while self._accepted and self._accepted[0] + self._seconds <= now:
            self._accepted.popleft()
        if len(self._accepted) >= self._count:
            return False
        self._accepted.append(now)
        return True


class RateLimitRegistry[K: Hashable]:
    """Thread-safe registry of sliding windows keyed by an arbitrary hashable key.

    All access is serialised by one lock. The number of keys is bounded by the caller's configuration (satellites,
    grants); each key holds at most ``count`` time stamps. If the limit parameters of a key change, its window is
    started anew.
    """

    def __init__(self) -> None:
        """Create an empty registry."""
        self._lock = threading.Lock()
        self._windows: dict[K, SlidingWindow] = {}

    def allow(self, key: K, count: int, seconds: float, now: float) -> bool:
        """Check and record one command for a key.

        Args:
            key: Key of the limited subject, for example a satellite name or a tuple of satellite and grant id.
            count: Maximum number of commands per window, at least 1.
            seconds: Window length in seconds, finite and above 0.
            now: Current monotonic time in seconds.

        Returns:
            True if the command is allowed, False if it is rejected as rate limited.

        Raises:
            ValueError: If count, seconds or now is invalid.
        """
        _validate(count, seconds)
        _validate_now(now)
        with self._lock:
            window = self._windows.get(key)
            if window is None or window.count != count or window.seconds != seconds:
                window = SlidingWindow(count, seconds)
                self._windows[key] = window
            return window.allow(now)


class CommandRateLimiter:
    """Two-level command rate limiter (satellite and grant), thread-safe.

    A grant's own limit applies instead of the satellite limit for that grant: such a command is checked only against
    the grant's limit and does not consume the satellite budget. Commands to grants without a limit of their own
    share the satellite budget. With no applicable limit the command is always allowed.
    """

    def __init__(self) -> None:
        """Create a limiter without any state."""
        self._satellites: RateLimitRegistry[str] = RateLimitRegistry()
        self._grants: RateLimitRegistry[tuple[str, str]] = RateLimitRegistry()

    def allow(
        self,
        satellite: str,
        grant_id: str,
        satellite_limit: LimitSpec | None,
        grant_limit: LimitSpec | None,
        now: float,
    ) -> bool:
        """Check and record one command.

        Args:
            satellite: Satellite name.
            grant_id: Grant id the command addresses.
            satellite_limit: The satellite's limit as ``(count, seconds)``, or None.
            grant_limit: The grant's own limit as ``(count, seconds)``, or None.
            now: Current monotonic time in seconds.

        Returns:
            True if the command is allowed, False if it is rejected as rate limited.

        Raises:
            ValueError: If a limit or now is invalid.
        """
        if grant_limit is not None:
            return self._grants.allow((satellite, grant_id), grant_limit[0], grant_limit[1], now)
        if satellite_limit is not None:
            return self._satellites.allow(satellite, satellite_limit[0], satellite_limit[1], now)
        return True
