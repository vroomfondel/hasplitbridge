"""Adapter from :class:`hasplitbridge.ports.BrokerPort` to ``mqttstuff`` (public API only).

One link per satellite, always to that satellite's own broker (FR-2). The last will is ``offline`` retained on
``<root>/bridge/status``. The bridge controls ``online`` itself (only while the main instance is reachable), so the
wrapper's automatic ``online`` publish is switched off (``online_payload=None``); with it off the wrapper also does not
publish the will payload on a clean stop, so the runner publishes ``offline`` explicitly before :meth:`BrokerLink.stop`.
"""

from collections.abc import Callable
from pathlib import Path
from typing import Literal
from typing import Protocol

from loguru import logger
from mqttstuff import MosquittoClientWrapper
from mqttstuff import MWRawMessage
from mqttstuff import MWTLSConfig
from mqttstuff import MWWillConfig

from hasplitbridge.grants import SatelliteConfig
from hasplitbridge.ports import BrokerHandlers
from hasplitbridge.ports import BrokerMessage
from hasplitbridge.settings import BrokerCredentials
from hasplitbridge.topics import PAYLOAD_OFFLINE
from hasplitbridge.topics import TopicRoot

PUBLISH_QOS: Literal[0, 1, 2] = 1
"""QoS of every publish: retained discovery and state messages must reach the broker."""

SUBSCRIBE_QOS = 1
"""QoS of every subscription."""

PUBLISH_TIMEOUT_SECONDS = 5.0
"""How long the worker waits for the broker to acknowledge one publish."""

STOP_TIMEOUT_SECONDS = 5.0
"""How long a clean stop waits for the network thread."""

KEEPALIVE_SECONDS = 60
"""MQTT keepalive."""


class MqttWrapper(Protocol):
    """The part of ``MosquittoClientWrapper`` the adapter uses."""

    def start(self) -> None:
        """Start connecting in the background."""
        ...

    def stop(self, timeout: float | None = None) -> None:
        """Disconnect cleanly and end the network thread.

        Args:
            timeout: Seconds to wait.
        """
        ...

    def is_connected(self) -> bool:
        """Tell whether the client is connected.

        Returns:
            True while connected.
        """
        ...

    def subscribe(self, topic: str, qos: int = 1) -> None:
        """Subscribe now and on every reconnect.

        Args:
            topic: The filter.
            qos: Requested QoS.
        """
        ...

    def unsubscribe(self, topic: str) -> None:
        """Unsubscribe now and forget the filter.

        Args:
            topic: The filter.
        """
        ...

    def remove_raw_message_callback(self, sub: str) -> None:
        """Remove the callback of a filter.

        Args:
            sub: The filter.
        """
        ...

    def add_raw_message_callback(self, sub: str, callback: Callable[[MWRawMessage], None]) -> None:
        """Register a callback for a filter.

        Args:
            sub: The filter.
            callback: Called on the network thread.
        """
        ...

    def publish_raw(
        self, topic: str, payload: str | bytes | None, qos: int = 0, retain: bool = False, timeout: float | None = None
    ) -> bool:
        """Publish untouched.

        Args:
            topic: The topic.
            payload: The payload.
            qos: QoS.
            retain: Retain flag.
            timeout: Seconds to wait for the acknowledgement.

        Returns:
            True if published.
        """
        ...

    def set_on_connect_callback(self, callback: Callable[[], None] | None) -> None:
        """Register the connect callback.

        Args:
            callback: Called on the network thread after every connect.
        """
        ...

    def set_on_disconnect_callback(self, callback: Callable[[], None] | None) -> None:
        """Register the disconnect callback.

        Args:
            callback: Called on the network thread after every disconnect.
        """
        ...


class WrapperFactory(Protocol):
    """Creates the MQTT client wrapper (the real class, or a fake in tests)."""

    def __call__(
        self,
        host: str,
        port: int,
        username: str,
        password: str,
        *,
        tls: bool | MWTLSConfig,
        will: MWWillConfig,
        client_id: str,
        keepalive: int,
    ) -> MqttWrapper:
        """Create a wrapper.

        Args:
            host: Broker host.
            port: Broker port.
            username: User name.
            password: Password.
            tls: Whether to use TLS, or a full TLS configuration.
            will: The last will.
            client_id: Stable client id.
            keepalive: Keepalive seconds.

        Returns:
            The wrapper; it must not connect before ``start``.
        """
        ...


def client_id(satellite: str) -> str:
    """Return the MQTT client id of the bridge on a satellite's broker.

    Args:
        satellite: Satellite name.

    Returns:
        The client id.
    """
    return f"hasplitbridge-{satellite}"


