"""Area devices: entities of an area share one device with ``suggested_area`` (registry, mapping, runner, offline)."""

import json
from collections.abc import Mapping

from hasplitbridge.grants import Mode
from hasplitbridge.mapping import SatellitePlan
from hasplitbridge.mapping_types import canonical_json
from hasplitbridge.registry import AreaRef
from hasplitbridge.registry import AreaRegistryItem
from hasplitbridge.registry import DeviceRegistryItem
from hasplitbridge.registry import EntityRegistryItem
from hasplitbridge.registry import Registries
from tests.mapping_fixtures import RawJson
from tests.mapping_fixtures import grant
from tests.mapping_fixtures import plan_of
from tests.runner_fakes import Harness
from tests.runner_fakes import bridge_config
from tests.runner_fakes import instance_data
from tests.runner_fakes import make_harness
from tests.runner_fakes import satellite_config
from tests.runner_fakes import state

LIGHT = "light.example_ceiling"
SWITCH = "switch.example_relay"
TV = "media_player.example_tv"
HUB = "remote.example_hub"
ROOM = AreaRef(area_id="example_room", name="Example Room")
OTHER = AreaRef(area_id="other_room", name="Other Room")
DEFAULT_DEVICE = {
    "identifiers": ["hasplitbridge_example_bridge_example"],
    "manufacturer": "hasplitbridge",
    "name": "Bridge example",
}
ROOM_DEVICE = {
    "identifiers": ["hasplitbridge_example_area_example_room"],
    "manufacturer": "hasplitbridge",
    "name": "Example Room",
    "suggested_area": "Example Room",
}


def devices(plan: SatellitePlan) -> dict[str, RawJson]:
    """Collect the device block of the first entity of every grant.

    Args:
        plan: The plan.

    Returns:
        Device block by grant id.
    """
    result: dict[str, RawJson] = {}
    for message in plan.discovery_messages({}):
        payload = json.loads(message.payload)
        result.setdefault(payload["unique_id"].removeprefix("hasplitbridge_example_"), payload["device"])
    return result


def test_registry_resolves_entity_area_before_device_area() -> None:
    registries = Registries(
        entities=(
            EntityRegistryItem(entity_id=LIGHT, device_id="dev", area_id="other_room"),
            EntityRegistryItem(entity_id=SWITCH, device_id="dev"),
            EntityRegistryItem(entity_id="sensor.example_none"),
        ),
        devices=(DeviceRegistryItem(id="dev", area_id="example_room"),),
        areas=(
            AreaRegistryItem(area_id="example_room", name="Example Room"),
            AreaRegistryItem(area_id="other_room", name="Other Room"),
        ),
    )
    refs = registries.area_refs([LIGHT, SWITCH, "sensor.example_none", "light.unknown"])
    assert refs == {LIGHT: OTHER, SWITCH: ROOM}


def test_registry_ignores_unknown_and_unusable_area_ids() -> None:
    registries = Registries(
        entities=(
            EntityRegistryItem(entity_id=LIGHT, area_id="gone"),
            EntityRegistryItem(entity_id=SWITCH, area_id="Bad Id"),
            EntityRegistryItem(entity_id="fan.example_fan", area_id="a" * 101),
        ),
        areas=(
            AreaRegistryItem(area_id="Bad Id", name="Bad"),
            AreaRegistryItem(area_id="a" * 101, name="Long"),
        ),
    )
    assert registries.area_refs([LIGHT, SWITCH, "fan.example_fan"]) == {}


def test_entity_with_area_goes_on_the_area_device() -> None:
    plan = plan_of(grant(LIGHT, Mode.control), grant(SWITCH, Mode.control), areas={LIGHT: ROOM, SWITCH: ROOM})
    assert devices(plan) == {"light_example_ceiling": ROOM_DEVICE, "switch_example_relay": ROOM_DEVICE}


def test_entities_in_different_areas_get_different_devices() -> None:
    plan = plan_of(grant(LIGHT, Mode.control), grant(SWITCH, Mode.control), areas={LIGHT: ROOM, SWITCH: OTHER})
    found = devices(plan)
    assert found["switch_example_relay"] == {
        "identifiers": ["hasplitbridge_example_area_other_room"],
        "manufacturer": "hasplitbridge",
        "name": "Other Room",
        "suggested_area": "Other Room",
    }
    assert found["light_example_ceiling"] == ROOM_DEVICE


def test_entity_without_area_keeps_the_bridge_device() -> None:
    plan = plan_of(grant(LIGHT, Mode.control), grant(SWITCH, Mode.control), areas={LIGHT: ROOM})
    assert devices(plan)["switch_example_relay"] == DEFAULT_DEVICE
    assert "suggested_area" not in json.dumps(devices(plan_of(grant(LIGHT, Mode.control))))


def test_explicit_device_wins_and_has_no_suggested_area() -> None:
    plan = plan_of(grant(LIGHT, Mode.control, device="Living Room"), areas={LIGHT: ROOM})
    assert devices(plan) == {
        "light_example_ceiling": {
            "identifiers": ["hasplitbridge_example_living_room"],
            "manufacturer": "hasplitbridge",
            "name": "Living Room",
        }
    }


def test_blank_area_name_falls_back_to_the_bridge_device() -> None:
    plan = plan_of(grant(LIGHT, Mode.control), areas={LIGHT: AreaRef(area_id="example_room", name="\x01 ")})
    assert devices(plan) == {"light_example_ceiling": DEFAULT_DEVICE}


