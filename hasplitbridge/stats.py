"""Traffic counters of the bridge and the text of the periodic statistics lines.

Counters are incremented from the reader thread of the main instance, the network threads of the brokers and the
worker; :class:`TrafficCounters` is therefore locked. The worker takes and resets them at every statistics interval.
"""

import threading
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum

MAIN = ""
"""Scope of the counters that belong to the main instance rather than to a satellite."""


class Metric(StrEnum):
    """What is counted."""

    state_events = "state_events"
    granted_state_events = "granted_state_events"
    registry_events = "registry_events"
    service_calls = "service_calls"
    service_calls_failed = "service_calls_failed"
    registry_reloads = "registry_reloads"
    messages_in = "messages_in"
    messages_dropped = "messages_dropped"
    published = "published"
    unchanged = "unchanged"
    unconfirmed = "unconfirmed"
    commands_executed = "commands_executed"
    commands_rejected = "commands_rejected"
    commands_failed = "commands_failed"
    presence_forwarded = "presence_forwarded"
    presence_rejected = "presence_rejected"
    presence_failed = "presence_failed"


@dataclass(frozen=True)
class TrafficSnapshot:
    """Counter values of one interval.

    Attributes:
        counts: Values by ``(scope, metric)``; the scope is :data:`MAIN` or a satellite name.
    """

    counts: Mapping[tuple[str, Metric], int]

    def get(self, metric: Metric, scope: str = MAIN) -> int:
        """Read one value.

        Args:
            metric: The metric.
            scope: :data:`MAIN` or a satellite name.

        Returns:
            The value, 0 if nothing was counted.
        """
        return self.counts.get((scope, metric), 0)


class TrafficCounters:
    """Thread-safe counters, taken and reset as a whole."""

    def __init__(self) -> None:
        """Create empty counters."""
        self._lock = threading.Lock()
        self._counts: Counter[tuple[str, Metric]] = Counter()

    def add(self, metric: Metric, scope: str = MAIN, amount: int = 1) -> None:
        """Count.

        Args:
            metric: The metric.
            scope: :data:`MAIN` or a satellite name.
            amount: How much to add.
        """
        with self._lock:
            self._counts[(scope, metric)] += amount

    def take(self) -> TrafficSnapshot:
        """Return the values counted so far and start again from zero.

        Returns:
            The snapshot.
        """
        with self._lock:
            counts, self._counts = self._counts, Counter()
        return TrafficSnapshot(dict(counts))


def main_summary(snapshot: TrafficSnapshot, seconds: float, connected: bool) -> str:
    """Render the statistics line of the main instance.

    Args:
        snapshot: The counters of the interval.
        seconds: Length of the interval.
        connected: Whether the main instance is connected now.

    Returns:
        The line.
    """
    get = snapshot.get
    return (
        f"stats {seconds:.0f} s: main instance {'connected' if connected else 'NOT connected'}; "
        f"read {get(Metric.state_events)} state event(s) ({get(Metric.granted_state_events)} granted), "
        f"{get(Metric.registry_events)} registry event(s); "
        f"wrote {get(Metric.service_calls)} service call(s) ({get(Metric.service_calls_failed)} failed), "
        f"{get(Metric.registry_reloads)} registry reload(s)"
    )


def satellite_summary(snapshot: TrafficSnapshot, name: str, seconds: float, connected: bool) -> str:
    """Render the statistics line of one satellite.

    Args:
        snapshot: The counters of the interval.
        name: Satellite name.
        seconds: Length of the interval.
        connected: Whether its broker is connected now.

    Returns:
        The line.
    """

    def get(metric: Metric) -> int:
        """Read a counter of this satellite.

        Args:
            metric: The metric.

        Returns:
            The value.
        """
        return snapshot.get(metric, name)

    return (
        f"stats {seconds:.0f} s: satellite {name} broker {'connected' if connected else 'NOT connected'}; "
        f"read {get(Metric.messages_in)} message(s) ({get(Metric.messages_dropped)} dropped); "
        f"wrote {get(Metric.published)} message(s) ({get(Metric.unconfirmed)} unconfirmed), "
        f"{get(Metric.unchanged)} unchanged skipped; "
        f"commands {get(Metric.commands_executed)} executed, {get(Metric.commands_rejected)} rejected, "
        f"{get(Metric.commands_failed)} failed; "
        f"presence {get(Metric.presence_forwarded)} forwarded, {get(Metric.presence_rejected)} rejected, "
        f"{get(Metric.presence_failed)} failed"
    )
