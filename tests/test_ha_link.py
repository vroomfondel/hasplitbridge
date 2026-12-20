"""Tests of the main-instance adapter against a loopback imitation of the Home Assistant WebSocket protocol."""

import threading
from collections.abc import Iterator
from queue import Empty
from queue import Queue

import pytest
from pydantic import SecretStr

from hasplitbridge.commands import ServiceCall
from hasplitbridge.ha_link import HaLink
from hasplitbridge.ha_link import read_main_instance
from hasplitbridge.hamodel import TemperatureUnit
from hasplitbridge.policy import GuardReason
from hasplitbridge.ports import MainLinkError
from hasplitbridge.ports import MainLinkHandlers
from hasplitbridge.ports import StateChange
from hasplitbridge.settings import HaCredentials
from hasplitbridge.settings import Settings
from tests.conftest import SECRET_TOKEN
from tests.ha_server import FakeHomeAssistant
from tests.ha_server import JsonDict

STATE: JsonDict = {
    "entity_id": "light.example_ceiling",
    "state": "on",
    "attributes": {"brightness": 120, "supported_color_modes": ["brightness"]},
    "last_changed": "2026-12-09T12:00:00+00:00",
    "context": {"id": "x", "parent_id": None, "user_id": None},
}


class Collector:
    """Collects what the adapter hands to its handlers (called on the library's reader thread)."""

    def __init__(self) -> None:
        """Create empty queues."""
        self.states: Queue[StateChange] = Queue()
        self.registry: Queue[bool] = Queue()
        self.started: Queue[bool] = Queue()
        self.disconnects: Queue[str] = Queue()
        self.threads: list[str] = []

    def handlers(self) -> MainLinkHandlers:
        """Build the handlers.

        Returns:
            Handlers that record into the queues.
        """

        def on_state(change: StateChange) -> None:
            self.threads.append(threading.current_thread().name)
            self.states.put(change)

        return MainLinkHandlers(
            on_state_changed=on_state,
            on_registry_changed=lambda: self.registry.put(True),
            on_disconnected=self.disconnects.put,
            on_core_started=lambda: self.started.put(True),
        )


@pytest.fixture
def server() -> Iterator[FakeHomeAssistant]:
    with FakeHomeAssistant() as running:
        running.states = [
            STATE,
            {"entity_id": "BAD ID", "state": "on", "attributes": {}},
            {"entity_id": "cover.example_gate", "state": "closed", "attributes": {"device_class": "gate"}},
        ]
        running.entity_registry = [
            {"entity_id": "light.example_ceiling", "device_id": "d1", "labels": ["l1"], "platform": "example"},
        ]
        running.device_registry = [{"id": "d1", "area_id": "a1", "labels": [], "name": "Example"}]
        running.area_registry = [{"area_id": "a1", "name": "Example room"}]
        running.label_registry = [{"label_id": "l1", "name": "example_guarded"}]
        yield running


def make_link(server: FakeHomeAssistant, token: str = SECRET_TOKEN, collector: Collector | None = None) -> HaLink:
    link = HaLink(HaCredentials(url=server.url, token=SecretStr(token), verify_tls=True, timeout=5.0))
    if collector is not None:
        link.set_handlers(collector.handlers())
    return link


def entity_filter_handlers(collector: Collector, wanted: frozenset[str]) -> MainLinkHandlers:
    """Build collector handlers that only want some entities.

    Args:
        collector: The collector.
        wanted: The entity ids of interest.

    Returns:
        The handlers.
    """
    base = collector.handlers()
    return MainLinkHandlers(
        on_state_changed=base.on_state_changed,
        on_registry_changed=base.on_registry_changed,
        on_disconnected=base.on_disconnected,
        wants_entity=wanted.__contains__,
    )


def is_connected(link: HaLink) -> bool:
    return link.is_connected


def test_connect_and_load_reads_states_registries_and_the_unit(server: FakeHomeAssistant) -> None:
    server.config = {"unit_system": {"temperature": "°F"}}
    link = make_link(server)
    link.connect()
    try:
        assert link.is_connected
        data = link.load()
    finally:
        link.close()
    assert [state.entity_id for state in data.states] == ["light.example_ceiling", "cover.example_gate"]
    assert data.temperature_unit is TemperatureUnit.fahrenheit
    assert data.registries.entities[0].labels == {"l1"}
    assert data.registries.entity_areas() == {"light.example_ceiling": "a1"}
    assert data.guards("example_guarded") == {
        "light.example_ceiling": GuardReason.label_on_entity,
        "cover.example_gate": GuardReason.cover_device_class,
    }
    assert not link.is_connected