def test_area_name_is_cleaned() -> None:
    area = AreaRef(area_id="example_room", name="Example &amp; Room\x01")
    block = devices(plan_of(grant(LIGHT, Mode.control), areas={LIGHT: area}))["light_example_ceiling"]
    assert isinstance(block, dict) and block["name"] == "Example & Room" and block["suggested_area"] == "Example & Room"
    assert block["identifiers"] == ["hasplitbridge_example_area_example_room"]


def test_identifier_does_not_depend_on_the_area_name() -> None:
    renamed = AreaRef(area_id="example_room", name="Renamed Room")
    before = devices(plan_of(grant(LIGHT, Mode.control), areas={LIGHT: ROOM}))["light_example_ceiling"]
    after = devices(plan_of(grant(LIGHT, Mode.control), areas={LIGHT: renamed}))["light_example_ceiling"]
    assert isinstance(before, dict) and isinstance(after, dict)
    assert before["identifiers"] == after["identifiers"] and before["name"] != after["name"]


def test_media_player_and_remote_devices_get_suggested_area_and_keep_their_identifier() -> None:
    plan = plan_of(grant(TV, Mode.control, parts=["power"]), grant(HUB, Mode.control), areas={TV: ROOM, HUB: OTHER})
    found = devices(plan)
    assert found["media_player_example_tv_power"] == {
        "identifiers": ["hasplitbridge_example_media_player_example_tv"],
        "manufacturer": "hasplitbridge",
        "name": TV,
        "suggested_area": "Example Room",
    }
    remote = found["remote_example_hub_power"]
    assert isinstance(remote, dict) and remote["suggested_area"] == "Other Room"
    assert remote["identifiers"] == ["hasplitbridge_example_remote_example_hub"]


def test_media_player_without_area_has_no_suggested_area() -> None:
    found = devices(plan_of(grant(TV, Mode.control, parts=["power"])))
    assert "suggested_area" not in json.dumps(found)


def test_discovery_payload_stays_canonical_with_area() -> None:
    plan = plan_of(grant(LIGHT, Mode.control), areas={LIGHT: ROOM})
    for message in plan.discovery_messages({}):
        assert canonical_json(json.loads(message.payload)) == message.payload


# ---- runner -------------------------------------------------------------------------------------------------------


def area_registries(area: AreaRef, *, via_device: bool = False) -> Registries:
    """Build registries that put the example light into an area, directly or through its device.

    Args:
        area: The area.
        via_device: Put the area on the device instead of on the entity.

    Returns:
        The registries.
    """
    return Registries(
        entities=(EntityRegistryItem(entity_id=LIGHT, device_id="dev", area_id=None if via_device else area.area_id),),
        devices=(DeviceRegistryItem(id="dev", area_id=area.area_id if via_device else None),),
        areas=(AreaRegistryItem(area_id=area.area_id, name=area.name),),
    )


LIGHT_CONFIG = "sat/example/discovery/light/hasplitbridge_example_light_example_ceiling/config"


def start(registries: Registries | None) -> Harness:
    """Boot a harness with one light grant.

    Args:
        registries: Registries of the main instance at start-up.

    Returns:
        The booted harness.
    """
    config = bridge_config(satellite_config("example", grant(LIGHT, Mode.control)))
    harness = make_harness(config, instance_data(state(LIGHT, "off"), registries=registries))
    harness.boot()
    return harness


def retained(harness: Harness) -> Mapping[str, str]:
    """Return the retained messages of the satellite broker.

    Args:
        harness: The harness.

    Returns:
        Payload by topic.
    """
    return harness.brokers["example"].retained


def test_runner_publishes_the_area_device_at_start_up() -> None:
    harness = start(area_registries(ROOM, via_device=True))
    assert json.loads(retained(harness)[LIGHT_CONFIG])["device"] == ROOM_DEVICE


def test_runner_without_registry_data_uses_the_bridge_device() -> None:
    harness = start(None)
    assert json.loads(retained(harness)[LIGHT_CONFIG])["device"] == DEFAULT_DEVICE


def test_runner_republishes_when_the_area_is_renamed_or_the_entity_moves() -> None:
    harness = start(area_registries(ROOM))
    main = harness.main
    main.registries = area_registries(AreaRef(area_id="example_room", name="Renamed Room"))
    main.emit_registry_change()
    harness.pump()
    device = json.loads(retained(harness)[LIGHT_CONFIG])["device"]
    assert device["name"] == "Renamed Room" and device["suggested_area"] == "Renamed Room"
    main.registries = area_registries(OTHER)
    main.emit_registry_change()
    harness.pump()
    assert json.loads(retained(harness)[LIGHT_CONFIG])["device"]["identifiers"] == [
        "hasplitbridge_example_area_other_room"
    ]
    main.registries = Registries()
    main.emit_registry_change()
    harness.pump()
    assert json.loads(retained(harness)[LIGHT_CONFIG])["device"] == DEFAULT_DEVICE


def test_runner_publishes_nothing_for_an_unrelated_registry_event() -> None:
    harness = start(area_registries(ROOM))
    harness.clear_publishes()
    harness.main.emit_registry_change()
    harness.pump()
    assert harness.brokers["example"].publishes == []
