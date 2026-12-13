"""Discovery depends only on entity id, attributes and availability, never on the state value.

The runner skips rebuilding discovery when :func:`hasplitbridge.runner.discovery_input` is unchanged; this seeded
fuzz over every domain checks the premise. A new discovery builder that reads the state breaks this test.
"""

import random

from hasplitbridge.grants import Mode
from hasplitbridge.hamodel import EntitySnapshot
from hasplitbridge.mapping import grant_discovery_messages
from hasplitbridge.runner import discovery_input
from tests.mapping_fixtures import RawJson
from tests.mapping_fixtures import button
from tests.mapping_fixtures import grant
from tests.mapping_fixtures import plan_of

PLAN = plan_of(
    grant("light.ex_light", actions=["turn_on", "turn_off", "brightness", "color", "color_temp"]),
    grant("switch.ex_switch"),
    grant("input_boolean.ex_input_boolean"),
    grant("cover.ex_cover", actions=["open", "close", "stop", "set_position", "set_tilt_position"]),
    grant("climate.ex_climate", actions=["set_temperature", "set_fan_mode", "set_preset_mode"]),
    grant("fan.ex_fan", actions=["turn_on", "turn_off", "set_percentage", "set_direction"]),
    grant("lock.ex_lock"),
    grant("number.ex_number"),
    grant("input_number.ex_input_number"),
    grant("select.ex_select", options=["a", "b"]),
    grant("input_select.ex_input_select", options=["a", "b"]),
    grant("button.ex_button"),
    grant("input_button.ex_input_button"),
    grant("scene.ex_scene"),
    grant("script.ex_script"),
    grant("sensor.ex_sensor", Mode.read),
    grant("binary_sensor.ex_binary_sensor", Mode.read),
    grant("person.ex_person", Mode.read),
    grant("device_tracker.ex_device_tracker", Mode.read),
    grant("alarm_control_panel.ex_alarm_control_panel", Mode.read),
    grant("switch.ex_switch_read", Mode.read),
    grant("media_player.ex_media_player", parts=["power", "volume", "source", "title", "state"], sources=["A", "B"]),
    grant("remote.ex_remote", activities=["Watch"], buttons={"mute": {"command": "MUTE"}}),
    button(),
)
ATTRIBUTES: dict[str, list[RawJson]] = {
    "friendly_name": ["Example", ""],
    "device_class": ["temperature", "enum", "gate", "door", "outlet", None],
    "unit_of_measurement": ["°C", "%", None],
    "state_class": ["measurement", None],
    "options": [["a", "b"], []],
    "min": [0, 5],
    "max": [10, 100],
    "step": [1, 0.5],
    "min_temp": [7, 10],
    "max_temp": [30, 25],
    "target_temp_step": [0.5],
    "hvac_modes": [["heat", "off"], ["auto"]],
    "fan_modes": [["auto", "low"]],
    "preset_modes": [["eco", "comfort"]],
    "supported_color_modes": [["brightness"], ["color_temp", "hs"], ["onoff"]],
    "min_color_temp_kelvin": [2000],
    "max_color_temp_kelvin": [6500],
    "supported_features": [0, 15, 255],
    "percentage_step": [1, 25],
    "source_list": [["A", "B"], ["A"]],
    "activity_list": [["Watch"]],
    "code_format": ["number", None],
    "current_position": [0, 50],
}
STATES = [
    "unknown",
    "on",
    "off",
    "open",
    "closed",
    "heat",
    "auto",
    "a",
    "b",
    "12.5",
    "home",
    "not_home",
    "armed_away",
    "disarmed",
    "playing",
    "standby",
    "locked",
    "",
]


def snapshot(entity_id: str, state: str, attributes: dict[str, RawJson]) -> EntitySnapshot:
    """Build a snapshot.

    Args:
        entity_id: The entity id.
        state: The state.
        attributes: The attributes.

    Returns:
        The snapshot.
    """
    return EntitySnapshot.model_validate({"entity_id": entity_id, "state": state, "attributes": attributes})


def test_discovery_is_the_same_for_every_available_state_with_the_same_attributes() -> None:
    rng = random.Random(20261213)
    checked = 0
    for _ in range(400):
        for grant_plan in PLAN.grants:
            entity_id = grant_plan.main_entity_id
            if entity_id is None:
                continue
            keys = rng.sample(sorted(ATTRIBUTES), rng.randint(0, len(ATTRIBUTES)))
            attributes = {key: rng.choice(ATTRIBUTES[key]) for key in keys}
            first = snapshot(entity_id, rng.choice(STATES), attributes)
            second = snapshot(entity_id, rng.choice(STATES), attributes)
            assert discovery_input(first) == discovery_input(second)
            assert grant_discovery_messages(grant_plan, first) == grant_discovery_messages(grant_plan, second), (
                entity_id,
                first.state,
                second.state,
                attributes,
            )
            checked += 1
    assert checked > 5000


def test_the_discovery_input_separates_availability_and_attributes() -> None:
    available = snapshot("sensor.example", "1", {"unit_of_measurement": "°C"})
    assert discovery_input(available) != discovery_input(snapshot("sensor.example", "unavailable", {}))
    assert discovery_input(available) != discovery_input(snapshot("sensor.example", "1", {"unit_of_measurement": "%"}))
    assert discovery_input(available) != discovery_input(snapshot("sensor.example_other", "1", {}))
    assert discovery_input(None) is None
