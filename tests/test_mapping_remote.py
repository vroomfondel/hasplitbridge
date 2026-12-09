"""Tests of the decomposed ``remote`` mapping: discovery, states, identifiers, devices, blocks (US-008, FR-1)."""

import json
from collections.abc import Mapping

import pytest
from pydantic import ValidationError

from hasplitbridge.grants import EntityGrant
from hasplitbridge.grants import GlobalConfig
from hasplitbridge.grants import Mode
from hasplitbridge.hamodel import EntitySnapshot
from hasplitbridge.mapping import SatellitePlan
from hasplitbridge.mapping_remote import button_label
from hasplitbridge.mapping_remote import offered_activities
from hasplitbridge.mapping_types import BUTTON_CHANNEL_PREFIX
from hasplitbridge.mapping_types import COMMAND_TOPIC_KEYS
from hasplitbridge.mapping_types import FORBIDDEN_DISCOVERY_KEYS
from hasplitbridge.mapping_types import ButtonChannel
from hasplitbridge.mapping_types import CommandChannel
from hasplitbridge.mapping_types import Message
from tests.mapping_fixtures import RawJson
from tests.mapping_fixtures import button
from tests.mapping_fixtures import command_topic
from tests.mapping_fixtures import grant
from tests.mapping_fixtures import plan_of
from tests.mapping_fixtures import snap
from tests.mapping_fixtures import state_topic

HUB = "remote.example_hub"
GID = "remote_example_hub"
SECRET = "secret_note_value"
ACTIVITIES: list[RawJson] = ["Watch TV", "Music"]
BUTTONS: dict[str, RawJson] = {
    "volume_up": {"command": "VOLUME_UP"},
    "mute": {"command": "MUTE", "device": "Example TV"},
}
type Payload = dict[str, RawJson]


def hub(mode: Mode = Mode.control, /, **fields: RawJson) -> EntityGrant:
    """Build the example remote grant.

    Args:
        mode: The mode.
        **fields: Grant keys.

    Returns:
        The grant.
    """
    return grant(HUB, mode, **fields)


def full_hub(**fields: RawJson) -> EntityGrant:
    """Build the example remote with two activities and two buttons.

    Args:
        **fields: Further grant keys.

    Returns:
        The grant.
    """
    return hub(activities=ACTIVITIES, buttons=BUTTONS, **fields)


def hub_snap(state: str = "on", **attributes: RawJson) -> EntitySnapshot:
    """Build a state of the example remote that carries a secret attribute.

    Args:
        state: The state.
        **attributes: The attributes.

    Returns:
        The snapshot.
    """
    return snap(HUB, state, **{"secret_note": SECRET, **attributes})


def discovery(plan: SatellitePlan, snapshot: EntitySnapshot | None) -> dict[str, Payload]:
    """Render all discovery messages of a plan as ``{topic tail: payload}``.

    Args:
        plan: The plan.
        snapshot: The state of the remote, None if absent.

    Returns:
        The payloads keyed by ``<component>/<object_id>``.
    """
    snapshots: Mapping[str, EntitySnapshot] = {} if snapshot is None else {HUB: snapshot}
    result: dict[str, Payload] = {}
    for message in plan.discovery_messages(snapshots):
        tail = message.topic.removeprefix("sat/example/discovery/").removesuffix("/config")
        result[tail] = json.loads(message.payload)
    return result


def common(suffix: str, name: str, default_entity_id: str, device: str = "Example Hub") -> Payload:
    """Build the keys every payload of the example remote has.

    Args:
        suffix: The suffix of the entity.
        name: The expected entity name.
        default_entity_id: The expected ``default_entity_id``.
        device: The expected device name.

    Returns:
        The expected common part.
    """
    return {
        "name": name,
        "unique_id": f"hasplitbridge_example_{GID}_{suffix}",
        "default_entity_id": default_entity_id,
        "device": {"identifiers": [f"hasplitbridge_example_{GID}"], "manufacturer": "hasplitbridge", "name": device},
        "origin": {"name": "hasplitbridge", "sw_version": "0.0.1"},
        "availability": [{"topic": "sat/example/bridge/status"}, {"topic": state_topic(GID, "availability")}],
        "availability_mode": "all",
    }


