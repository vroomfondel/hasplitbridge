"""The closed set of events the runner's single worker thread consumes.

Callbacks of both libraries run on foreign threads; they only create one of these frozen events and enqueue it. The
worker thread is the only owner of mutable state, which keeps the security-relevant path single-threaded.
"""

from dataclasses import dataclass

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


@dataclass(frozen=True)
class Stop:
    """Shut the worker down: publish ``offline``, stop the links, close the main instance, end the loop."""


type Event = (
    HaConnected
    | HaDisconnected
    | StateChanged
    | RegistryChanged
    | BrokerConnected
    | BrokerDisconnected
    | MqttMessageReceived
    | SatelliteStatus
    | Stop
)
"""Every event the worker understands."""
