"""Tests of the runner: main instance (US-003), brokers (US-004), clean-up and reconciliation (US-009), shutdown."""

import threading
import time
from collections.abc import Callable

from hasplitbridge.backoff import BackoffPolicy
from hasplitbridge.events import StateChanged
from hasplitbridge.grants import Mode
from hasplitbridge.ports import StateChange
from tests.mapping_fixtures import grant
from tests.runner_fakes import FakeBroker
from tests.runner_fakes import Harness
from tests.runner_fakes import bridge_config
from tests.runner_fakes import instance_data
from tests.runner_fakes import make_harness
from tests.runner_fakes import satellite_config
from tests.runner_fakes import state

LIGHT = "light.example_ceiling"
SWITCH = "switch.example_relay"
SENSOR = "sensor.example_temperature"
OTHER = "sensor.example_other"
ROOT = "sat/example"
LIGHT_STATE = f"{ROOT}/state/light_example_ceiling/state"
LIGHT_AVAILABILITY = f"{ROOT}/state/light_example_ceiling/availability"
LIGHT_CONFIG = f"{ROOT}/discovery/light/hasplitbridge_example_light_example_ceiling/config"
BRIDGE_STATUS = f"{ROOT}/bridge/status"


def make(*, second: bool = False, stop_after_waits: int | None = None, policy: BackoffPolicy | None = None) -> Harness:
    """Create the standard harness: one (or two) satellites, a light, a switch and a sensor.

    Args:
        second: Add a second satellite ``second`` that grants the sensor.
        stop_after_waits: Passed to :func:`make_harness`.
        policy: Back-off parameters.

    Returns:
        The harness.
    """
    satellites = [satellite_config("example", grant(LIGHT), grant(SWITCH), grant(SENSOR, Mode.read))]
    if second:
        satellites.append(satellite_config("second", grant(SENSOR, Mode.read)))
    data = instance_data(
        state(LIGHT, "on", brightness=120, supported_color_modes=["brightness"]),
        state(SWITCH, "off"),
        state(SENSOR, "21.5"),
        state(OTHER, "1"),
    )
    return make_harness(bridge_config(*satellites), data, stop_after_waits=stop_after_waits, policy=policy)


# ---- US-003 ---------------------------------------------------------------------------------------------------------


def test_initial_states_of_granted_entities_are_loaded_and_published() -> None:
    harness = make()
    harness.boot()
    broker = harness.brokers["example"]
    assert harness.runner.snapshot_ids == {LIGHT, SWITCH, SENSOR}
    assert broker.retained[LIGHT_STATE] == '{"state":"ON"}'
    assert broker.retained[f"{ROOT}/state/sensor_example_temperature/state"] == "21.5"
    assert harness.main.subscriptions == 1


def test_ungranted_entity_changes_are_neither_stored_nor_published() -> None:
    harness = make()
    harness.boot()
    harness.clear_publishes()
    harness.main.emit_state(state(OTHER, "2"))
    harness.runner.submit(StateChanged(StateChange(entity_id=OTHER, new_state=state(OTHER, "3"))))
    harness.pump()
    assert harness.brokers["example"].publishes == []
    assert OTHER not in harness.runner.snapshot_ids


def test_granted_state_change_is_published() -> None:
    harness = make()
    harness.boot()
    harness.clear_publishes()
    harness.main.emit_state(state(LIGHT, "off", brightness=120, supported_color_modes=["brightness"]))
    harness.pump()
    assert harness.brokers["example"].publishes == [(LIGHT_STATE, '{"state":"OFF"}')]


def test_discovery_is_republished_only_when_its_payload_changed() -> None:
    mode = "input_select.example_mode"
    config = bridge_config(satellite_config("example", grant(mode)))
    harness = make_harness(config, instance_data(state(mode, "a", options=["a", "b"])))
    harness.boot()
    harness.clear_publishes()
    harness.main.emit_state(state(mode, "b", options=["a", "b"]))
    harness.pump()
    broker = harness.brokers["example"]
    assert broker.count(f"{ROOT}/discovery/") == 0
    assert broker.count(f"{ROOT}/state/") == 1
    harness.main.emit_state(state(mode, "b", options=["a", "b", "c"]))
    harness.pump()
    assert broker.count(f"{ROOT}/discovery/") == 1