def select_payload() -> Payload:
    """Build the expected payload of the activity select of the full example.

    Returns:
        The payload.
    """
    return {
        **common("activity", "Activity", "select.example_hub_activity"),
        "state_topic": state_topic(GID, "remote_activity"),
        "command_topic": command_topic(GID, "set_activity"),
        "options": ["Watch TV", "Music"],
    }


def power_payload() -> Payload:
    """Build the expected payload of the power binary sensor.

    Returns:
        The payload.
    """
    return {
        **common("power", "Power", "binary_sensor.example_hub_power"),
        "state_topic": state_topic(GID, "remote_power"),
        "device_class": "power",
    }


def sensor_payload() -> Payload:
    """Build the expected payload of the current-activity sensor.

    Returns:
        The payload.
    """
    return {
        **common("current_activity", "Current activity", "sensor.example_hub_current_activity"),
        "state_topic": state_topic(GID, "remote_activity"),
    }


def button_payload(key: str, name: str) -> Payload:
    """Build the expected payload of a button.

    Args:
        key: The button key.
        name: The expected name.

    Returns:
        The payload.
    """
    return {
        **common(f"button_{key}", name, f"button.example_hub_button_{key}"),
        "command_topic": command_topic(GID, f"button_{key}"),
    }


P = "sat/example/discovery/"
STATE_CHANNELS = ("remote_activity", "remote_power")


def test_control_grant_with_activities_and_buttons_yields_the_exact_payloads() -> None:
    plan = plan_of(full_hub())
    assert discovery(plan, hub_snap(current_activity="Music", friendly_name="Example Hub")) == {
        f"select/hasplitbridge_example_{GID}_activity": select_payload(),
        f"button/hasplitbridge_example_{GID}_button_volume_up": button_payload("volume_up", "Volume up"),
        f"button/hasplitbridge_example_{GID}_button_mute": button_payload("mute", "Mute"),
        f"binary_sensor/hasplitbridge_example_{GID}_power": power_payload(),
    }


def test_the_payloads_contain_no_attribute_no_command_value_and_no_forbidden_key() -> None:
    plan = plan_of(full_hub())
    messages = plan.discovery_messages({HUB: hub_snap(current_activity="Music", activity_list=["Hidden"])})
    for message in messages:
        assert SECRET not in message.payload
        assert "Hidden" not in message.payload
        assert "VOLUME_UP" not in message.payload and "Example TV" not in message.payload
        assert not set(json.loads(message.payload)) & FORBIDDEN_DISCOVERY_KEYS
    for message in plan.state_messages({HUB: hub_snap(current_activity="Music", activity_list=["Hidden"])}):
        assert SECRET not in message.payload and "Hidden" not in message.payload


def test_options_follow_the_grant_order_and_not_the_entity() -> None:
    plan = plan_of(hub(activities=["Music", "Watch TV"]))
    payload = discovery(plan, hub_snap(activity_list=["Watch TV", "Other"]))
    assert payload[f"select/hasplitbridge_example_{GID}_activity"]["options"] == ["Music", "Watch TV"]


def test_read_mode_has_power_and_current_activity_and_no_command_topic() -> None:
    plan = plan_of(hub(Mode.read))
    payloads = discovery(plan, hub_snap(friendly_name="Example Hub"))
    assert payloads == {
        f"sensor/hasplitbridge_example_{GID}_current_activity": sensor_payload(),
        f"binary_sensor/hasplitbridge_example_{GID}_power": power_payload(),
    }
    assert not any(set(payload) & COMMAND_TOPIC_KEYS for payload in payloads.values())
    assert all(not entity.routes for entity in plan.grants[0].entities)


