"""A granted ``person`` or ``device_tracker`` becomes a display-only MQTT device tracker in the satellite."""

import json

import pytest
from pydantic import ValidationError

from hasplitbridge.grants import Mode
from tests.mapping_fixtures import grant
from tests.runner_fakes import bridge_config
from tests.runner_fakes import instance_data
from tests.runner_fakes import make_harness
from tests.runner_fakes import satellite_config
from tests.runner_fakes import state

PERSON = "person.example_person"
TRACKER = "device_tracker.example_phone"
LOCATION = "sat/example/state/person_example_person/location"
AVAILABILITY = "sat/example/state/person_example_person/availability"
CONFIG = "sat/example/discovery/device_tracker/hasplitbridge_example_person_example_person/config"


def published(entity: str, value: str, **attributes: object) -> dict[str, str]:
    """Boot a satellite that is granted one entity and collect what the bridge retains on its broker.

    Args:
        entity: The granted entity id.
        value: Its state.
        **attributes: Its attributes.

    Returns:
        Payload by topic.
    """
    harness = make_harness(
        bridge_config(satellite_config("example", grant(entity, Mode.read))),
        instance_data(state(entity, value, **attributes)),
    )
    harness.boot()
    return dict(harness.brokers["example"].retained)


def location(value: str, **attributes: object) -> dict[str, object]:
    """Publish a person and parse its location payload.

    Args:
        value: The state of the person.
        **attributes: Its attributes.

    Returns:
        The parsed payload.
    """
    parsed: dict[str, object] = json.loads(published(PERSON, value, **attributes)[LOCATION])
    return parsed


def test_a_person_is_discovered_as_a_device_tracker_without_state_or_command_topic() -> None:
    topics = published(PERSON, "home", friendly_name="Example Person", latitude=1.5, longitude=2.5)
    config = json.loads(topics[CONFIG])
    assert config["json_attributes_topic"] == LOCATION
    assert config["source_type"] == "gps"
    assert "state_topic" not in config and "command_topic" not in config
    assert topics[AVAILABILITY] == "online"


def test_a_device_tracker_is_discovered_the_same_way() -> None:
    topics = published(TRACKER, "not_home", latitude=1.5, longitude=2.5)
    assert any("/discovery/device_tracker/" in topic for topic in topics)
    assert json.loads(topics["sat/example/state/device_tracker_example_phone/location"]) == {
        "latitude": 1.5,
        "longitude": 2.5,
    }


def test_coordinates_are_forwarded_as_numbers_only() -> None:
    payload = location(
        "Example Zone",
        latitude=1.5,
        longitude=-2,
        gps_accuracy=12,
        altitude=3.5,
        course=90,
        speed=0,
        vertical_accuracy=4,
        source="device_tracker.example_phone",
        user_id="example-user",
        in_zones=["zone.example"],
        friendly_name="Example Person",
        entity_picture="/api/image/example",
    )
    assert payload == {
        "latitude": 1.5,
        "longitude": -2.0,
        "gps_accuracy": 12.0,
        "altitude": 3.5,
        "course": 90.0,
        "speed": 0.0,
        "vertical_accuracy": 4.0,
    }


@pytest.mark.parametrize(
    ("value", "attributes", "expected"),
    [
        ("home", {}, {"in_zones": ["zone.home"]}),
        ("not_home", {}, {"in_zones": []}),
        ("unknown", {}, {}),
        ("Example Zone", {}, {}),
        ("home", {"latitude": 1.5}, {"in_zones": ["zone.home"]}),
        ("home", {"latitude": 91, "longitude": 0}, {"in_zones": ["zone.home"]}),
        ("not_home", {"latitude": "1.5", "longitude": "2"}, {"in_zones": []}),
        ("not_home", {"latitude": True, "longitude": 2}, {"in_zones": []}),
        ("home", {"latitude": 1, "longitude": 2, "gps_accuracy": -5}, {"latitude": 1.0, "longitude": 2.0}),
        ("home", {"latitude": 1, "longitude": 2, "speed": "fast"}, {"latitude": 1.0, "longitude": 2.0}),
    ],
)
def test_without_valid_coordinates_only_the_home_zone_is_reported(
    value: str, attributes: dict[str, object], expected: dict[str, object]
) -> None:
    assert location(value, **attributes) == expected


def test_an_unavailable_person_is_offline() -> None:
    topics = published(PERSON, "unavailable")
    assert topics[AVAILABILITY] == "offline"


@pytest.mark.parametrize("entity", [PERSON, TRACKER])
def test_a_tracker_can_never_be_controlled(entity: str) -> None:
    with pytest.raises(ValidationError, match="display only"):
        grant(entity, Mode.control)


def test_a_command_to_a_tracker_is_rejected() -> None:
    harness = make_harness(
        bridge_config(satellite_config("example", grant(PERSON, Mode.read))),
        instance_data(state(PERSON, "home", latitude=1.5, longitude=2.5)),
    )
    harness.boot()
    harness.brokers["example"].inject("sat/example/cmd/person_example_person/set", '{"latitude": 0}')
    harness.pump()
    assert harness.main.calls == []
