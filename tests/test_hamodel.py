"""Tests of the Home Assistant boundary model: validation at the edge and defensive accessors."""

import pytest
from pydantic import ValidationError

from hasplitbridge.hamodel import EntitySnapshot
from hasplitbridge.hamodel import TemperatureUnit
from tests.mapping_fixtures import RawJson


def make(**attributes: RawJson) -> EntitySnapshot:
    """Build a snapshot of an example light.

    Args:
        **attributes: The attributes.

    Returns:
        The snapshot.
    """
    return EntitySnapshot.model_validate(
        {"entity_id": "light.example_ceiling", "state": "on", "attributes": attributes}
    )


def test_raw_home_assistant_state_object_is_accepted_and_extra_fields_are_ignored() -> None:
    raw = {
        "entity_id": "light.example_ceiling",
        "state": "on",
        "attributes": {"friendly_name": "Ceiling", "brightness": 12},
        "last_changed": "2026-12-09T00:00:00+00:00",
        "context": {"id": "x", "parent_id": None, "user_id": None},
    }
    snapshot = EntitySnapshot.model_validate(raw)
    assert snapshot.friendly_name == "Ceiling" and snapshot.brightness == 12 and snapshot.domain == "light"
    assert not hasattr(snapshot, "last_changed")


@pytest.mark.parametrize(
    "raw",
    [
        {"state": "on"},
        {"entity_id": "Light.Example", "state": "on"},
        {"entity_id": "light.example_ceiling; drop", "state": "on"},
        {"entity_id": "light.example_ceiling", "state": 5},
        {"entity_id": "light.example_ceiling", "state": "on", "attributes": [1]},
        {"entity_id": "light.example_ceiling", "state": "on", "attributes": {"a": object()}},
    ],
)
def test_malformed_state_objects_fail_at_the_boundary(raw: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        EntitySnapshot.model_validate(raw)


def test_snapshot_is_frozen_and_attributes_are_read_only() -> None:
    snapshot = make(supported_color_modes=["rgb"], nested={"a": [1, 2]})
    with pytest.raises(ValidationError):
        snapshot.state = "off"
    with pytest.raises(TypeError):
        snapshot.attributes["x"] = 1  # type: ignore[index]  # the mapping is read-only; the test attempts the write
    assert snapshot.supported_color_modes == {"rgb"}


def test_state_flags() -> None:
    assert EntitySnapshot(entity_id="light.example_a", state="unavailable").is_unavailable
    assert EntitySnapshot(entity_id="light.example_a", state="unknown").is_unknown
    assert not make().is_unavailable and not make().is_unknown


def test_typed_accessors_read_valid_values() -> None:
    snapshot = make(
        friendly_name="Ceiling",
        device_class="temperature",
        unit_of_measurement="°C",
        state_class="measurement",
        suggested_display_precision=1,
        options=["a", "b", "a"],
        supported_features=132,
        brightness=255,
        color_mode="rgb",
        rgb_color=[1, 2, 3],
        color_temp_kelvin=3000,
        min_color_temp_kelvin=2000,
        max_color_temp_kelvin=6500,
        current_position=0,
        current_tilt_position=100,
        current_temperature=20.5,
        temperature=21,
        min_temp=7,
        max_temp=30.0,
        target_temp_step=0.5,
        hvac_action="idle",
        hvac_modes=["heat"],
        fan_modes=["low"],
        fan_mode="low",
        preset_modes=["eco"],
        preset_mode="eco",
        percentage=50,
        direction="forward",
        min=0,
        max=10,
        step=2,
        mode="box",
    )
    assert snapshot.options == ("a", "b")
    assert snapshot.rgb_color == (1, 2, 3)
    assert snapshot.supported_features == 132
    assert (snapshot.current_position, snapshot.current_tilt_position) == (0, 100)
    assert (snapshot.target_temperature, snapshot.min_temp, snapshot.max_temp) == (21.0, 7.0, 30.0)
    assert (snapshot.range_min, snapshot.range_max, snapshot.step, snapshot.mode) == (0.0, 10.0, 2.0, "box")


def test_garbage_attributes_are_treated_as_absent() -> None:
    snapshot = make(
        friendly_name=5,
        device_class="Bad Class",
        unit_of_measurement=[],
        options="x",
        supported_features=-3,
        brightness=999,
        rgb_color=[1, 2, 300],
        color_temp_kelvin=0,
        current_position=101,
        current_temperature=float("nan"),
        temperature=float("inf"),
        percentage=True,
        suggested_display_precision=99,
        step=0,
        target_temp_step=-1,
        hvac_modes=[1, "", None],
        supported_color_modes=[1, "rgb", None],
        min=10**400,
    )
    assert snapshot.friendly_name is None and snapshot.device_class is None and snapshot.unit_of_measurement is None
    assert snapshot.options == () and snapshot.supported_features == 0 and snapshot.brightness is None
    assert snapshot.rgb_color is None and snapshot.color_temp_kelvin is None and snapshot.current_position is None
    assert snapshot.current_temperature is None and snapshot.target_temperature is None
    assert snapshot.percentage is None and snapshot.suggested_display_precision is None
    assert snapshot.step is None and snapshot.target_temp_step is None and snapshot.hvac_modes == ()
    assert snapshot.supported_color_modes == {"rgb"}
    assert snapshot.range_min is None


def test_temperature_unit_values() -> None:
    assert TemperatureUnit("°C").mqtt_value == "C"
    assert TemperatureUnit("°F").mqtt_value == "F"
    with pytest.raises(ValueError, match="K"):
        TemperatureUnit("K")