def test_control_with_only_activities_has_select_and_power() -> None:
    plan = plan_of(hub(activities=ACTIVITIES))
    assert discovery(plan, hub_snap(friendly_name="Example Hub")) == {
        f"select/hasplitbridge_example_{GID}_activity": select_payload(),
        f"binary_sensor/hasplitbridge_example_{GID}_power": power_payload(),
    }


def test_control_with_only_buttons_has_sensor_buttons_and_power() -> None:
    plan = plan_of(hub(buttons=BUTTONS))
    assert discovery(plan, hub_snap(friendly_name="Example Hub")) == {
        f"sensor/hasplitbridge_example_{GID}_current_activity": sensor_payload(),
        f"button/hasplitbridge_example_{GID}_button_volume_up": button_payload("volume_up", "Volume up"),
        f"button/hasplitbridge_example_{GID}_button_mute": button_payload("mute", "Mute"),
        f"binary_sensor/hasplitbridge_example_{GID}_power": power_payload(),
    }


@pytest.mark.parametrize("fields", [{}, {"activities": [], "buttons": {}}])
def test_control_with_nothing_listed_is_visible_but_has_no_command_topic(fields: dict[str, RawJson]) -> None:
    plan = plan_of(hub(**fields))
    payloads = discovery(plan, hub_snap(friendly_name="Example Hub"))
    assert set(payloads) == {
        f"sensor/hasplitbridge_example_{GID}_current_activity",
        f"binary_sensor/hasplitbridge_example_{GID}_power",
    }
    assert not any(set(payload) & COMMAND_TOPIC_KEYS for payload in payloads.values())
    assert plan.grants[0].entities and all(not entity.routes for entity in plan.grants[0].entities)


def test_absent_entity_gives_minimal_discovery_and_offline() -> None:
    plan = plan_of(full_hub())
    payloads = discovery(plan, None)
    assert len(payloads) == 4
    select = payloads[f"select/hasplitbridge_example_{GID}_activity"]
    assert select["name"] == "Activity" and select["options"] == ["Watch TV", "Music"]
    assert select["device"] == {
        "identifiers": [f"hasplitbridge_example_{GID}"],
        "manufacturer": "hasplitbridge",
        "name": "remote.example_hub",
    }
    assert plan.state_messages({}) == (Message(topic=state_topic(GID, "availability"), payload="offline"),)


def test_unavailable_entity_gives_only_offline() -> None:
    plan = plan_of(full_hub())
    assert plan.state_messages({HUB: hub_snap("unavailable", current_activity="Music")}) == (
        Message(topic=state_topic(GID, "availability"), payload="offline"),
    )


def states(plan: SatellitePlan, snapshot: EntitySnapshot) -> dict[str, str]:
    """Render the state messages of a plan as ``{channel: payload}``.

    Args:
        plan: The plan.
        snapshot: The state of the remote.

    Returns:
        The payloads keyed by the last topic segment.
    """
    return {m.topic.rsplit("/", 1)[1]: m.payload for m in plan.state_messages({HUB: snapshot})}


def test_state_messages_for_a_listed_activity_and_power() -> None:
    plan = plan_of(full_hub())
    assert plan.state_messages({HUB: hub_snap("on", current_activity="Music")}) == (
        Message(topic=state_topic(GID, "remote_activity"), payload="Music"),
        Message(topic=state_topic(GID, "remote_power"), payload="ON"),
        Message(topic=state_topic(GID, "availability"), payload="online"),
    )
    assert states(plan, hub_snap("off", current_activity="Watch TV")) == {
        "remote_activity": "Watch TV",
        "remote_power": "OFF",
        "availability": "online",
    }