def test_malformed_state_is_dropped_with_a_warning(logs: list[str]) -> None:
    harness = make()
    harness.boot()
    harness.clear_publishes()
    harness.main.emit_state(None, entity_id=LIGHT, malformed=True)
    harness.pump()
    assert harness.brokers["example"].publishes == []
    assert LIGHT in harness.runner.snapshot_ids
    assert any("malformed state of granted entity light.example_ceiling dropped" in line for line in logs)


def test_state_change_between_subscribe_and_load_is_not_lost() -> None:
    harness = make()
    harness.main.during_load = lambda: harness.main.emit_state(
        state(LIGHT, "off", brightness=120, supported_color_modes=["brightness"])
    )
    harness.boot()
    assert harness.brokers["example"].retained[LIGHT_STATE] == '{"state":"OFF"}'


def test_connection_loss_backs_off_growing_and_capped_then_reconciles_everything() -> None:
    harness = make()
    harness.boot()
    broker = harness.brokers["example"]
    harness.main.drop()
    harness.pump()
    assert broker.retained[BRIDGE_STATUS] == "offline"
    harness.clear_publishes()
    harness.main.fail_connects = 8
    assert harness.runner.connect_main_with_backoff()
    assert harness.waits == [1.0, 2.0, 4.0, 8.0, 16.0, 32.0, 60.0, 60.0]
    harness.pump()
    topics = [topic for topic, _ in broker.publishes]
    assert LIGHT_CONFIG in topics
    assert LIGHT_STATE in topics
    assert topics[-1] == BRIDGE_STATUS
    assert broker.retained[BRIDGE_STATUS] == "online"
    assert harness.main.subscriptions == 2


def test_reconnect_reloads_all_states() -> None:
    harness = make()
    harness.boot()
    harness.main.drop()
    harness.pump()
    harness.main.data = instance_data(state(LIGHT, "off", supported_color_modes=["onoff"]), state(SWITCH, "on"))
    assert harness.runner.connect_main()
    harness.pump()
    broker = harness.brokers["example"]
    assert broker.retained[LIGHT_STATE] == '{"state":"OFF"}'
    assert broker.retained[f"{ROOT}/state/sensor_example_temperature/availability"] == "offline"


def test_stop_ends_the_retry_loop() -> None:
    harness = make(stop_after_waits=3)
    harness.main.fail_connects = 100
    assert not harness.runner.connect_main_with_backoff()
    assert harness.waits == [1.0, 2.0, 4.0]


def test_links_start_at_start_up_but_subscribe_only_after_the_main_instance_was_read() -> None:
    harness = make()
    harness.main.fail_connects = 1
    harness.runner.start_links()
    broker = harness.brokers["example"]
    assert broker.started
    assert not harness.runner.connect_main()
    broker.connect()
    harness.pump()
    assert broker.subscriptions == []
    assert broker.retained[BRIDGE_STATUS] == "offline"
    assert LIGHT_CONFIG not in broker.retained
    assert harness.runner.connect_main()
    harness.pump()
    assert len(broker.subscriptions) == 4
    assert broker.retained[BRIDGE_STATUS] == "online"
    assert LIGHT_CONFIG in broker.retained


# ---- US-004 ---------------------------------------------------------------------------------------------------------


def test_topics_follow_the_schema_and_the_links_subscribe_to_the_expected_filters() -> None:
    harness = make()
    harness.boot()
    broker = harness.brokers["example"]
    assert broker.subscriptions == [f"{ROOT}/cmd/#", f"{ROOT}/status", f"{ROOT}/discovery/#", f"{ROOT}/state/#"]
    assert all(topic.startswith(f"{ROOT}/") for topic, _ in broker.publishes)
    assert broker.retained[BRIDGE_STATUS] == "online"
    kinds = {topic.split("/")[2] for topic, _ in broker.publishes}
    assert kinds <= {"discovery", "state", "bridge"}


def test_online_is_published_last_after_discovery_and_states() -> None:
    harness = make()
    harness.boot()
    topics = [topic for topic, _ in harness.brokers["example"].publishes]
    assert topics[-1] == BRIDGE_STATUS
    assert topics.index(LIGHT_CONFIG) < topics.index(LIGHT_STATE) < len(topics) - 1


def test_online_only_while_the_main_instance_is_connected() -> None:
    harness = make()
    harness.boot(connect_brokers=False)
    harness.main.drop()
    harness.pump()
    broker = harness.brokers["example"]
    broker.connect()
    harness.pump()
    assert broker.retained[BRIDGE_STATUS] == "offline"
    assert harness.runner.connect_main()
    harness.pump()
    assert broker.retained[BRIDGE_STATUS] == "online"


