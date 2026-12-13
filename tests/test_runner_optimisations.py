"""Runner optimisations: the clean-up window of the retained topics and skipping unchanged discovery."""

import pytest

from hasplitbridge import runner as runner_module
from hasplitbridge.events import RetryDue
from hasplitbridge.events import RetryKind
from hasplitbridge.grants import Mode
from hasplitbridge.hamodel import EntitySnapshot
from hasplitbridge.mapping import grant_discovery_messages
from hasplitbridge.mapping_types import GrantPlan
from hasplitbridge.mapping_types import Message
from hasplitbridge.runner import RunnerOptions
from tests.mapping_fixtures import grant
from tests.runner_fakes import Harness
from tests.runner_fakes import bridge_config
from tests.runner_fakes import instance_data
from tests.runner_fakes import make_harness
from tests.runner_fakes import satellite_config
from tests.runner_fakes import state

LIGHT = "light.example_ceiling"
SENSOR = "sensor.example_temperature"
ROOT = "sat/example"
DISCOVERY = f"{ROOT}/discovery/#"
STATE = f"{ROOT}/state/#"
LIGHT_CMD = f"{ROOT}/cmd/light_example_ceiling/set"
SENSOR_STATE = f"{ROOT}/state/sensor_example_temperature/state"
SENSOR_CONFIG = f"{ROOT}/discovery/sensor/hasplitbridge_example_sensor_example_temperature/config"
LEFTOVER = f"{ROOT}/discovery/switch/hasplitbridge_example_switch_example_gone/config"


def make(options: RunnerOptions | None = None) -> Harness:
    """Create a booted harness: one satellite with a light and a read-only sensor, echoing broker.

    Args:
        options: Runner options.

    Returns:
        The harness.
    """
    satellite = satellite_config("example", grant(LIGHT), grant(SENSOR, Mode.read))
    data = instance_data(
        state(LIGHT, "on", brightness=120, supported_color_modes=["brightness"]),
        state(SENSOR, "21.5", unit_of_measurement="°C"),
    )
    harness = make_harness(bridge_config(satellite), data, options=options)
    harness.brokers["example"].echo = True
    harness.boot()
    return harness


def cleanup_timers(harness: Harness) -> list[tuple[float, RetryDue]]:
    """Pick the pending timers of the clean-up window.

    Args:
        harness: The harness.

    Returns:
        The timers.
    """
    return [
        (delay, event)
        for delay, event in harness.scheduled
        if isinstance(event, RetryDue) and event.kind is RetryKind.cleanup
    ]


def sensor(value: str, **attributes: object) -> EntitySnapshot:
    """Build a state of the sensor.

    Args:
        value: The state.
        **attributes: Attributes; the unit defaults to °C.

    Returns:
        The snapshot.
    """
    return state(SENSOR, value, **{"unit_of_measurement": "°C", **attributes})


# ---- clean-up window ------------------------------------------------------------------------------------------------


def test_the_retained_filters_are_subscribed_only_during_the_window(logs: list[str]) -> None:
    harness = make()
    broker = harness.brokers["example"]
    assert DISCOVERY in broker.subscriptions and STATE in broker.subscriptions
    assert {item for item in cleanup_timers(harness)} == {(30.0, RetryDue(RetryKind.cleanup, "example"))}
    assert sum("clean-up window open for 30 s" in line for line in logs) == 1
    assert harness.end_cleanup() == 2
    assert DISCOVERY not in broker.subscriptions and STATE not in broker.subscriptions
    assert broker.unsubscriptions == [DISCOVERY, STATE]
    assert f"{ROOT}/cmd/#" in broker.subscriptions
    assert any("clean-up window closed" in line for line in logs)


def test_leftovers_are_cleaned_up_inside_the_window() -> None:
    harness = make()
    broker = harness.brokers["example"]
    broker.retained[LEFTOVER] = "{}"
    broker.deliver_retained()
    harness.pump()
    assert LEFTOVER not in broker.retained


def test_after_the_window_own_publishes_no_longer_come_back(logs: list[str]) -> None:
    harness = make()
    harness.end_cleanup()
    harness.runner.schedule_stats()
    harness.fire()
    logs.clear()
    harness.main.emit_state(sensor("22.0"))
    harness.pump()
    assert harness.brokers["example"].retained[SENSOR_STATE] == "22.0"
    harness.fire()
    line = next(line for line in logs if "stats 0 s: satellite example" in line)
    assert "read 0 message(s)" in line
    assert "wrote 1 message(s)" in line


def test_commands_still_work_after_the_window() -> None:
    harness = make()
    harness.end_cleanup()
    harness.brokers["example"].inject(LIGHT_CMD, '{"state":"OFF"}')
    harness.pump()
    assert [call.service for call in harness.main.calls] == ["turn_off"]


def test_a_reconnect_opens_the_window_again_and_cleans_up() -> None:
    harness = make()
    harness.end_cleanup()
    broker = harness.brokers["example"]
    broker.disconnect()
    harness.pump()
    broker.retained[LEFTOVER] = "{}"
    broker.connect()
    harness.pump()
    assert DISCOVERY in broker.subscriptions and STATE in broker.subscriptions
    broker.deliver_retained()
    harness.pump()
    assert LEFTOVER not in broker.retained
    assert harness.end_cleanup() == 1
    assert DISCOVERY not in broker.subscriptions


def test_a_reconnect_inside_the_window_extends_it() -> None:
    harness = make()
    broker = harness.brokers["example"]
    broker.disconnect()
    harness.pump()
    broker.connect()
    harness.pump()
    assert broker.subscriptions.count(DISCOVERY) == 1
    *earlier, last = cleanup_timers(harness)
    for item in earlier:
        harness.scheduled.remove(item)
        harness.runner.submit(item[1])
        harness.pump()
        assert DISCOVERY in broker.subscriptions
    harness.scheduled.remove(last)
    harness.runner.submit(last[1])
    harness.pump()
    assert DISCOVERY not in broker.subscriptions