@pytest.mark.parametrize(
    "attributes",
    [
        {"current_activity": "Not Listed"},
        {"current_activity": "music"},
        {"current_activity": "Music "},
        {"current_activity": ""},
        {"current_activity": 5},
        {"current_activity": ["Music"]},
        {"current_activity": None},
        {"current_activity": {"a": "Music"}},
        {},
    ],
)
def test_an_activity_that_is_not_offered_resets_the_select(attributes: dict[str, RawJson]) -> None:
    plan = plan_of(full_hub())
    assert states(plan, hub_snap("on", **attributes))["remote_activity"] == "None"


@pytest.mark.parametrize("state", ["unknown", "standby", "ON", ""])
def test_power_resets_for_any_state_but_on_and_off(state: str) -> None:
    plan = plan_of(full_hub())
    assert states(plan, hub_snap(state, current_activity="Music"))["remote_power"] == "None"


def test_unknown_main_state_is_available_with_reset_payloads() -> None:
    plan = plan_of(full_hub())
    assert states(plan, hub_snap("unknown")) == {
        "remote_activity": "None",
        "remote_power": "None",
        "availability": "online",
    }


def test_the_display_sensor_shows_any_activity_cleaned_and_capped() -> None:
    plan = plan_of(hub(Mode.read))
    assert states(plan, hub_snap("on", current_activity="Anything Else"))["remote_activity"] == "Anything Else"
    assert states(plan, hub_snap("on", current_activity="a\nb"))["remote_activity"] == "ab"
    assert states(plan, hub_snap("on", current_activity="x" * 400))["remote_activity"] == "x" * 255
    for attributes in ({}, {"current_activity": ""}, {"current_activity": 5}, {"current_activity": "\n"}):
        assert states(plan, hub_snap("on", **attributes))["remote_activity"] == "unknown"


def test_buttons_have_no_state_topic_and_no_state_channel() -> None:
    plan = plan_of(hub(buttons=BUTTONS))
    topics = plan.expected_state_topics
    assert topics == {
        state_topic(GID, "availability"),
        state_topic(GID, "remote_activity"),
        state_topic(GID, "remote_power"),
    }
    assert not any("button" in topic for topic in topics)


# ---- identifiers, device, names -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("key", "label"),
    [("volume_up", "Volume up"), ("power", "Power"), ("ch_1", "Ch 1"), ("0", "0"), ("a__b", "A b"), ("_", "_")],
)
def test_button_label_is_derived_from_the_key(key: str, label: str) -> None:
    assert button_label(key) == label


def test_identifiers_follow_the_framework_scheme() -> None:
    plan = plan_of(full_hub())
    entities = {entity.suffix: entity for entity in plan.grants[0].entities}
    assert set(entities) == {"activity", "button_volume_up", "button_mute", "power"}
    assert entities["activity"].unique_id == entities["activity"].object_id
    assert entities["activity"].unique_id == "hasplitbridge_example_remote_example_hub_activity"
    assert entities["activity"].default_entity_id == "select.example_hub_activity"
    assert entities["button_volume_up"].default_entity_id == "button.example_hub_button_volume_up"
    assert entities["power"].default_entity_id == "binary_sensor.example_hub_power"
    assert len({entity.unique_id for entity in entities.values()}) == 4


@pytest.mark.parametrize("key", ["set", "state", "availability", "set_activity", "remote_activity", "remote_power"])
def test_a_button_key_that_looks_like_a_standard_channel_cannot_hijack_it(key: str) -> None:
    plan = plan_of(hub(activities=ACTIVITIES, buttons={key: {"command": "X"}}))
    topic = command_topic(GID, f"button_{key}")
    resolved = plan.resolve_command(topic)
    assert resolved is not None and resolved.route.channel == ButtonChannel(key=key)
    # The bare key is no route of the button; where it names a real channel, that channel stays the select.
    bare = plan.resolve_command(command_topic(GID, key))
    assert bare is None or bare.entity.suffix == "activity"
    activity = plan.resolve_command(command_topic(GID, "set_activity"))
    assert activity is not None and activity.entity.suffix == "activity"
    assert plan.expected_state_topics == {state_topic(GID, name) for name in ("availability", *STATE_CHANNELS)}