def test_state_events_are_validated_and_handed_over_on_the_reader_thread(server: FakeHomeAssistant) -> None:
    collector = Collector()
    link = make_link(server, collector=collector)
    link.connect()
    try:
        link.subscribe()
        assert server.wait_for_subscriptions(5)
        server.push("state_changed", {"data": {"entity_id": "light.example_ceiling", "new_state": STATE}})
        server.push("state_changed", {"data": {"entity_id": "light.example_ceiling", "new_state": {"state": 1}}})
        server.push("state_changed", {"data": {"entity_id": "light.example_ceiling", "new_state": None}})
        server.push("state_changed", {"data": {"entity_id": 7, "new_state": None}})
        good = collector.states.get(timeout=5)
        malformed = collector.states.get(timeout=5)
        removed = collector.states.get(timeout=5)
        with pytest.raises(Empty):
            collector.states.get(timeout=0.05)
    finally:
        link.close()
    assert good.new_state is not None
    assert (good.entity_id, good.new_state.state, good.new_state.attributes["brightness"]) == (
        "light.example_ceiling",
        "on",
        120,
    )
    assert malformed.malformed and malformed.new_state is None
    assert removed.new_state is None and not removed.malformed
    assert set(collector.threads) == {"hassstuff-reader"}


@pytest.mark.parametrize(
    "event_type",
    ["entity_registry_updated", "device_registry_updated", "label_registry_updated", "area_registry_updated"],
)
def test_registry_events_notify_the_handler(server: FakeHomeAssistant, event_type: str) -> None:
    collector = Collector()
    link = make_link(server, collector=collector)
    link.connect()
    try:
        link.subscribe()
        assert server.wait_for_subscriptions(4)
        server.push(event_type, {"data": {"action": "update"}})
        assert collector.registry.get(timeout=5)
    finally:
        link.close()


def test_the_core_started_event_notifies_the_handler(server: FakeHomeAssistant) -> None:
    collector = Collector()
    link = make_link(server, collector=collector)
    link.connect()
    try:
        link.subscribe()
        assert server.wait_for_subscriptions(6)
        server.push("homeassistant_started", {})
        assert collector.started.get(timeout=5)
    finally:
        link.close()


@pytest.mark.parametrize(
    ("configuration", "running"),
    [
        ({"state": "RUNNING"}, True),
        ({"state": "NOT_RUNNING"}, False),
        ({"state": "STARTING"}, False),
        ({}, True),
    ],
)
def test_the_run_state_comes_from_the_core_configuration(
    server: FakeHomeAssistant, configuration: JsonDict, running: bool
) -> None:
    server.config = {"unit_system": {"temperature": "°C"}, **configuration}
    link = make_link(server)
    link.connect()
    try:
        assert link.core_running() is running
        assert link.load().running is running
    finally:
        link.close()


def test_call_service_sends_exactly_the_target_and_data(server: FakeHomeAssistant) -> None:
    link = make_link(server)
    link.connect()
    try:
        link.call_service(
            ServiceCall(domain="light", service="turn_on", entity_id="light.example_ceiling", data={"brightness": 5})
        )
        link.call_service(ServiceCall(domain="rest_command", service="example", entity_id=None, data={"level": 2}))
    finally:
        link.close()
    first, second = [request for request in server.requests if request["type"] == "call_service"]
    assert (first["domain"], first["service"], first["target"], first["service_data"]) == (
        "light",
        "turn_on",
        {"entity_id": "light.example_ceiling"},
        {"brightness": 5},
    )
    assert "target" not in second
    assert second["service_data"] == {"level": 2}


def test_a_rejected_service_call_raises_a_redacted_link_error(server: FakeHomeAssistant) -> None:
    server.service_error = f"boom {SECRET_TOKEN}"
    link = make_link(server)
    link.connect()
    try:
        with pytest.raises(MainLinkError) as raised:
            link.call_service(
                ServiceCall(domain="light", service="turn_on", entity_id="light.example_ceiling", data={})
            )
    finally:
        link.close()
    assert SECRET_TOKEN not in str(raised.value)
    assert "boom ***" in str(raised.value)


def test_a_dropped_connection_is_reported_and_a_reconnect_works(server: FakeHomeAssistant) -> None:
    collector = Collector()
    link = make_link(server, collector=collector)
    link.connect()
    link.subscribe()
    assert server.wait_for_subscriptions(4)
    server.drop_connections()
    assert collector.disconnects.get(timeout=5)
    assert not is_connected(link)
    with pytest.raises(MainLinkError):
        link.load()
    link.connect()
    try:
        assert is_connected(link)
        assert link.load().states
    finally:
        link.close()
    assert collector.disconnects.empty()


def test_a_wrong_token_fails_without_leaking_the_token(server: FakeHomeAssistant) -> None:
    link = make_link(server, token="wrong-token-value")
    with pytest.raises(MainLinkError) as raised:
        link.connect()
    assert "wrong-token-value" not in str(raised.value)
    assert not link.is_connected


def test_an_unreachable_instance_raises_a_link_error() -> None:
    with FakeHomeAssistant() as closed:
        url = closed.url
    link = HaLink(HaCredentials(url=url, token=SecretStr("x" * 8), timeout=2.0))
    with pytest.raises(MainLinkError):
        link.connect()


