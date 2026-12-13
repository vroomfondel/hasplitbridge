"""Tests of the broker adapter with a fake wrapper injected through the factory (no broker, no network)."""

from collections.abc import Callable
from pathlib import Path

import pytest
from mqttstuff import MWRawMessage
from mqttstuff import MWTLSConfig
from mqttstuff import MWWillConfig
from pydantic import SecretStr

from hasplitbridge.broker_link import BrokerLink
from hasplitbridge.broker_link import MqttWrapper
from hasplitbridge.grants import Broker
from hasplitbridge.grants import SatelliteConfig
from hasplitbridge.ports import BrokerHandlers
from hasplitbridge.ports import BrokerMessage
from hasplitbridge.settings import BrokerCredentials
from hasplitbridge.topics import TopicRoot
from tests.conftest import SECRET_PASSWORD
from tests.runner_fakes import satellite_config


class FakeWrapper:
    """Records everything the adapter does with the MQTT wrapper."""

    created: list[FakeWrapper] = []

    def __init__(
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
    ) -> None:
        self.host, self.port, self.username, self.password = host, port, username, password
        self.tls, self.will, self.client_id, self.keepalive = tls, will, client_id, keepalive
        self.connected = False
        self.started = False
        self.stops: list[float | None] = []
        self.subscriptions: list[tuple[str, int]] = []
        self.callbacks: dict[str, Callable[[MWRawMessage], None]] = {}
        self.publishes: list[tuple[str, str | bytes | None, int, bool, float | None]] = []
        self.publish_result = True
        self.publish_error: Exception | None = None
        self.on_connect: Callable[[], None] | None = None
        self.on_disconnect: Callable[[], None] | None = None
        FakeWrapper.created.append(self)

    def start(self) -> None:
        self.started = True

    def stop(self, timeout: float | None = None) -> None:
        self.stops.append(timeout)

    def is_connected(self) -> bool:
        return self.connected

    def subscribe(self, topic: str, qos: int = 1) -> None:
        self.subscriptions.append((topic, qos))

    def add_raw_message_callback(self, sub: str, callback: Callable[[MWRawMessage], None]) -> None:
        self.callbacks[sub] = callback

    def unsubscribe(self, topic: str) -> None:
        self.subscriptions = [item for item in self.subscriptions if item[0] != topic]

    def remove_raw_message_callback(self, sub: str) -> None:
        self.callbacks.pop(sub, None)

    def publish_raw(
        self, topic: str, payload: str | bytes | None, qos: int = 0, retain: bool = False, timeout: float | None = None
    ) -> bool:
        if self.publish_error is not None:
            raise self.publish_error
        self.publishes.append((topic, payload, qos, retain, timeout))
        return self.publish_result

    def set_on_connect_callback(self, callback: Callable[[], None] | None) -> None:
        self.on_connect = callback

    def set_on_disconnect_callback(self, callback: Callable[[], None] | None) -> None:
        self.on_disconnect = callback


@pytest.fixture(autouse=True)
def reset_created() -> None:
    FakeWrapper.created = []


def make_link(
    config: SatelliteConfig | None = None, ca_file: Path | None = None, tls: bool = False
) -> tuple[BrokerLink, FakeWrapper]:
    satellite = config or satellite_config("example")
    if tls:
        satellite = satellite.model_copy(update={"broker": Broker(host="broker.example.com", port=8883, tls=True)})
    link = BrokerLink(
        satellite,
        TopicRoot("sat", satellite.satellite),
        BrokerCredentials(username="bridge", password=SecretStr(SECRET_PASSWORD), ca_file=ca_file),
        wrapper_factory=FakeWrapper,
    )
    return link, FakeWrapper.created[-1]


def is_connected(link: BrokerLink) -> bool:
    return link.is_connected


def test_the_wrapper_gets_the_address_the_credentials_and_a_retained_offline_will() -> None:
    _, wrapper = make_link()
    assert (wrapper.host, wrapper.port) == ("broker-example.example.com", 1883)
    assert (wrapper.username, wrapper.password) == ("bridge", SECRET_PASSWORD)
    assert wrapper.tls is False
    assert wrapper.client_id == "hasplitbridge-example"
    assert wrapper.will.topic == "sat/example/bridge/status"
    assert wrapper.will.payload == "offline"
    assert wrapper.will.retain is True
    assert wrapper.will.qos == 1
    assert wrapper.will.online_payload is None
    assert not wrapper.started


