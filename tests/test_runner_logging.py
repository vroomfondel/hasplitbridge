"""Operational log lines of the runner: addresses, subscriptions, reconciliation counts, plan sizes, statistics."""

from hasplitbridge.events import StatsDue
from hasplitbridge.grants import Mode
from hasplitbridge.ports import MainLinkError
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
OTHER = "sensor.example_other"
LIGHT_CMD = "sat/example/cmd/light_example_ceiling/set"


def make(stats_interval: float = 60.0) -> Harness:
    """Create a harness with one satellite granting a light and a read-only sensor.

    Args:
        stats_interval: Statistics interval in seconds.

    Returns:
        The harness, not booted.
    """
    satellite = satellite_config("example", grant(LIGHT), grant(SENSOR, Mode.read))
    data = instance_data(
        state(LIGHT, "on", brightness=120, supported_color_modes=["brightness"]),
        state(SENSOR, "21.5"),
        state(OTHER, "1"),
    )
    return make_harness(bridge_config(satellite), data, options=RunnerOptions(stats_interval_seconds=stats_interval))


def lines_with(logs: list[str], text: str) -> list[str]:
    """Pick the log lines that contain a text.

    Args:
        logs: All captured lines.
        text: The text.

    Returns:
        The matching lines.
    """
    return [line for line in logs if text in line]


def fire_stats(harness: Harness) -> None:
    """Fire the pending statistics timer (only that one) and process it.

    Args:
        harness: The harness.
    """
    due = [item for item in harness.scheduled if isinstance(item[1], StatsDue)]
    assert len(due) == 1
    harness.scheduled.remove(due[0])
    harness.runner.submit(due[0][1])
    harness.pump()


def test_broker_lines_name_the_address_and_the_subscribed_filters(logs: list[str]) -> None:
    harness = make()
    harness.boot()
    assert lines_with(logs, "satellite example: broker broker-example.example.com:1883 (TLS off) connected")
    subscribed = lines_with(logs, "satellite example: subscribed to ")
    assert len(subscribed) == 1
    assert "sat/example/cmd/#" in subscribed[0]
    harness.brokers["example"].disconnect()
    harness.pump()
    assert lines_with(logs, "broker broker-example.example.com:1883 (TLS off) connection lost")


def test_reconciliation_and_plan_lines_carry_counts(logs: list[str]) -> None:
    harness = make()
    harness.boot()
    plan = lines_with(logs, "satellite example: plan with 2 grant(s)")
    assert len(plan) == 1
    assert "0 guarded" in plan[0]
    reconciled = lines_with(logs, "satellite example: reconciled (complete)")
    assert len(reconciled) == 1
    assert "0 unchanged, 0 unconfirmed" in reconciled[0]
    assert " discovery and " in reconciled[0]


def test_statistics_count_upstream_and_downstream_traffic_per_interval(logs: list[str]) -> None:
    harness = make()
    harness.boot()
    harness.runner.schedule_stats()
    assert [delay for delay, event in harness.scheduled if isinstance(event, StatsDue)] == [60.0]
    fire_stats(harness)
    logs.clear()
    harness.clock[0] += 60.0
    harness.main.emit_state(state(LIGHT, "off", brightness=0, supported_color_modes=["brightness"]))
    harness.main.emit_state(state(OTHER, "2"))
    harness.main.emit_state(state(OTHER, "3"))
    harness.main.emit_registry_change()
    harness.pump()
    broker = harness.brokers["example"]
    broker.inject(LIGHT_CMD, '{"state":"ON"}')
    broker.inject(LIGHT_CMD, "not json")
    harness.pump()
    fire_stats(harness)
    main = lines_with(logs, "stats 60 s: main instance connected")
    assert len(main) == 1
    assert "read 3 state event(s) (1 granted), 1 registry event(s)" in main[0]
    assert "wrote 1 service call(s) (0 failed), 1 registry reload(s)" in main[0]
    satellite = lines_with(logs, "stats 60 s: satellite example broker connected")
    assert len(satellite) == 1
    assert "read 2 message(s) (0 dropped)" in satellite[0]
    assert "commands 1 executed, 1 rejected, 0 failed" in satellite[0]
    assert "wrote 0 message(s)" not in satellite[0]
    assert [delay for delay, event in harness.scheduled if isinstance(event, StatsDue)] == [60.0]


def test_statistics_restart_from_zero_after_each_interval(logs: list[str]) -> None:
    harness = make()
    harness.boot()
    harness.runner.schedule_stats()
    harness.main.emit_state(state(OTHER, "2"))
    harness.pump()
    fire_stats(harness)
    logs.clear()
    fire_stats(harness)
    assert lines_with(logs, "read 0 state event(s) (0 granted)")
    assert lines_with(logs, "read 0 message(s) (0 dropped); wrote 0 message(s) (0 unconfirmed), 0 unchanged")


def test_failed_service_calls_are_counted(logs: list[str]) -> None:
    harness = make()
    harness.boot()
    harness.runner.schedule_stats()
    harness.main.call_error = MainLinkError("timeout")
    harness.brokers["example"].inject(LIGHT_CMD, '{"state":"ON"}')
    harness.pump()
    fire_stats(harness)
    assert lines_with(logs, "wrote 1 service call(s) (1 failed)")
    assert lines_with(logs, "commands 0 executed, 0 rejected, 1 failed")


def test_an_interval_of_zero_schedules_no_statistics(logs: list[str]) -> None:
    harness = make(stats_interval=0)
    harness.boot()
    harness.runner.schedule_stats()
    assert not [event for _, event in harness.scheduled if isinstance(event, StatsDue)]
    harness.runner.shutdown()
    assert not lines_with(logs, "stats ")


def test_shutdown_logs_the_last_statistics(logs: list[str]) -> None:
    harness = make()
    harness.boot()
    harness.runner.shutdown()
    assert lines_with(logs, "satellite example broker")
    assert lines_with(logs, ": main instance ")
    assert logs[-1].rstrip().endswith("bridge stopped")


def test_debug_lines_show_state_changes_publishes_and_message_routing(logs: list[str]) -> None:
    harness = make()
    harness.boot()
    logs.clear()
    harness.main.emit_state(state(SENSOR, "22.0"))
    harness.pump()
    assert lines_with(logs, f"state of {SENSOR}: 21.5 -> 22.0")
    assert lines_with(logs, "satellite example: published sat/example/state/sensor_example_temperature/state (4 bytes)")
    harness.brokers["example"].inject(LIGHT_CMD, '{"state":"ON"}')
    harness.pump()
    assert lines_with(logs, f"satellite example: message on {LIGHT_CMD} (14 bytes) -> command")


def test_state_events_of_other_entities_never_reach_the_log(logs: list[str]) -> None:
    harness = make()
    harness.boot()
    harness.main.emit_state(state(OTHER, "2"))
    harness.pump()
    assert OTHER not in "".join(logs)