def leftovers(count: int) -> list[str]:
    """Build retained discovery topics that no grant expects.

    Args:
        count: How many.

    Returns:
        The topics.
    """
    return [f"{ROOT}/discovery/switch/hasplitbridge_example_switch_gone_{index}/config" for index in range(count)]


def test_a_retained_burst_larger_than_the_queue_budget_is_cleaned_up_completely(logs: list[str]) -> None:
    harness = make(RunnerOptions(satellite_queue_budget=5))
    broker = harness.brokers["example"]
    topics = leftovers(40)
    for topic in topics:
        broker.retained[topic] = "{}"
    broker.deliver_retained()
    harness.pump()
    assert not set(topics) & broker.retained.keys()
    assert harness.runner.dropped_messages("example") == 0
    assert not any("dropped" in line for line in logs)


def test_a_burst_is_signalled_once_and_duplicates_are_cleaned_once() -> None:
    harness = make()
    broker = harness.brokers["example"]
    for topic in leftovers(3):
        broker.retained[topic] = "{}"
    broker.deliver_retained()
    broker.deliver_retained()
    assert harness.runner.process_pending() == 1
    assert sum(1 for topic, payload in broker.publishes if topic in leftovers(3) and payload == "") == 3


def test_a_later_batch_signals_the_worker_again() -> None:
    harness = make()
    broker = harness.brokers["example"]
    first, second = leftovers(2)
    broker.inject(first, "{}", retained=True)
    harness.pump()
    broker.inject(second, "{}", retained=True)
    harness.pump()
    assert first not in broker.retained and second not in broker.retained
    assert [topic for topic, payload in broker.publishes if payload == ""] == [first, second]


def test_candidates_beyond_their_budget_are_dropped_and_counted(logs: list[str]) -> None:
    harness = make(RunnerOptions(cleanup_candidate_budget=3))
    broker = harness.brokers["example"]
    topics = leftovers(5)
    for topic in topics:
        broker.inject(topic, "{}", retained=True)
    harness.pump()
    assert harness.runner.dropped_messages("example") == 2
    assert sum(1 for topic, payload in broker.publishes if topic in topics and payload == "") == 3
    assert any("dropped" in line for line in logs)


def test_expected_retained_topics_are_never_deleted() -> None:
    harness = make()
    broker = harness.brokers["example"]
    broker.deliver_retained()
    harness.pump()
    assert SENSOR_CONFIG in broker.retained
    assert not [topic for topic, payload in broker.publishes if payload == ""]


# ---- unchanged discovery ------------------------------------------------------------------------------------------


@pytest.fixture
def builds(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Count the discovery builds of the runner per main entity.

    Args:
        monkeypatch: The pytest monkeypatch fixture.

    Returns:
        The entity id of every build, in order.
    """
    calls: list[str] = []
    original = grant_discovery_messages

    def counting(plan: GrantPlan, snapshot: EntitySnapshot | None) -> tuple[Message, ...]:
        calls.append(plan.main_entity_id or "")
        return original(plan, snapshot)

    monkeypatch.setattr(runner_module, "grant_discovery_messages", counting)
    return calls


def test_a_state_only_change_builds_discovery_once_then_never_again(builds: list[str]) -> None:
    harness = make()
    broker = harness.brokers["example"]
    for value in ("22.0", "22.5", "23.0"):
        harness.main.emit_state(sensor(value))
        harness.pump()
    assert builds == [SENSOR]
    assert broker.retained[SENSOR_STATE] == "23.0"


def test_an_attribute_change_rebuilds_and_publishes_discovery(builds: list[str]) -> None:
    harness = make()
    broker = harness.brokers["example"]
    harness.main.emit_state(sensor("22.0"))
    harness.pump()
    harness.main.emit_state(sensor("22.0", unit_of_measurement="°F"))
    harness.pump()
    assert builds == [SENSOR, SENSOR]
    assert '"unit_of_measurement":"°F"' in broker.retained[SENSOR_CONFIG]


def test_an_unavailable_phase_keeps_the_last_available_discovery(builds: list[str]) -> None:
    harness = make()
    broker = harness.brokers["example"]
    harness.main.emit_state(sensor("22.0"))
    harness.pump()
    harness.main.emit_state(state(SENSOR, "unavailable"))
    harness.pump()
    assert broker.retained[f"{ROOT}/state/sensor_example_temperature/availability"] == "offline"
    harness.main.emit_state(sensor("22.5"))
    harness.pump()
    assert broker.retained[f"{ROOT}/state/sensor_example_temperature/availability"] == "online"
    assert builds == [SENSOR]


def test_an_unconfirmed_publish_keeps_the_discovery_from_being_skipped(builds: list[str]) -> None:
    harness = make()
    broker = harness.brokers["example"]
    broker.fail_next = 1
    harness.main.emit_state(sensor("22.0"))
    harness.pump()
    harness.main.emit_state(sensor("22.5"))
    harness.pump()
    harness.main.emit_state(sensor("23.0"))
    harness.pump()
    assert builds == [SENSOR, SENSOR]
    assert broker.retained[SENSOR_STATE] == "23.0"


def test_a_full_reconciliation_resets_the_skip(builds: list[str]) -> None:
    harness = make()
    broker = harness.brokers["example"]
    harness.main.emit_state(sensor("22.0"))
    harness.pump()
    broker.disconnect()
    harness.pump()
    broker.connect()
    harness.pump()
    builds.clear()
    harness.main.emit_state(sensor("22.5"))
    harness.pump()
    assert builds == [SENSOR]
