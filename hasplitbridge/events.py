"""The closed set of events the runner's single worker thread consumes.

Callbacks of both libraries run on foreign threads; they only create one of these frozen events and enqueue it. The
worker thread is the only owner of mutable state, which keeps the security-relevant path single-threaded.
"""

from dataclasses import dataclass
from enum import StrEnum

from hasplitbridge.ports import BrokerMessage
from hasplitbridge.ports import StateChange
from hasplitbridge.registry import MainInstanceData


@dataclass(frozen=True)
class HaConnected:
    """The main instance is connected, subscribed and has been read completely.

    Attributes:
        data: The states, registries and temperature unit read after subscribing.
    """

    data: MainInstanceData


@dataclass(frozen=True)
class HaDisconnected:
    """The connection to the main instance was lost (or a connection attempt failed).

    Attributes:
        reason: Redacted short reason.
    """

    reason: str


@dataclass(frozen=True)
class StateChanged:
    """A state change of the main instance.

    Attributes:
        change: The change.
    """

    change: StateChange


@dataclass(frozen=True)
class RegistryChanged:
    """The entity, device or label registry of the main instance changed."""


@dataclass(frozen=True)
class CoreStarted:
    """The main instance reported ``core_config_updated``; its start-up may be finished."""


@dataclass(frozen=True)
class BrokerConnected:
    """A satellite broker connection was established.

    Attributes:
        satellite: Satellite name.
    """

    satellite: str


@dataclass(frozen=True)
class BrokerDisconnected:
    """A satellite broker connection ended.

    Attributes:
        satellite: Satellite name.
    """

    satellite: str


@dataclass(frozen=True)
class MqttMessageReceived:
    """A message from a satellite broker (commands, retained discovery and state topics for the clean-up).

    Attributes:
        satellite: Satellite name whose link delivered it.
        message: The message.
    """

    satellite: str
    message: BrokerMessage


@dataclass(frozen=True)
class SatelliteStatus:
    """A message on the satellite's status topic (birth or last will).

    Attributes:
        satellite: Satellite name.
        payload: The raw payload.
        retained: True if it was delivered as a retained message.
    """

    satellite: str
    payload: bytes
    retained: bool


class RetryKind(StrEnum):
    """What a :class:`RetryDue` timer is for."""

    registries = "registries"
    reconcile = "reconcile"
    birth = "birth"
    cleanup = "cleanup"


@dataclass(frozen=True)
class RetryDue:
    """A timer of the runner fired (back-off retry or debounced birth reconcile); it is enqueued like any event.

    Attributes:
        kind: What to retry.
        satellite: The satellite concerned, None for ``registries``.
    """

    kind: RetryKind
    satellite: str | None = None


@dataclass(frozen=True)
class CleanupCandidates:
    """Retained discovery or state topics of a satellite are waiting to be checked for clean-up.

    The topics themselves are collected by the runner (deduplicated, bounded); at most one event per satellite is
    queued at a time.

    Attributes:
        satellite: Satellite name.
    """

    satellite: str


@dataclass(frozen=True)
class StatsDue:
    """The statistics interval elapsed: log the traffic counters and schedule the next interval."""


@dataclass(frozen=True)
class Stop:
    """Shut the worker down: publish ``offline``, stop the links, close the main instance, end the loop."""


type Event = (
    HaConnected
    | HaDisconnected
    | StateChanged
    | RegistryChanged
    | CoreStarted
    | BrokerConnected
    | BrokerDisconnected
    | MqttMessageReceived
    | SatelliteStatus
    | RetryDue
    | CleanupCandidates
    | StatsDue
    | Stop
)
"""Every event the worker understands."""
