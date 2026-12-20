"""Start-up of the main instance: the bridge waits for it and reconciles completely once it has started."""

from hasplitbridge.grants import Mode
from hasplitbridge.ports import MainLinkError
from hasplitbridge.registry import MainInstanceData
from hasplitbridge.runner import RunnerOptions
from tests.mapping_fixtures import grant
from tests.runner_fakes import Harness
from tests.runner_fakes import bridge_config
from tests.runner_fakes import instance_data
from tests.runner_fakes import make_harness
from tests.runner_fakes import satellite_config
from tests.runner_fakes import state

SWITCH = "switch.example_relay"
SENSOR = "sensor.example_temperature"
LIGHT = "light.example_ceiling"
ROOT = "sat/example"
SWITCH_AVAILABILITY = f"{ROOT}/state/switch_example_relay/availability"
SENSOR_AVAILABILITY = f"{ROOT}/state/sensor_example_temperature/availability"
SENSOR_STATE = f"{ROOT}/state/sensor_example_temperature/state"
BRIDGE_STATUS = f"{ROOT}/bridge/status"


def make(options: RunnerOptions | None = None) -> Harness:
    """Create a harness whose main instance is still starting and knows only the switch.

    Args:
        options: Runner options; short start-up timing by default.

    Returns:
        The harness, not booted.
    """
    config = bridge_config(satellite_config("example", grant(SWITCH), grant(SENSOR, Mode.read), grant(LIGHT)))
    harness = make_harness(
        config,
        instance_data(state(SWITCH, "off")),
        options=options or RunnerOptions(startup_timeout_seconds=20.0, startup_poll_seconds=5.0),
    )
    harness.main.running = False
    return harness


def complete_data() -> MainInstanceData:
    """Build what the fully started main instance returns.

    Returns:
        The data with every granted entity.
    """
    return instance_data(
        state(SWITCH, "off"),
        state(SENSOR, "21.5"),
        state(LIGHT, "on", brightness=120, supported_color_modes=["brightness"]),
    )


def test_the_read_waits_until_the_main_instance_is_running() -> None:
    harness = make()
    harness.main.becomes_running_after = 2
    harness.main.data = complete_data()
    harness.boot()
    assert harness.waits == [5.0, 5.0]
    assert harness.runner.snapshot_ids == {SWITCH, SENSOR, LIGHT}
    broker = harness.brokers["example"]
    assert broker.retained[SENSOR_AVAILABILITY] == "online"
    assert broker.retained[BRIDGE_STATUS] == "online"


def test_a_timeout_reads_anyway_and_core_config_updated_reconciles_completely(logs: list[str]) -> None:
    harness = make()
    harness.boot()
    assert harness.waits == [5.0, 5.0, 5.0, 5.0]
    assert any("WARNING" in line and "still starting after 20 s" in line for line in logs)
    broker = harness.brokers["example"]
    assert broker.retained[SENSOR_AVAILABILITY] == "offline"
    assert harness.runner.snapshot_ids == {SWITCH}
    harness.main.data = complete_data()
    harness.main.emit_core_started()
    harness.pump()
    assert harness.runner.snapshot_ids == {SWITCH, SENSOR, LIGHT}
    assert broker.retained[SENSOR_AVAILABILITY] == "online"
    assert broker.retained[SENSOR_STATE] == "21.5"
    assert broker.retained[BRIDGE_STATUS] == "online"


def test_core_config_updated_after_a_complete_read_does_not_read_again() -> None:
    harness = make()
    harness.main.running = True
    harness.main.data = complete_data()
    harness.boot()
    harness.clear_publishes()
    harness.main.emit_core_started()
    harness.pump()
    assert harness.brokers["example"].publishes == []


def test_core_config_updated_before_the_read_is_handled_is_not_lost() -> None:
    harness = make()
    harness.main.becomes_running_after = None
    harness.runner.start_links()
    assert harness.runner.connect_main()
    harness.main.data = complete_data()
    harness.main.emit_core_started()
    harness.pump()
    assert harness.runner.snapshot_ids == {SWITCH, SENSOR, LIGHT}


def test_core_config_updated_while_still_starting_keeps_waiting_for_the_next_one() -> None:
    harness = make()
    harness.boot()
    harness.main.data = complete_data()
    harness.clear_publishes()
    harness.main.emit_core_started(running=False)
    harness.pump()
    assert harness.runner.snapshot_ids == {SWITCH}
    assert harness.brokers["example"].publishes == []
    harness.main.emit_core_started()
    harness.pump()
    assert harness.runner.snapshot_ids == {SWITCH, SENSOR, LIGHT}
    harness.clear_publishes()
    harness.main.emit_core_started()
    harness.pump()
    assert harness.brokers["example"].publishes == []


def test_a_failed_second_read_is_retried() -> None:
    harness = make()
    harness.boot()
    harness.main.data = complete_data()
    harness.main.load_error = MainLinkError("boom")
    harness.main.emit_core_started()
    harness.pump()
    assert harness.runner.snapshot_ids == {SWITCH}
    retries = [item for item in harness.scheduled if type(item[1]).__name__ == "CoreStarted"]
    assert retries
    harness.main.load_error = None
    harness.fire()
    assert harness.runner.snapshot_ids == {SWITCH, SENSOR, LIGHT}


def test_known_states_are_kept_when_a_restarted_main_instance_is_read_early() -> None:
    harness = make()
    harness.main.running = True
    harness.main.data = complete_data()
    harness.boot()
    broker = harness.brokers["example"]
    harness.main.drop()
    harness.pump()
    harness.main.running = False
    harness.main.data = instance_data(state(SWITCH, "off"))
    assert harness.runner.connect_main()
    harness.pump()
    assert harness.runner.snapshot_ids == {SWITCH, SENSOR, LIGHT}
    assert broker.retained[SENSOR_AVAILABILITY] == "online"
    assert broker.retained[SENSOR_STATE] == "21.5"


def test_a_stop_while_waiting_abandons_the_connect() -> None:
    config = bridge_config(satellite_config("example", grant(SWITCH)))
    harness = make_harness(
        config,
        instance_data(state(SWITCH, "off")),
        stop_after_waits=1,
        options=RunnerOptions(startup_timeout_seconds=20.0, startup_poll_seconds=5.0),
    )
    harness.main.running = False
    harness.runner.start_links()
    assert not harness.runner.connect_main()
    assert harness.main.closes == 1


def test_a_zero_timeout_does_not_wait() -> None:
    harness = make(RunnerOptions(startup_timeout_seconds=0.0))
    harness.boot()
    assert harness.waits == []
    assert harness.runner.snapshot_ids == {SWITCH}


def test_a_burst_of_registry_events_queues_one_reload() -> None:
    harness = make()
    harness.main.running = True
    harness.boot()
    for _ in range(50):
        harness.main.emit_registry_change()
    handled = harness.runner.process_pending()
    assert handled == 1
    harness.main.emit_registry_change()
    assert harness.runner.process_pending() == 1
