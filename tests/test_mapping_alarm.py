"""A granted ``alarm_control_panel`` is shown in the satellite as a display-only enum sensor."""

import json

import pytest
from pydantic import ValidationError

from hasplitbridge.grants import Mode
from hasplitbridge.mapping_display import ALARM_STATES
from tests.mapping_fixtures import grant
from tests.runner_fakes import Harness
from tests.runner_fakes import bridge_config
from tests.runner_fakes import instance_data
from tests.runner_fakes import make_harness
from tests.runner_fakes import satellite_config
from tests.runner_fakes import state

ALARM = "alarm_control_panel.example_alarm"
STATE = "sat/example/state/alarm_control_panel_example_alarm/state"
AVAILABILITY = "sat/example/state/alarm_control_panel_example_alarm/availability"
CONFIG = "sat/example/discovery/sensor/hasplitbridge_example_alarm_control_panel_example_alarm/config"


def boot(value: str, **attributes: object) -> Harness:
    """Boot a satellite that is granted the example alarm panel in read mode.

    Args:
        value: The state of the panel.
        **attributes: Its attributes.

    Returns:
        The booted harness.
    """
    harness = make_harness(
        bridge_config(satellite_config("example", grant(ALARM, Mode.read))),
        instance_data(state(ALARM, value, **attributes)),
    )
    harness.boot()
    return harness


def test_the_panel_is_discovered_as_an_enum_sensor_without_command_topic() -> None:
    retained = boot("disarmed", friendly_name="Example Alarm", code_format="number").brokers["example"].retained
    config = json.loads(retained[CONFIG])
    assert config["unique_id"] == "hasplitbridge_example_alarm_control_panel_example_alarm"
    assert config["device_class"] == "enum"
    assert config["options"] == [*ALARM_STATES, "unknown"]
    assert config["state_topic"] == STATE
    assert "command_topic" not in config and "code_format" not in config
    assert retained[AVAILABILITY] == "online"


@pytest.mark.parametrize("value", ALARM_STATES)
def test_every_alarm_state_is_passed_on_unchanged(value: str) -> None:
    assert boot(value).brokers["example"].retained[STATE] == value


@pytest.mark.parametrize("value", ["unknown", "", "Armed_Home", "example text"])
def test_any_other_state_becomes_the_placeholder(value: str) -> None:
    assert boot(value).brokers["example"].retained[STATE] == "unknown"


def test_an_unavailable_panel_is_offline() -> None:
    assert boot("unavailable").brokers["example"].retained[AVAILABILITY] == "offline"


def test_the_panel_can_never_be_controlled() -> None:
    with pytest.raises(ValidationError, match="display only"):
        grant(ALARM, Mode.control)


@pytest.mark.parametrize("channel", ["set", "state", "arm_away", "disarm"])
def test_no_command_reaches_the_main_instance(channel: str) -> None:
    harness = boot("armed_away")
    harness.brokers["example"].inject(f"sat/example/cmd/alarm_control_panel_example_alarm/{channel}", "DISARM")
    harness.pump()
    assert harness.main.calls == []