def test_losing_the_main_instance_publishes_offline_to_every_satellite() -> None:
    harness = make(second=True)
    harness.boot()
    assert {name: b.retained[f"sat/{name}/bridge/status"] for name, b in harness.brokers.items()} == {
        "example": "online",
        "second": "online",
    }
    harness.main.drop()
    harness.pump()
    assert {name: b.retained[f"sat/{name}/bridge/status"] for name, b in harness.brokers.items()} == {
        "example": "offline",
        "second": "offline",
    }


def test_an_incomplete_reconciliation_does_not_report_online() -> None:
    harness = make()
    harness.boot(connect_brokers=False)
    broker = harness.brokers["example"]
    broker.publish_ok = False
    broker.connect()
    harness.pump()
    assert BRIDGE_STATUS not in broker.retained
    broker.publish_ok = True
    harness.main.emit_state(state(SENSOR, "22.0"))
    harness.pump()
    assert broker.retained[BRIDGE_STATUS] == "online"


def test_a_reconnecting_broker_is_reconciled_without_extra_traffic_on_the_other_satellite() -> None:
    harness = make(second=True)
    harness.boot()
    harness.clear_publishes()
    first, other = harness.brokers["example"], harness.brokers["second"]
    first.disconnect()
    harness.pump()
    first.connect()
    harness.pump()
    assert other.publishes == []
    assert (LIGHT_CONFIG, first.retained[LIGHT_CONFIG]) in first.publishes
    assert first.publishes[-1] == (BRIDGE_STATUS, "online")


def test_a_broker_that_never_connects_does_not_affect_the_other_satellite() -> None:
    harness = make(second=True)
    harness.boot(connect_brokers=False)
    harness.brokers["second"].connect()
    harness.pump()
    harness.main.emit_state(state(SENSOR, "23.0"))
    harness.pump()
    assert harness.brokers["second"].retained["sat/second/state/sensor_example_temperature/state"] == "23.0"
    assert harness.brokers["example"].publishes == []
    assert harness.brokers["example"].started


# ---- US-009 ---------------------------------------------------------------------------------------------------------

REVOKED_CONFIG = f"{ROOT}/discovery/light/hasplitbridge_example_light_revoked/config"
REVOKED_STATE = f"{ROOT}/state/light_revoked/state"
REVOKED_AVAILABILITY = f"{ROOT}/state/light_revoked/availability"


def seed_leftovers(broker: FakeBroker) -> None:
    """Put the retained leftovers of a revoked grant on the fake broker.

    Args:
        broker: The broker.
    """
    broker.retained.update({REVOKED_CONFIG: "{}", REVOKED_STATE: "ON", REVOKED_AVAILABILITY: "online"})


def test_revoked_discovery_and_state_topics_are_deleted_and_expected_ones_kept() -> None:
    harness = make()
    harness.boot(connect_brokers=False)
    broker = harness.brokers["example"]
    seed_leftovers(broker)
    broker.connect()
    harness.pump()
    expected_before = {topic: payload for topic, payload in broker.retained.items() if "revoked" not in topic}
    broker.deliver_retained()
    harness.pump()
    assert not any("revoked" in topic for topic in broker.retained)
    assert {topic: payload for topic, payload in broker.retained.items()} == expected_before
    deletions = [topic for topic, payload in broker.publishes if payload == ""]
    assert sorted(deletions) == sorted([REVOKED_CONFIG, REVOKED_STATE, REVOKED_AVAILABILITY])


def test_cleanup_runs_again_after_every_reconnect() -> None:
    harness = make()
    harness.boot()
    broker = harness.brokers["example"]
    broker.disconnect()
    harness.pump()
    seed_leftovers(broker)
    broker.connect()
    harness.pump()
    broker.deliver_retained()
    harness.pump()
    assert REVOKED_CONFIG not in broker.retained


def test_our_own_echoes_never_lead_to_another_publish() -> None:
    harness = make()
    harness.boot(connect_brokers=False)
    broker = harness.brokers["example"]
    broker.echo = True
    seed_leftovers(broker)
    broker.connect()
    harness.pump()
    broker.deliver_retained()
    harness.pump()
    deletions = [topic for topic, payload in broker.publishes if payload == ""]
    assert sorted(deletions) == sorted([REVOKED_CONFIG, REVOKED_STATE, REVOKED_AVAILABILITY])
    count = len(broker.publishes)
    broker.deliver_retained()
    harness.pump()
    assert len(broker.publishes) == count


