"""Regression tests of the I/O-layer findings (H1 to L7).

Guards on state change, satellite flooding, boot without the main instance, fail-closed registries, unconfirmed
publishes, isolation, unavailable entities and component changes.
"""

import json

import pytest

from hasplitbridge.events import RetryDue
from hasplitbridge.events import RetryKind
from hasplitbridge.grants import GlobalConfig
from hasplitbridge.grants import Mode
from hasplitbridge.payloads import MAX_PAYLOAD_BYTES
from hasplitbridge.ports import MainLinkError
from hasplitbridge.registry import Registries
from hasplitbridge.runner import RunnerOptions
from tests.mapping_fixtures import grant
from tests.runner_fakes import FakeBroker
from tests.runner_fakes import Harness
from tests.runner_fakes import bridge_config
from tests.runner_fakes import instance_data
from tests.runner_fakes import label_registries
from tests.runner_fakes import make_harness
from tests.runner_fakes import satellite_config
from tests.runner_fakes import state

COVER = "cover.example_gate"
LIGHT = "light.example_ceiling"
RELAY = "switch.example_relay"
SENSOR = "sensor.example_temperature"
ROOT = "sat/example"
STATUS = f"{ROOT}/bridge/status"
COVER_CMD = f"{ROOT}/cmd/cover_example_gate/set"
COVER_CONFIG = f"{ROOT}/discovery/cover/hasplitbridge_example_cover_example_gate/config"
LIGHT_CONFIG = f"{ROOT}/discovery/light/hasplitbridge_example_light_example_ceiling/config"
LIGHT_AVAILABILITY = f"{ROOT}/state/light_example_ceiling/availability"
RELAY_CMD = f"{ROOT}/cmd/switch_example_relay/set"
RELAY_CONFIG = f"{ROOT}/discovery/switch/hasplitbridge_example_switch_example_relay/config"
BINARY_CONFIG = f"{ROOT}/discovery/binary_sensor/hasplitbridge_example_switch_example_relay/config"
LABEL = "example_guarded"


def cover_harness() -> Harness:
    """Boot a harness with one default-action cover grant; the cover is absent at start-up.

    Returns:
        The booted harness.
    """
    config = bridge_config(satellite_config("example", grant(COVER)))
    harness = make_harness(config, instance_data())
    harness.boot()
    return harness


def has_command_topic(broker: FakeBroker, topic: str) -> bool:
    """Tell whether the retained discovery config of a topic carries a command topic.

    Args:
        broker: The broker.
        topic: The discovery topic.

    Returns:
        True if the config is controllable.
    """
    return "command_topic" in json.loads(broker.retained[topic])


# ---- H1 -------------------------------------------------------------------------------------------------------------


def test_h1_a_cover_that_appears_as_a_gate_is_guarded_before_any_command() -> None:
    harness = cover_harness()
    broker = harness.brokers["example"]
    harness.main.emit_state(state(COVER, "closed", device_class="gate"))
    harness.main.emit_state(state(COVER, "closed", device_class="gate"))
    harness.pump()
    assert not has_command_topic(broker, COVER_CONFIG)
    broker.inject(COVER_CMD, "OPEN")
    harness.pump()
    assert harness.main.calls == []


def test_h1_a_cover_that_changes_its_device_class_to_garage_becomes_display_only() -> None:
    harness = cover_harness()
    broker = harness.brokers["example"]
    harness.main.emit_state(state(COVER, "closed", device_class="shutter"))
    harness.pump()
    assert has_command_topic(broker, COVER_CONFIG)
    broker.inject(COVER_CMD, "OPEN")
    harness.pump()
    assert len(harness.main.calls) == 1
    harness.main.emit_state(state(COVER, "closed", device_class="garage"))
    harness.pump()
    assert not has_command_topic(broker, COVER_CONFIG)
    broker.inject(COVER_CMD, "OPEN")
    harness.pump()
    assert len(harness.main.calls) == 1


def test_h1_the_guard_is_a_ratchet_when_the_device_class_changes_back() -> None:
    harness = cover_harness()
    harness.main.emit_state(state(COVER, "closed", device_class="gate"))
    harness.main.emit_state(state(COVER, "closed", device_class="shutter"))
    harness.pump()
    assert not has_command_topic(harness.brokers["example"], COVER_CONFIG)


# ---- H2 -------------------------------------------------------------------------------------------------------------