def test_no_standard_channel_can_collide_with_the_reserved_button_prefix() -> None:
    assert not [channel for channel in CommandChannel if channel.value.startswith(BUTTON_CHANNEL_PREFIX)]
    assert ButtonChannel(key="up").value == "button_up"


@pytest.mark.parametrize("key", ["", "Up", "up down", "up/down", "up+", "ä", "up\n", "#"])
def test_a_button_channel_accepts_only_a_plain_key(key: str) -> None:
    with pytest.raises(ValidationError):
        ButtonChannel(key=key)


def test_default_device_name_follows_device_then_name_then_friendly_name_then_entity_id() -> None:
    friendly = hub_snap(friendly_name="Friendly Hub")

    def device_of(plan: SatellitePlan, snapshot: EntitySnapshot | None) -> RawJson:
        payload = discovery(plan, snapshot)[f"binary_sensor/hasplitbridge_example_{GID}_power"]
        return payload["device"]

    assert device_of(plan_of(hub(device="Living Room", name="Named")), friendly) == {
        "identifiers": ["hasplitbridge_example_living_room"],
        "manufacturer": "hasplitbridge",
        "name": "Living Room",
    }
    for plan, snapshot, name in (
        (plan_of(hub(name="Named")), friendly, "Named"),
        (plan_of(hub()), friendly, "Friendly Hub"),
        (plan_of(hub()), None, "remote.example_hub"),
    ):
        assert device_of(plan, snapshot) == {
            "identifiers": [f"hasplitbridge_example_{GID}"],
            "manufacturer": "hasplitbridge",
            "name": name,
        }


def test_two_hubs_with_the_same_name_never_share_a_device() -> None:
    other = grant("remote.example_other", Mode.control, activities=ACTIVITIES)
    plan = plan_of(hub(activities=ACTIVITIES), other)
    identifiers = {
        json.dumps(json.loads(message.payload)["device"]["identifiers"]) for message in plan.discovery_messages({})
    }
    assert len(identifiers) == 2


def test_all_entities_of_one_grant_share_one_device() -> None:
    plan = plan_of(full_hub())
    devices = {json.dumps(json.loads(m.payload)["device"], sort_keys=True) for m in plan.discovery_messages({})}
    assert len(devices) == 1


def test_unprintable_device_and_name_fall_back_to_the_next_candidate() -> None:
    plan = plan_of(hub(device="\x01", name="\x02"))
    payloads = discovery(plan, hub_snap(friendly_name="Friendly Hub"))
    payload = payloads[f"binary_sensor/hasplitbridge_example_{GID}_power"]
    assert payload["device"] == {
        "identifiers": [f"hasplitbridge_example_{GID}"],
        "manufacturer": "hasplitbridge",
        "name": "Friendly Hub",
    }


# ---- plan-wide facts ------------------------------------------------------------------------------------------------


def test_expected_topics_and_main_entities_cover_all_remote_entities() -> None:
    plan = plan_of(full_hub(), grant("light.example_ceiling", Mode.read))
    expected = {message.topic for message in plan.discovery_messages({})}
    assert plan.expected_discovery_topics == expected
    assert {t for t in expected if f"_{GID}_" in t} == {
        f"{P}select/hasplitbridge_example_{GID}_activity/config",
        f"{P}button/hasplitbridge_example_{GID}_button_volume_up/config",
        f"{P}button/hasplitbridge_example_{GID}_button_mute/config",
        f"{P}binary_sensor/hasplitbridge_example_{GID}_power/config",
    }
    assert plan.main_entity_ids == {HUB, "light.example_ceiling"}
    assert [p.grant_id for p in plan.grants_for_entity(HUB)] == [GID]