def test_a_live_message_on_an_unexpected_topic_is_not_deleted() -> None:
    harness = make()
    harness.boot()
    harness.clear_publishes()
    harness.brokers["example"].inject(REVOKED_CONFIG, "{}", retained=False)
    harness.brokers["example"].inject(REVOKED_CONFIG, "", retained=True)
    harness.pump()
    assert harness.brokers["example"].publishes == []


def test_satellite_restart_republishes_discovery_and_states() -> None:
    harness = make()
    harness.boot()
    harness.clear_publishes()
    harness.brokers["example"].inject(f"{ROOT}/status", "online")
    harness.pump()
    broker = harness.brokers["example"]
    topics = [topic for topic, _ in broker.publishes]
    assert LIGHT_CONFIG in topics
    assert LIGHT_STATE in topics
    assert topics[-1] == BRIDGE_STATUS


def test_other_status_payloads_are_ignored(logs: list[str]) -> None:
    harness = make()
    harness.boot()
    harness.clear_publishes()
    harness.brokers["example"].inject(f"{ROOT}/status", "offline")
    harness.brokers["example"].inject(f"{ROOT}/status", "online", retained=True)
    harness.brokers["example"].inject(f"{ROOT}/status", "garbage")
    harness.pump()
    assert harness.brokers["example"].publishes == []
    assert any("status message ignored" in line for line in logs)


def test_a_disappearing_entity_is_marked_offline_with_a_warning(logs: list[str]) -> None:
    harness = make()
    harness.boot()
    harness.clear_publishes()
    harness.main.emit_state(None, entity_id=LIGHT)
    harness.pump()
    broker = harness.brokers["example"]
    assert broker.publishes == [(LIGHT_AVAILABILITY, "offline")]
    assert LIGHT_CONFIG in broker.retained
    assert any("WARNING" in line and "light.example_ceiling disappeared" in line for line in logs)


def test_an_entity_missing_at_start_up_is_offline_with_a_warning(logs: list[str]) -> None:
    harness = make()
    harness.main.data = instance_data(state(SWITCH, "off"), state(SENSOR, "1"))
    harness.boot()
    broker = harness.brokers["example"]
    assert broker.retained[LIGHT_AVAILABILITY] == "offline"
    assert LIGHT_CONFIG in broker.retained
    assert any("WARNING" in line and "light.example_ceiling does not exist" in line for line in logs)


def test_an_entity_that_returns_is_available_again() -> None:
    harness = make()
    harness.boot()
    harness.main.emit_state(None, entity_id=LIGHT)
    harness.pump()
    harness.main.emit_state(state(LIGHT, "on", supported_color_modes=["onoff"]))
    harness.pump()
    assert harness.brokers["example"].retained[LIGHT_AVAILABILITY] == "online"


# ---- shutdown and threads -------------------------------------------------------------------------------------------


def test_shutdown_publishes_offline_stops_the_links_and_closes_the_main_instance() -> None:
    harness = make(second=True)
    harness.boot()
    harness.clear_publishes()
    harness.runner.shutdown()
    for name, broker in harness.brokers.items():
        assert broker.stopped
        assert broker.events == [f"publish sat/{name}/bridge/status", "stop"]
        assert broker.publishes == [(f"sat/{name}/bridge/status", "offline")]
    assert harness.main.closes >= 1
    harness.main.emit_state(state(SENSOR, "99"))
    assert harness.runner.process_pending() == 0


def wait_until(condition: Callable[[], bool], seconds: float = 5.0) -> bool:
    """Poll a condition with millisecond sleeps.

    Args:
        condition: The condition.
        seconds: Give up after this long.

    Returns:
        Whether the condition became true.
    """
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.001)
    return False


def test_threads_run_the_service_and_shutdown_joins_them() -> None:
    harness = make()
    harness.runner.start()
    broker = harness.brokers["example"]
    assert wait_until(lambda: broker.started)
    broker.connect()
    assert wait_until(lambda: broker.retained.get(BRIDGE_STATUS) == "online")
    harness.runner.shutdown()
    assert broker.retained[BRIDGE_STATUS] == "offline"
    assert broker.stopped
    names = {thread.name for thread in threading.enumerate()}
    assert "hasplitbridge-worker" not in names
    assert "hasplitbridge-main-link" not in names