def light_harness(options: RunnerOptions | None = None, second: bool = False) -> Harness:
    """Boot a harness with a light (and optionally a second satellite granting the sensor).

    Args:
        options: Runner options.
        second: Add the satellite ``second``.

    Returns:
        The booted harness.
    """
    satellites = [satellite_config("example", grant(LIGHT), grant(RELAY))]
    if second:
        satellites.append(satellite_config("second", grant(SENSOR, Mode.read)))
    data = instance_data(state(LIGHT, "on", supported_color_modes=["onoff"]), state(RELAY, "off"), state(SENSOR, "1"))
    harness = make_harness(bridge_config(*satellites), data, options=options)
    harness.boot()
    return harness


def test_h2a_a_birth_burst_causes_one_immediate_and_one_deferred_reconcile() -> None:
    harness = light_harness()
    broker = harness.brokers["example"]
    harness.clear_publishes()
    for _ in range(1000):
        broker.inject(f"{ROOT}/status", "online")
    harness.pump()
    assert [topic for topic, _ in broker.publishes].count(LIGHT_CONFIG) == 1
    assert harness.timers() == [(30.0, RetryDue(RetryKind.birth, "example"))]
    harness.clock[0] = 31.0
    harness.fire()
    assert [topic for topic, _ in broker.publishes].count(LIGHT_CONFIG) == 2
    broker.inject(f"{ROOT}/status", "online")
    harness.pump()
    assert [topic for topic, _ in broker.publishes].count(LIGHT_CONFIG) == 2
    assert len(harness.timers()) == 1


def test_h2a_the_first_birth_after_the_interval_is_served_immediately() -> None:
    harness = light_harness(options=RunnerOptions(birth_debounce_seconds=5.0))
    broker = harness.brokers["example"]
    broker.inject(f"{ROOT}/status", "online")
    harness.pump()
    harness.clear_publishes()
    harness.clock[0] = 6.0
    broker.inject(f"{ROOT}/status", "online")
    harness.pump()
    assert LIGHT_CONFIG in [topic for topic, _ in broker.publishes]
    assert harness.timers() == []


def test_h2b_non_retained_discovery_and_state_messages_are_never_enqueued() -> None:
    harness = light_harness()
    broker = harness.brokers["example"]
    harness.runner.process_pending()
    for _ in range(100):
        broker.inject(LIGHT_CONFIG, "{}", retained=False)
        broker.inject(f"{ROOT}/state/light_example_ceiling/state", "ON", retained=False)
        broker.inject(LIGHT_CONFIG, "", retained=True)
    assert harness.runner.process_pending() == 0
    assert harness.runner.dropped_messages("example") == 0


def test_h2b_an_oversized_command_payload_is_cut_and_rejected_and_an_oversized_status_dropped(logs: list[str]) -> None:
    harness = light_harness()
    broker = harness.brokers["example"]
    broker.inject(RELAY_CMD, b"A" * 5_000_000)
    broker.inject(f"{ROOT}/status", b"online" + b" " * 5_000_000)
    assert harness.runner.dropped_messages("example") == 1
    assert harness.runner.process_pending() == 1
    text = "".join(logs)
    assert "reason=invalid_payload" in text
    assert "result=rejected" in text
    assert len(text) < 20 * MAX_PAYLOAD_BYTES


def test_h2c_a_flooding_satellite_is_capped_without_blocking_and_starves_nobody(logs: list[str]) -> None:
    options = RunnerOptions(satellite_queue_budget=5)
    harness = light_harness(options=options, second=True)
    flood, other = harness.brokers["example"], harness.brokers["second"]
    for _ in range(50):
        flood.inject(RELAY_CMD, "ON")
    assert harness.runner.dropped_messages("example") == 45
    other.inject("sat/second/cmd/sensor_example_temperature/set", "1")
    harness.main.emit_state(state(SENSOR, "2"))
    assert harness.runner.dropped_messages("second") == 0
    assert harness.runner.process_pending() == 5 + 1 + 1
    assert len(harness.main.calls) == 5
    assert sum("dropped" in line and "satellite example" in line for line in logs) == 1
    for _ in range(5):
        flood.inject(RELAY_CMD, "ON")
    assert harness.runner.dropped_messages("example") == 45


def test_h2d_rejection_warnings_are_rate_limited_but_every_command_is_decided_and_recorded(logs: list[str]) -> None:
    options = RunnerOptions(reject_log_burst=3, reject_log_per_second=1.0)
    harness = light_harness(options=options)
    broker = harness.brokers["example"]
    for _ in range(10):
        broker.inject(RELAY_CMD, "NONSENSE")
    harness.pump()
    records = [line for line in logs if "command time=" in line]
    assert len(records) == 10
    assert sum("| WARNING " in line for line in records) == 3
    assert sum("| DEBUG " in line for line in records) == 7
    assert harness.main.calls == []
    harness.clock[0] = 100.0
    broker.inject(RELAY_CMD, "NONSENSE")
    harness.pump()
    assert any("7 rejected command(s) not logged at WARNING" in line for line in logs)