def test_tls_with_a_ca_file_is_configured_through_the_tls_model() -> None:
    _, wrapper = make_link(ca_file=Path("/etc/example/ca.pem"), tls=True)
    assert isinstance(wrapper.tls, MWTLSConfig)
    assert wrapper.tls.ca_certs == "/etc/example/ca.pem"
    assert wrapper.port == 8883


def test_tls_without_a_ca_file_uses_the_system_store() -> None:
    _, wrapper = make_link(tls=True)
    assert wrapper.tls is True


def test_a_ca_file_without_tls_is_ignored() -> None:
    _, wrapper = make_link(ca_file=Path("/etc/example/ca.pem"))
    assert wrapper.tls is False


def test_subscribe_registers_a_callback_and_a_qos_one_subscription() -> None:
    link, wrapper = make_link()
    link.subscribe("sat/example/cmd/#")
    assert wrapper.subscriptions == [("sat/example/cmd/#", 1)]
    assert "sat/example/cmd/#" in wrapper.callbacks


def test_messages_connect_and_disconnect_reach_the_handlers() -> None:
    link, wrapper = make_link()
    seen: list[object] = []
    link.set_handlers(
        BrokerHandlers(
            on_connected=lambda: seen.append("connected"),
            on_disconnected=lambda: seen.append("disconnected"),
            on_message=seen.append,
        )
    )
    link.subscribe("sat/example/cmd/#")
    assert wrapper.on_connect is not None and wrapper.on_disconnect is not None
    wrapper.on_connect()
    wrapper.callbacks["sat/example/cmd/#"](
        MWRawMessage(topic="sat/example/cmd/a/set", payload=b"\xff\x00", qos=1, retained=True)
    )
    wrapper.on_disconnect()
    assert seen == [
        "connected",
        BrokerMessage(topic="sat/example/cmd/a/set", payload=b"\xff\x00", retained=True),
        "disconnected",
    ]


def test_publish_is_qos_one_retained_with_a_timeout() -> None:
    link, wrapper = make_link()
    assert link.publish_retained("sat/example/state/a/state", "ON")
    assert link.publish_retained("sat/example/discovery/light/x/config", "")
    assert wrapper.publishes == [
        ("sat/example/state/a/state", "ON", 1, True, 5.0),
        ("sat/example/discovery/light/x/config", "", 1, True, 5.0),
    ]


def test_a_failed_or_invalid_publish_returns_false() -> None:
    link, wrapper = make_link()
    wrapper.publish_result = False
    assert not link.publish_retained("sat/example/state/a/state", "ON")
    wrapper.publish_error = ValueError("invalid topic")
    assert not link.publish_retained("sat/example/state/#", "ON")


def test_lifecycle_is_delegated() -> None:
    link, wrapper = make_link()
    link.start()
    assert wrapper.started
    assert not is_connected(link)
    wrapper.connected = True
    assert is_connected(link)
    link.stop()
    assert wrapper.stops == [5.0]


def test_the_real_wrapper_satisfies_the_protocol_without_connecting() -> None:
    link = BrokerLink(
        satellite_config("example"),
        TopicRoot("sat", "example"),
        BrokerCredentials(username="bridge", password=SecretStr(SECRET_PASSWORD)),
    )
    assert not link.is_connected
    link.stop()


def test_the_fake_matches_the_protocol() -> None:
    wrapper: MqttWrapper = make_link()[1]
    assert wrapper.is_connected() is False


def test_start_logs_the_address_tls_user_and_client_id(logs: list[str]) -> None:
    link, _ = make_link(tls=True)
    link.start()
    text = "".join(logs)
    assert (
        "satellite example: connecting to broker broker.example.com:8883 (TLS on, system CA store), user bridge, "
        "client id hasplitbridge-example"
    ) in text


def test_unsubscribe_forgets_the_filter_and_its_callback() -> None:
    link, wrapper = make_link()
    link.subscribe("sat/example/state/#")
    link.unsubscribe("sat/example/state/#")
    assert wrapper.subscriptions == []
    assert "sat/example/state/#" not in wrapper.callbacks