def test_look_alike_identifiers_of_two_remotes_stay_distinct_per_component() -> None:
    first = hub(buttons={"x_power": {"command": "X"}})
    second = grant("remote.example_hub_button_x", Mode.control)
    plan = plan_of(first, second)
    topics = [message.topic for message in plan.discovery_messages({})]
    assert len(topics) == len(set(topics)) == 5
    unique = [json.loads(message.payload)["unique_id"] for message in plan.discovery_messages({})]
    assert unique.count("hasplitbridge_example_remote_example_hub_button_x_power") == 2


def test_two_buttons_with_one_key_are_refused() -> None:
    buttons = full_hub().buttons or ()
    twin = full_hub().model_copy(update={"buttons": (*buttons, *buttons)})
    with pytest.raises(ValueError, match="share a key"):
        plan_of(twin)


def test_activities_the_satellite_could_never_send_are_not_offered() -> None:
    plan = plan_of(hub(activities=["Good", "Bad\nName", "x" * 300]))
    payload = discovery(plan, None)[f"select/hasplitbridge_example_{GID}_activity"]
    assert payload["options"] == ["Good"]
    only_bad = plan_of(hub(activities=["Bad\nName"]))
    assert set(discovery(only_bad, None)) == {
        f"sensor/hasplitbridge_example_{GID}_current_activity",
        f"binary_sensor/hasplitbridge_example_{GID}_power",
    }


def test_a_free_button_does_not_collide_with_a_remote_button() -> None:
    plan = plan_of(full_hub(), button("volume_up"))
    assert len(plan.expected_discovery_topics) == 5


# ---- global blocks (FR-12) ------------------------------------------------------------------------------------------


def test_a_blocked_activity_service_removes_the_select_and_keeps_the_buttons() -> None:
    plan = plan_of(full_hub(), global_config=GlobalConfig(blocked_services=frozenset({"remote.turn_on"})))
    suffixes = {entity.suffix for entity in plan.grants[0].entities}
    assert suffixes == {"current_activity", "button_volume_up", "button_mute", "power"}
    assert plan.resolve_command(command_topic(GID, "set_activity")) is None


def test_a_blocked_button_service_removes_the_buttons_and_keeps_the_select() -> None:
    plan = plan_of(full_hub(), global_config=GlobalConfig(blocked_services=frozenset({"remote.send_command"})))
    assert {entity.suffix for entity in plan.grants[0].entities} == {"activity", "power"}
    assert plan.resolve_command(command_topic(GID, "button_mute")) is None


def test_a_blocked_domain_leaves_only_display_entities() -> None:
    plan = plan_of(full_hub(), global_config=GlobalConfig(blocked_domains=frozenset({"remote"})))
    assert {entity.suffix for entity in plan.grants[0].entities} == {"current_activity", "power"}
    assert not any(entity.routes for entity in plan.grants[0].entities)
    assert offered_activities(full_hub(), GlobalConfig(blocked_domains=frozenset({"remote"})), None) == ()


# ---- hamodel accessors ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("Music", "Music"), ("", None), (5, None), (True, None), (["Music"], None), ({"a": 1}, None), (None, None)],
)
def test_current_activity_accessor_never_raises(raw: RawJson, expected: str | None) -> None:
    assert snap(HUB, "on", current_activity=raw).current_activity == expected
    assert snap(HUB, "on").current_activity is None


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (["Watch TV", "Music"], ("Watch TV", "Music")),
        (["a", "a", "b"], ("a", "b")),
        (["a", 5, "", None, ["x"], "b"], ("a", "b")),
        ("Music", ()),
        (5, ()),
        ({"a": "b"}, ()),
        (None, ()),
        ([], ()),
    ],
)
def test_activity_list_accessor_never_raises(raw: RawJson, expected: tuple[str, ...]) -> None:
    assert snap(HUB, "on", activity_list=raw).activity_list == expected
    assert snap(HUB, "on").activity_list == ()