# ---- H3 -------------------------------------------------------------------------------------------------------------


def two_entity_harness() -> Harness:
    """Create a harness (not booted) with one satellite and a light.

    Returns:
        The harness.
    """
    config = bridge_config(satellite_config("example", grant(LIGHT)))
    return make_harness(config, instance_data(state(LIGHT, "on", supported_color_modes=["onoff"])))


def test_h3_a_broker_that_connects_while_the_main_instance_is_down_gets_offline() -> None:
    harness = two_entity_harness()
    broker = harness.brokers["example"]
    broker.retained[STATUS] = "online"
    broker.retained[LIGHT_CONFIG] = "{}"
    harness.runner.start_links()
    harness.main.fail_connects = 5
    assert not harness.runner.connect_main()
    broker.connect()
    harness.pump()
    assert broker.started
    assert broker.retained[STATUS] == "offline"
    assert broker.subscriptions == []
    assert broker.publishes == [(STATUS, "offline")]


def test_h3_a_satellite_whose_plan_cannot_be_built_stays_offline_with_an_error(
    monkeypatch: pytest.MonkeyPatch, logs: list[str]
) -> None:
    def failing(*args: object, **kwargs: object) -> object:
        raise ValueError("example mapping problem")

    monkeypatch.setattr("hasplitbridge.runner.build_plan", failing)
    harness = two_entity_harness()
    harness.boot()
    broker = harness.brokers["example"]
    assert broker.started
    assert broker.retained == {STATUS: "offline"}
    assert any("ERROR" in line and "example mapping problem" in line for line in logs)
    broker.inject(f"{ROOT}/cmd/light_example_ceiling/set", '{"state":"ON"}')
    harness.pump()
    assert harness.main.calls == []
    assert any("result=rejected" in line and "reason=unknown_topic" in line for line in logs)


# ---- M1 / M2 / M3 ---------------------------------------------------------------------------------------------------


def relay_harness(registries: Registries | None = None, label: str | None = LABEL) -> Harness:
    """Boot a harness with one switch grant and the guarded label configured.

    Args:
        registries: Registries at start-up.
        label: The guarded label.

    Returns:
        The booted harness.
    """
    config = bridge_config(satellite_config("example", grant(RELAY)), global_config=GlobalConfig(guarded_label=label))
    harness = make_harness(config, instance_data(state(RELAY, "off"), registries=registries))
    harness.boot()
    harness.end_cleanup()
    return harness


def test_m1_a_failed_reload_rejects_every_command_and_is_retried_with_backoff(logs: list[str]) -> None:
    harness = relay_harness()
    broker = harness.brokers["example"]
    harness.main.registry_error = MainLinkError("timeout")
    harness.main.registries = label_registries(RELAY, LABEL)
    harness.main.emit_registry_change()
    harness.pump()
    assert harness.timers() == [(1.0, RetryDue(RetryKind.registries))]
    broker.inject(RELAY_CMD, "ON")
    harness.pump()
    assert harness.main.calls == []
    assert any("reason=action_not_allowed" in line and "could not be refreshed" in line for line in logs)
    assert harness.fire() == 1
    assert harness.timers() == [(2.0, RetryDue(RetryKind.registries))]
    harness.main.registry_error = None
    harness.fire()
    assert harness.timers() == []
    assert BINARY_CONFIG in broker.retained
    broker.inject(RELAY_CMD, "ON")
    harness.pump()
    assert harness.main.calls == []


def test_m1_commands_work_again_once_the_reload_succeeds_without_a_guard() -> None:
    harness = relay_harness()
    harness.main.registry_error = MainLinkError("timeout")
    harness.main.emit_registry_change()
    harness.pump()
    harness.main.registry_error = None
    harness.fire()
    harness.brokers["example"].inject(RELAY_CMD, "ON")
    harness.pump()
    assert len(harness.main.calls) == 1


def test_m1_a_failed_replan_takes_the_satellite_offline_and_rejects_commands(
    monkeypatch: pytest.MonkeyPatch, logs: list[str]
) -> None:
    harness = relay_harness()
    broker = harness.brokers["example"]

    def failing(*args: object, **kwargs: object) -> object:
        raise ValueError("example mapping problem")

    monkeypatch.setattr("hasplitbridge.runner.build_plan", failing)
    harness.main.registries = label_registries(RELAY, LABEL)
    harness.main.emit_registry_change()
    harness.pump()
    assert broker.retained[STATUS] == "offline"
    broker.inject(RELAY_CMD, "ON")
    harness.pump()
    assert harness.main.calls == []