class BrokerLink:
    """The connection to the broker of one satellite behind :class:`BrokerPort`."""

    def __init__(
        self,
        satellite: SatelliteConfig,
        root: TopicRoot,
        credentials: BrokerCredentials,
        *,
        wrapper_factory: WrapperFactory = MosquittoClientWrapper,
    ) -> None:
        """Create the link; nothing connects before :meth:`start`.

        Args:
            satellite: The satellite's grant file; ``broker`` gives host, port and TLS flag.
            root: The satellite's topic root.
            credentials: The bridge's login on this broker.
            wrapper_factory: Creates the MQTT wrapper (tests substitute a fake).
        """
        self._name = satellite.satellite
        tls_text = "TLS off"
        if satellite.broker.tls:
            tls_text = "TLS on, CA file" if credentials.ca_file is not None else "TLS on, system CA store"
        self._description = (
            f"{satellite.broker.host}:{satellite.broker.port} ({tls_text}), user {credentials.username}, "
            f"client id {client_id(satellite.satellite)}"
        )
        tls: bool | MWTLSConfig = satellite.broker.tls
        if satellite.broker.tls and credentials.ca_file is not None:
            tls = MWTLSConfig(ca_certs=str(Path(credentials.ca_file)))
        elif credentials.ca_file is not None:
            logger.warning(f"satellite {self._name}: a CA file is configured but TLS is off; the CA file is ignored")
        will = MWWillConfig(
            topic=root.bridge_status, payload=PAYLOAD_OFFLINE, qos=PUBLISH_QOS, retain=True, online_payload=None
        )
        self._wrapper = wrapper_factory(
            satellite.broker.host,
            satellite.broker.port,
            credentials.username,
            credentials.password.get_secret_value(),
            tls=tls,
            will=will,
            client_id=client_id(self._name),
            keepalive=KEEPALIVE_SECONDS,
        )
        self._handlers: BrokerHandlers | None = None

    def set_handlers(self, handlers: BrokerHandlers) -> None:
        """Install the callbacks.

        Args:
            handlers: The callbacks, called on the network thread.
        """
        self._handlers = handlers
        self._wrapper.set_on_connect_callback(handlers.on_connected)
        self._wrapper.set_on_disconnect_callback(handlers.on_disconnected)

    def _deliver(self, raw: MWRawMessage) -> None:
        """Network-thread callback: pass a message on untouched.

        Args:
            raw: The message as delivered by the wrapper.
        """
        if self._handlers is not None:
            self._handlers.on_message(BrokerMessage(topic=raw.topic, payload=raw.payload, retained=raw.retained))

    def subscribe(self, topic_filter: str) -> None:
        """Route messages of a filter to the handler and subscribe (remembered across reconnects).

        Args:
            topic_filter: The topic filter.
        """
        self._wrapper.add_raw_message_callback(topic_filter, self._deliver)
        self._wrapper.subscribe(topic_filter, SUBSCRIBE_QOS)

    def unsubscribe(self, topic_filter: str) -> None:
        """Unsubscribe a filter and stop routing its messages; it is not subscribed again on reconnect.

        Args:
            topic_filter: The topic filter.
        """
        self._wrapper.unsubscribe(topic_filter)
        self._wrapper.remove_raw_message_callback(topic_filter)

    def start(self) -> None:
        """Start connecting in the background; an unreachable broker is retried with the library's back-off."""
        logger.info(f"satellite {self._name}: connecting to broker {self._description}")
        self._wrapper.start()

    def stop(self) -> None:
        """Disconnect cleanly and end the network thread."""
        self._wrapper.stop(STOP_TIMEOUT_SECONDS)

    @property
    def is_connected(self) -> bool:
        """Whether the connection is established.

        Returns:
            True while connected.
        """
        return self._wrapper.is_connected()

    def publish_retained(self, topic: str, payload: str) -> bool:
        """Publish a retained message with QoS 1 and wait for the acknowledgement.

        Args:
            topic: The topic.
            payload: The payload; empty deletes the retained message.

        Returns:
            True if confirmed, False if not connected, not confirmed in time or invalid.
        """
        try:
            return self._wrapper.publish_raw(
                topic, payload, qos=PUBLISH_QOS, retain=True, timeout=PUBLISH_TIMEOUT_SECONDS
            )
        except (ValueError, TypeError) as exc:
            logger.warning(f"satellite {self._name}: message for {topic} rejected by the client: {type(exc).__name__}")
            return False