def test_a_malformed_registry_entry_fails_the_read_closed(server: FakeHomeAssistant) -> None:
    server.entity_registry = [{"entity_id": "light.example_ceiling", "labels": "not-a-list"}]
    link = make_link(server)
    link.connect()
    try:
        with pytest.raises(MainLinkError, match="EntityRegistryItem"):
            link.load()
    finally:
        link.close()


def test_an_unknown_temperature_unit_fails_the_read(server: FakeHomeAssistant) -> None:
    server.config = {"unit_system": {"temperature": "K"}}
    link = make_link(server)
    link.connect()
    try:
        with pytest.raises(MainLinkError, match="temperature unit"):
            link.load()
    finally:
        link.close()


def test_read_main_instance_is_read_only(server: FakeHomeAssistant, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HASPLITBRIDGE_HA_URL", server.url)
    monkeypatch.setenv("HASPLITBRIDGE_HA_TOKEN", SECRET_TOKEN)
    data = read_main_instance(Settings())
    assert data.temperature_unit is TemperatureUnit.celsius
    assert len(data.states) == 2
    types = {request["type"] for request in server.requests}
    assert types == {
        "get_states",
        "get_config",
        "config/entity_registry/list",
        "config/device_registry/list",
        "config/area_registry/list",
        "config/label_registry/list",
    }
    assert not any(thread.name == "hassstuff-reader" for thread in threading.enumerate())


def test_l2_malformed_states_are_counted_and_only_granted_ids_are_named(
    server: FakeHomeAssistant, logs: list[str]
) -> None:
    server.states = [*server.states, {"entity_id": "sensor.example_secret", "state": 5, "attributes": {}}]
    link = make_link(server, collector=Collector())
    link.set_handlers(entity_filter_handlers(Collector(), frozenset({"sensor.example_secret"})))
    link.connect()
    try:
        link.load()
    finally:
        link.close()
    text = "".join(logs)
    assert "2 malformed state(s) of the main instance dropped" in text
    assert "malformed state of granted entity sensor.example_secret dropped" in text
    assert "BAD ID" not in text


def test_l2_without_handlers_no_entity_id_reaches_the_log(server: FakeHomeAssistant, logs: list[str]) -> None:
    link = make_link(server)
    link.connect()
    try:
        link.load()
    finally:
        link.close()
    text = "".join(logs)
    assert "1 malformed state(s) of the main instance dropped" in text
    assert "BAD ID" not in text


def test_l2_state_events_of_other_entities_are_not_validated_or_reported(server: FakeHomeAssistant) -> None:
    collector = Collector()
    link = make_link(server)
    link.set_handlers(entity_filter_handlers(collector, frozenset({"light.example_ceiling"})))
    link.connect()
    try:
        link.subscribe()
        assert server.wait_for_subscriptions(4)
        server.push("state_changed", {"data": {"entity_id": "sensor.example_other", "new_state": {"state": 1}}})
        server.push("state_changed", {"data": {"entity_id": "light.example_ceiling", "new_state": STATE}})
        only = collector.states.get(timeout=5)
        with pytest.raises(Empty):
            collector.states.get(timeout=0.05)
    finally:
        link.close()
    assert only.entity_id == "light.example_ceiling"


def test_connect_and_read_log_the_address_and_a_summary(server: FakeHomeAssistant, logs: list[str]) -> None:
    server.config = {"unit_system": {"temperature": "°C"}, "version": "2026.12.1"}
    link = make_link(server)
    link.connect()
    try:
        link.load()
    finally:
        link.close()
    text = "".join(logs)
    assert f"connecting to main instance {server.url}" in text
    assert f"main instance {server.url}: connected and authenticated" in text
    assert "Home Assistant 2026.12.1, 2 state(s), 1 registry entities, 1 devices, 1 areas, 1 labels" in text


def test_every_state_event_is_counted_before_the_entity_filter(server: FakeHomeAssistant) -> None:
    collector = Collector()
    seen: Queue[bool] = Queue()
    base = entity_filter_handlers(collector, frozenset({"light.example_ceiling"}))
    link = make_link(server)
    link.set_handlers(
        MainLinkHandlers(
            on_state_changed=base.on_state_changed,
            on_registry_changed=base.on_registry_changed,
            on_disconnected=base.on_disconnected,
            wants_entity=base.wants_entity,
            on_state_event=lambda: seen.put(True),
        )
    )
    link.connect()
    try:
        link.subscribe()
        assert server.wait_for_subscriptions(4)
        server.push("state_changed", {"data": {"entity_id": "sensor.example_other", "new_state": {"state": 1}}})
        server.push("state_changed", {"data": {"entity_id": "light.example_ceiling", "new_state": STATE}})
        collector.states.get(timeout=5)
    finally:
        link.close()
    assert seen.qsize() == 2