def test_m1_an_unmatched_guarded_label_is_warned_about_at_start_up_and_after_a_reload(logs: list[str]) -> None:
    harness = relay_harness()
    assert sum("matches no label" in line for line in logs) == 1
    harness.main.emit_registry_change()
    harness.pump()
    assert sum("matches no label" in line for line in logs) == 2
    harness.main.registries = label_registries(RELAY, LABEL)
    harness.main.emit_registry_change()
    harness.pump()
    assert sum("matches no label" in line for line in logs) == 2


def test_m2_a_registry_change_while_disconnected_is_not_lost_when_the_old_registries_arrive() -> None:
    harness = relay_harness()
    harness.main.drop()
    harness.pump()
    harness.main.emit_registry_change()
    harness.pump()
    harness.main.registries = label_registries(RELAY, LABEL)
    assert harness.runner.connect_main()
    harness.pump()
    assert BINARY_CONFIG in harness.brokers["example"].retained
    assert RELAY_CONFIG not in harness.brokers["example"].retained


def test_m3_a_connection_result_of_a_connection_that_died_is_ignored() -> None:
    harness = two_entity_harness()
    harness.runner.start_links()
    assert harness.runner.connect_main()
    harness.main.drop()
    harness.pump()
    broker = harness.brokers["example"]
    broker.connect()
    harness.pump()
    assert broker.retained[STATUS] == "offline"
    assert LIGHT_CONFIG not in broker.retained


# ---- M4 -------------------------------------------------------------------------------------------------------------


def test_m4a_an_incomplete_reconcile_is_retried_by_a_timer() -> None:
    harness = two_entity_harness()
    harness.boot(connect_brokers=False)
    broker = harness.brokers["example"]
    broker.fail_next = 1
    broker.connect()
    harness.pump()
    assert STATUS not in broker.retained or broker.retained[STATUS] == "offline"
    assert harness.timers() == [(1.0, RetryDue(RetryKind.reconcile, "example"))]
    harness.fire()
    assert broker.retained[STATUS] == "online"
    assert LIGHT_CONFIG in broker.retained
    assert harness.timers() == []


def test_m4b_an_unconfirmed_offline_on_connection_loss_is_retried() -> None:
    harness = two_entity_harness()
    harness.boot()
    broker = harness.brokers["example"]
    broker.fail_next = 1
    harness.main.drop()
    harness.pump()
    assert broker.retained[STATUS] == "online"
    assert harness.timers() == [(1.0, RetryDue(RetryKind.reconcile, "example"))]
    harness.fire()
    assert broker.retained[STATUS] == "offline"


def test_m4c_shutdown_retries_offline_a_bounded_number_of_times_then_reports(logs: list[str]) -> None:
    harness = two_entity_harness()
    harness.boot()
    broker = harness.brokers["example"]
    broker.fail_next = 1
    broker.publish_attempts = 0
    harness.runner.shutdown()
    assert broker.retained[STATUS] == "offline"
    assert broker.publish_attempts == 2
    assert not any("may be stale" in line for line in logs)

    again = two_entity_harness()
    again.boot()
    stuck = again.brokers["example"]
    stuck.publish_ok = False
    stuck.publish_attempts = 0
    again.runner.shutdown()
    assert stuck.publish_attempts == 3
    assert stuck.stopped
    assert any("ERROR" in line and "may be stale" in line for line in logs)


def test_l7_every_satellite_gets_its_offline_attempt_before_any_link_is_stopped() -> None:
    config = bridge_config(
        satellite_config("example", grant(LIGHT)), satellite_config("second", grant(SENSOR, Mode.read))
    )
    harness = make_harness(config, instance_data(state(LIGHT, "on"), state(SENSOR, "1")))
    harness.boot()
    journal: list[str] = []
    for broker in harness.brokers.values():
        broker.journal = journal
    harness.brokers["example"].raise_on_publish = True
    harness.runner.shutdown()
    assert [entry.split()[0] for entry in journal] == ["publish", "stop", "stop"]
    assert journal[0].startswith("publish second")


# ---- M5 / M6 --------------------------------------------------------------------------------------------------------


def test_m5_an_unexpected_exception_of_the_library_does_not_escape_the_connection_attempt(
    logs: list[str],
) -> None:
    harness = two_entity_harness()

    def explode() -> None:
        raise ValueError("invalid url example-password")

    harness.main.connect = explode  # type: ignore[method-assign]
    assert not harness.runner.connect_main()
    harness.pump()
    assert harness.main.closes == 1
    assert any("failed unexpectedly" in line and "invalid url ***" in line for line in logs)


