"""Ports of the I/O layer: what the runner needs from the main instance and from a satellite broker.

The orchestration (``runner.py``) depends on these two small protocols only, so it can be driven without a broker and
without Home Assistant. The real adapters are ``ha_link.py`` and ``broker_link.py``; tests use in-memory fakes.

All callbacks of the handler classes are called on a thread of the adapter (the reader thread of the WebSocket, the
network thread of an MQTT client). They must only enqueue and return.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from hasplitbridge.commands import ServiceCall
from hasplitbridge.hamodel import EntitySnapshot
from hasplitbridge.registry import MainInstanceData
from hasplitbridge.registry import Registries


class MainLinkError(Exception):
    """A request to the main instance failed (connection, timeout, rejected call or malformed answer).

    The message must not contain credentials; adapters redact it before raising.
    """


@dataclass(frozen=True)
class StateChange:
    """One ``state_changed`` event of the main instance, validated at the boundary.

    Attributes:
        entity_id: The entity the event is about.
        new_state: The new state, None if the entity was removed.
        malformed: True if the event carried a state object that failed validation (``new_state`` is then None).
    """

    entity_id: str
    new_state: EntitySnapshot | None
    malformed: bool = False


def accept_all_entities(entity_id: str) -> bool:
    """Default entity filter: every entity is of interest.

    Args:
        entity_id: An entity id.

    Returns:
        Always True.
    """
    del entity_id
    return True


def ignore_event() -> None:
    """Default for :attr:`MainLinkHandlers.on_state_event`: do nothing."""


@dataclass(frozen=True)
class MainLinkHandlers:
    """Callbacks the main-instance adapter calls on its reader thread.

    Attributes:
        on_state_changed: A state changed (any entity; the receiver filters).
        on_registry_changed: The entity, device or label registry changed.
        on_disconnected: The connection ended unexpectedly; the argument is a redacted reason.
        wants_entity: Whether an entity id is of interest (granted); the adapter skips validating and reporting
            the state of every other entity and never logs its id (FR-1).
        on_state_event: A ``state_changed`` event arrived, of ANY entity, before filtering (traffic statistics).
        on_core_started: The main instance reported ``core_config_updated``; its start-up may be finished.
    """

    on_state_changed: Callable[[StateChange], None]
    on_registry_changed: Callable[[], None]
    on_disconnected: Callable[[str], None]
    wants_entity: Callable[[str], bool] = accept_all_entities
    on_state_event: Callable[[], None] = ignore_event
    on_core_started: Callable[[], None] = ignore_event


class MainInstancePort(Protocol):
    """The connection to the main instance, in terms of this project's own models."""

    def set_handlers(self, handlers: MainLinkHandlers) -> None:
        """Install the callbacks; call before :meth:`connect`.

        Args:
            handlers: The callbacks.
        """
        ...

    def connect(self) -> None:
        """Open and authenticate the connection (may be called again after a loss).

        Raises:
            MainLinkError: If the connection cannot be established.
        """
        ...

    def subscribe(self) -> None:
        """Subscribe to state changes and to registry changes of the current connection.

        Raises:
            MainLinkError: If a subscription fails.
        """
        ...

    def core_running(self) -> bool:
        """Ask whether the main instance has finished starting.

        Returns:
            True if it runs (or does not report a run state), False while it is still starting.

        Raises:
            MainLinkError: If the request fails.
        """
        ...

    def load(self) -> MainInstanceData:
        """Read all states, the registries and the temperature unit.

        Returns:
            The data.

        Raises:
            MainLinkError: If a request fails or an answer is malformed.
        """
        ...

    def load_registries(self) -> Registries:
        """Read the registries again.

        Returns:
            The registries.

        Raises:
            MainLinkError: If a request fails or an entry is malformed.
        """
        ...

    def call_service(self, call: ServiceCall) -> None:
        """Call a service; blocks until the answer arrives or the adapter's timeout elapses.

        Args:
            call: The fully determined call.

        Raises:
            MainLinkError: If the call fails for any reason.
        """
        ...

    def close(self) -> None:
        """Close the connection; idempotent, never raises."""
        ...

    @property
    def is_connected(self) -> bool:
        """Whether an authenticated connection is currently usable.

        Returns:
            True while connected.
        """
        ...


@dataclass(frozen=True)
class BrokerMessage:
    """A message received from a satellite broker, payload untouched.

    Attributes:
        topic: The topic.
        payload: The raw payload.
        retained: True if the broker delivered it as a retained message.
    """

    topic: str
    payload: bytes
    retained: bool


@dataclass(frozen=True)
class BrokerHandlers:
    """Callbacks a broker adapter calls on its network thread.

    Attributes:
        on_connected: A connection was established (every connect, including reconnects, after re-subscribing).
        on_disconnected: An established connection ended.
        on_message: A message arrived on a subscribed filter.
    """

    on_connected: Callable[[], None]
    on_disconnected: Callable[[], None]
    on_message: Callable[[BrokerMessage], None]


class BrokerPort(Protocol):
    """The connection to the broker of ONE satellite."""

    def set_handlers(self, handlers: BrokerHandlers) -> None:
        """Install the callbacks; call before :meth:`start`.

        Args:
            handlers: The callbacks.
        """
        ...

    def subscribe(self, topic_filter: str) -> None:
        """Subscribe now and on every reconnect, and route matching messages to ``on_message``.

        Args:
            topic_filter: The topic filter.
        """
        ...

    def unsubscribe(self, topic_filter: str) -> None:
        """Unsubscribe now and forget the filter, so it is not subscribed again on reconnect.

        Args:
            topic_filter: The topic filter given to :meth:`subscribe`.
        """
        ...

    def start(self) -> None:
        """Start connecting in the background; never raises for an unreachable broker."""
        ...

    def stop(self) -> None:
        """Disconnect cleanly and end the network thread; idempotent."""
        ...

    def publish_retained(self, topic: str, payload: str) -> bool:
        """Publish a retained message; an empty payload deletes the retained message of the topic.

        Args:
            topic: The topic.
            payload: The payload text.

        Returns:
            True if the broker confirmed the message, False if not connected or not confirmed in time.
        """
        ...

    @property
    def is_connected(self) -> bool:
        """Whether the connection to the broker is currently established.

        Returns:
            True while connected.
        """
        ...
