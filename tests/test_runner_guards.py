"""Runtime guard changes (FR-21, US-017): a label that appears makes a controllable entity display-only."""

from hasplitbridge.grants import GlobalConfig
from hasplitbridge.grants import Mode
from hasplitbridge.ports import MainLinkError
from hasplitbridge.registry import Registries
from tests.mapping_fixtures import grant
from tests.runner_fakes import Harness
from tests.runner_fakes import bridge_config
from tests.runner_fakes import instance_data
from tests.runner_fakes import label_registries
from tests.runner_fakes import make_harness
from tests.runner_fakes import satellite_config
from tests.runner_fakes import state

RELAY = "switch.example_relay"
SENSOR = "sensor.example_temperature"
SWITCH_CONFIG = "sat/example/discovery/switch/hasplitbridge_example_switch_example_relay/config"
BINARY_CONFIG = "sat/example/discovery/binary_sensor/hasplitbridge_example_switch_example_relay/config"
RELAY_CMD = "sat/example/cmd/switch_example_relay/set"
LABEL = "example_guarded"


def make(*, registries: Registries | None = None, actions: list[str] | None = None) -> Harness:
    """Create a booted harness with one switch grant and the guarded label configured.

    Args:
        registries: Registries of the main instance at start-up.
        actions: Optional explicit action list of the switch grant.

    Returns:
        The booted harness.
    """
    fields: dict[str, list[str]] = {} if actions is None else {"actions": actions}
    config = bridge_config(
        satellite_config("example", grant(RELAY, **fields), grant(SENSOR, Mode.read)),
        global_config=GlobalConfig(guarded_label=LABEL),
    )
    harness = make_harness(config, instance_data(state(RELAY, "off"), state(SENSOR, "1"), registries=registries))
    harness.boot()
    return harness


def test_a_switch_without_label_is_controllable() -> None:
    harness = make()
    assert SWITCH_CONFIG in harness.brokers["example"].retained
    harness.brokers["example"].inject(RELAY_CMD, "ON")
    harness.pump()
    assert len(harness.main.calls) == 1


def test_a_label_set_afterwards_removes_the_old_config_before_the_new_one_and_blocks_commands(logs: list[str]) -> None:
    harness = make()
    broker = harness.brokers["example"]
    harness.clear_publishes()
    harness.main.registries = label_registries(RELAY, LABEL)
    harness.main.emit_registry_change()
    harness.pump()
    assert SWITCH_CONFIG not in broker.retained
    assert BINARY_CONFIG in broker.retained
    assert broker.publishes.index((SWITCH_CONFIG, "")) < [topic for topic, _ in broker.publishes].index(BINARY_CONFIG)
    broker.inject(RELAY_CMD, "ON")
    harness.pump()
    assert harness.main.calls == []
    text = "".join(logs)
    assert "reason=unknown_topic" in text
    assert "switch.example_relay is guarded now (label_on_entity)" in text
    assert "display-only" in text


def test_a_label_on_the_device_also_tightens() -> None:
    harness = make()
    harness.main.registries = label_registries(RELAY, LABEL, on_device=True)
    harness.main.emit_registry_change()
    harness.pump()
    assert BINARY_CONFIG in harness.brokers["example"].retained


def test_a_guarded_entity_with_an_explicit_action_list_stays_controllable(logs: list[str]) -> None:
    harness = make(actions=["turn_on"])
    harness.main.registries = label_registries(RELAY, LABEL)
    harness.main.emit_registry_change()
    harness.pump()
    assert SWITCH_CONFIG in harness.brokers["example"].retained
    assert "display-only" not in "".join(logs)
    harness.brokers["example"].inject(RELAY_CMD, "ON")
    harness.pump()
    assert len(harness.main.calls) == 1


def test_a_label_at_start_up_gives_a_display_only_entity_from_the_beginning() -> None:
    harness = make(registries=label_registries(RELAY, LABEL))
    assert BINARY_CONFIG in harness.brokers["example"].retained
    assert SWITCH_CONFIG not in harness.brokers["example"].retained


def test_a_guard_is_kept_until_restart_when_the_label_disappears() -> None:
    harness = make()
    harness.main.registries = label_registries(RELAY, LABEL)
    harness.main.emit_registry_change()
    harness.pump()
    harness.main.registries = Registries()
    harness.main.emit_registry_change()
    harness.pump()
    assert BINARY_CONFIG in harness.brokers["example"].retained
    assert SWITCH_CONFIG not in harness.brokers["example"].retained


def test_a_registry_event_without_a_change_publishes_nothing() -> None:
    harness = make()
    harness.clear_publishes()
    harness.main.emit_registry_change()
    harness.pump()
    assert harness.brokers["example"].publishes == []


def test_a_failing_registry_reload_keeps_the_classification(logs: list[str]) -> None:
    harness = make(registries=label_registries(RELAY, LABEL))
    harness.clear_publishes()
    harness.main.registry_error = MainLinkError("timeout")
    harness.main.emit_registry_change()
    harness.pump()
    assert harness.brokers["example"].publishes == []
    assert any("registries could not be reloaded" in line for line in logs)
    assert BINARY_CONFIG in harness.brokers["example"].retained


def test_a_registry_event_while_disconnected_is_ignored_and_the_reconnect_reads_it() -> None:
    harness = make()
    harness.main.drop()
    harness.pump()
    harness.main.registries = label_registries(RELAY, LABEL)
    harness.main.emit_registry_change()
    harness.pump()
    assert SWITCH_CONFIG in harness.brokers["example"].retained
    harness.main.data = instance_data(state(RELAY, "off"), state(SENSOR, "1"), registries=harness.main.registries)
    assert harness.runner.connect_main()
    harness.pump()
    assert BINARY_CONFIG in harness.brokers["example"].retained
    assert SWITCH_CONFIG not in harness.brokers["example"].retained