def test_m6_a_failing_satellite_does_not_stop_the_others() -> None:
    config = bridge_config(
        satellite_config("example", grant(LIGHT)), satellite_config("second", grant(SENSOR, Mode.read))
    )
    harness = make_harness(config, instance_data(state(LIGHT, "on"), state(SENSOR, "1")))
    harness.runner.start_links()
    first, other = harness.brokers["example"], harness.brokers["second"]
    first.raise_on_publish = True
    assert harness.runner.connect_main()
    first.connect()
    other.connect()
    harness.pump()
    harness.main.emit_state(state(SENSOR, "2"))
    harness.pump()
    assert other.retained["sat/second/state/sensor_example_temperature/state"] == "2"
    assert other.retained["sat/second/bridge/status"] == "online"


def test_m6_a_link_that_fails_to_start_does_not_prevent_the_others() -> None:
    config = bridge_config(
        satellite_config("example", grant(LIGHT)), satellite_config("second", grant(SENSOR, Mode.read))
    )
    harness = make_harness(config, instance_data(state(LIGHT, "on"), state(SENSOR, "1")))
    harness.brokers["example"].fail_start = True
    harness.runner.start_links()
    assert harness.brokers["second"].started
    assert not harness.brokers["example"].started


# ---- M8 -------------------------------------------------------------------------------------------------------------


def test_m8_an_unavailable_entity_keeps_its_discovery_config_and_only_goes_offline() -> None:
    config = bridge_config(satellite_config("example", grant("input_select.example_mode")))
    mode = "input_select.example_mode"
    harness = make_harness(config, instance_data(state(mode, "a", options=["a", "b"])))
    harness.boot()
    broker = harness.brokers["example"]
    config_topic = f"{ROOT}/discovery/select/hasplitbridge_example_input_select_example_mode/config"
    before = broker.retained[config_topic]
    assert '"a"' in before
    harness.clear_publishes()
    harness.main.emit_state(state(mode, "unavailable"))
    harness.pump()
    assert broker.publishes == [(f"{ROOT}/state/input_select_example_mode/availability", "offline")]
    assert broker.retained[config_topic] == before
    harness.main.emit_state(None, entity_id=mode)
    harness.pump()
    assert broker.retained[config_topic] == before
    broker.inject(f"{ROOT}/status", "online")
    harness.pump()
    assert broker.retained[config_topic] == before


def test_m8_without_any_available_snapshot_the_minimal_config_is_used() -> None:
    mode = "input_select.example_mode"
    config = bridge_config(satellite_config("example", grant(mode)))
    harness = make_harness(config, instance_data(state(mode, "unavailable")))
    harness.boot()
    config_topic = f"{ROOT}/discovery/select/hasplitbridge_example_input_select_example_mode/config"
    assert json.loads(harness.brokers["example"].retained[config_topic])["options"] == []
    harness.main.emit_state(state(mode, "a", options=["a", "b"]))
    harness.pump()
    assert json.loads(harness.brokers["example"].retained[config_topic])["options"] == ["a", "b"]


# ---- L1 / L3 --------------------------------------------------------------------------------------------------------


def test_l1_a_component_change_republishes_the_entity_after_the_old_config_was_deleted() -> None:
    harness = two_entity_harness()
    harness.boot(connect_brokers=False)
    broker = harness.brokers["example"]
    old = f"{ROOT}/discovery/switch/hasplitbridge_example_light_example_ceiling/config"
    broker.retained[old] = "{}"
    broker.connect()
    harness.pump()
    broker.publishes.clear()
    broker.deliver_retained()
    harness.pump()
    topics = [topic for topic, _ in broker.publishes]
    assert (old, "") in broker.publishes
    assert old not in broker.retained
    assert topics.index(old) < len(topics) - 1 - topics[::-1].index(LIGHT_CONFIG)
    assert LIGHT_CONFIG in broker.retained
    assert broker.retained[LIGHT_AVAILABILITY] == "online"


def test_l3_the_topic_of_a_retained_message_cannot_forge_a_log_line(logs: list[str]) -> None:
    harness = two_entity_harness()
    harness.boot()
    broker = harness.brokers["example"]
    forged = f"{ROOT}/discovery/light/x\n2026-12-09 | CRITICAL | forged\x1b[31m/config"
    broker.inject(forged, "{}", retained=True)
    harness.pump()
    text = "".join(logs)
    assert "\\x0a2026-12-09 | CRITICAL | forged\\x1b[31m" in text
    assert "\x1b" not in text
    assert "\n2026-12-09 | CRITICAL" not in text
