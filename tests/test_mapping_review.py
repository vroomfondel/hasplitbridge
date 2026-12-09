"""Regression tests of the review findings in the mapping (M1 to M10) and the hostile-string boundary."""

import json
from collections.abc import Mapping

import pytest

from hasplitbridge.grants import EntityGrant
from hasplitbridge.grants import Grant
from hasplitbridge.grants import Mode
from hasplitbridge.hamodel import EntitySnapshot
from hasplitbridge.mapping import SatellitePlan
from hasplitbridge.mapping_types import COMMAND_TOPIC_KEYS
from hasplitbridge.payloads import is_valid_string
from tests.mapping_fixtures import RawJson
from tests.mapping_fixtures import button
from tests.mapping_fixtures import grant
from tests.mapping_fixtures import plan_of
from tests.mapping_fixtures import snap
from tests.mapping_fixtures import state_topic

type Payload = dict[str, RawJson]

NUMBER = "number.example_level"
CLIMATE = "climate.example_room"
LIGHT = "light.example_ceiling"
FAN = "fan.example_fan"
SELECT = "select.example_mode"
SENSOR = "sensor.example_mode"


def discovery(plan: SatellitePlan, *snapshots: EntitySnapshot) -> dict[str, Payload]:
    """Render the discovery payloads of a plan by satellite entity suffix.

    Args:
        plan: The plan.
        *snapshots: The states.

    Returns:
        The parsed payloads by topic.
    """
    messages = plan.discovery_messages({item.entity_id: item for item in snapshots})
    return {message.topic: json.loads(message.payload) for message in messages}


def only(plan: SatellitePlan, *snapshots: EntitySnapshot) -> Payload:
    """Render the one discovery payload of a single-entity plan.

    Args:
        plan: The plan.
        *snapshots: The states.

    Returns:
        The parsed payload.
    """
    (payload,) = discovery(plan, *snapshots).values()
    return payload


def states(plan: SatellitePlan, *snapshots: EntitySnapshot) -> dict[str, str]:
    """Render the state messages of a plan by channel.

    Args:
        plan: The plan.
        *snapshots: The states.

    Returns:
        The payloads by last topic segment.
    """
    messages = plan.state_messages({item.entity_id: item for item in snapshots})
    return {message.topic.rsplit("/", 1)[1]: message.payload for message in messages}


# ---- M1: number step ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("step", "sent"), [(0.0001, False), (0.0009, False), (0.001, True), (0.5, True), (5, True)])
def test_number_step_is_sent_only_from_the_documented_minimum(step: float, sent: bool) -> None:
    payload = only(plan_of(grant(NUMBER)), snap(NUMBER, "1", min=0, max=10, step=step))
    assert ("step" in payload) is sent
    if sent:
        assert payload["step"] == step


# ---- M2: no Home Assistant defaults, no invalid config --------------------------------------------------------------


def test_number_bounds_are_the_effective_range_and_a_point_range_is_not_advertised() -> None:
    payload = only(plan_of(grant(NUMBER, limits={"value": [2, 8]})), snap(NUMBER, "1", min=0, max=10))
    assert (payload["min"], payload["max"]) == (2, 8)
    payload = only(plan_of(grant(NUMBER, limits={"value": [2, 8]})))
    assert (payload["min"], payload["max"]) == (2, 8)
    point = only(plan_of(grant(NUMBER, limits={"value": [4, 4]})))
    assert (point["min"], point["max"]) == (0, 1)


@pytest.mark.parametrize(
    ("limits", "attributes"),
    [
        (None, {}),
        (None, {"min": 0}),
        (None, {"max": 9}),
        ({"value": [0, 10]}, {"min": 20, "max": 30}),
        (None, {"min": 5, "max": 5}),
    ],
)
def test_number_without_a_usable_range_is_offline_with_a_valid_placeholder(
    limits: dict[str, list[int]] | None, attributes: dict[str, RawJson]
) -> None:
    plan = plan_of(grant(NUMBER) if limits is None else grant(NUMBER, limits=limits))
    snapshot = snap(NUMBER, "3", **attributes)
    payload = only(plan, snapshot)
    assert (payload["min"], payload["max"]) == (0, 1)
    assert states(plan, snapshot)["availability"] == "offline"


def test_climate_without_a_usable_range_has_no_target_temperature_topics() -> None:
    plan = plan_of(grant(CLIMATE))
    for snapshot in (
        None,
        snap(CLIMATE, "heat"),
        snap(CLIMATE, "heat", min_temp=7),
        snap(CLIMATE, "heat", min_temp=9, max_temp=9),
    ):
        payload = only(plan, *(() if snapshot is None else (snapshot,)))
        assert not {"temperature_command_topic", "temperature_state_topic", "min_temp", "max_temp"} & payload.keys()
    full = only(plan, snap(CLIMATE, "heat", min_temp=7, max_temp=30, hvac_modes=["heat"]))
    assert (full["min_temp"], full["max_temp"]) == (7, 30)
    assert "temperature_command_topic" in full
    narrowed = only(plan_of(grant(CLIMATE, limits={"temperature": [10, 20]})))
    assert (narrowed["min_temp"], narrowed["max_temp"]) == (10, 20)
    assert "target_temperature" not in states(plan, snap(CLIMATE, "heat", min_temp=7))


def test_light_colour_temperature_needs_a_bounded_kelvin_range() -> None:
    plan = plan_of(grant(LIGHT, actions=["turn_on", "color_temp"]))
    modes = {"supported_color_modes": ["color_temp"]}
    assert only(plan, snap(LIGHT, "on", **modes))["supported_color_modes"] == ["onoff"]
    assert only(plan, snap(LIGHT, "on", min_color_temp_kelvin=2000, **modes))["supported_color_modes"] == ["onoff"]
    full = only(plan, snap(LIGHT, "on", min_color_temp_kelvin=2000, max_color_temp_kelvin=6500, **modes))
    assert full["supported_color_modes"] == ["color_temp"]
    assert (full["min_kelvin"], full["max_kelvin"]) == (2000, 6500)
    limited = plan_of(grant(LIGHT, actions=["turn_on", "color_temp"], limits={"color_temp_kelvin": [2500, 4000]}))
    assert only(limited, snap(LIGHT, "on", **modes))["supported_color_modes"] == ["color_temp"]


# ---- M3: climate modes ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("hvac_modes", [None, [], ["heat_cool"], ["heat_cool", "x"]])
def test_climate_always_sends_modes_and_a_mode_state_topic(hvac_modes: RawJson) -> None:
    plan = plan_of(grant(CLIMATE, Mode.read))
    attributes: dict[str, RawJson] = {} if hvac_modes is None else {"hvac_modes": hvac_modes}
    payload = only(plan, snap(CLIMATE, "heat_cool", **attributes))
    assert payload["modes"] == ["off"]
    assert payload["mode_state_topic"] == state_topic("climate_example_room", "mode")
    assert states(plan, snap(CLIMATE, "heat_cool", **attributes))["mode"] == "None"
    absent = only(plan)
    assert absent["modes"] == ["off"] and "mode_state_topic" in absent
    assert "mode_command_topic" not in payload


# ---- M4 / M5: unknown and empty values ------------------------------------------------------------------------------


def test_plain_text_sensors_publish_the_placeholder_not_none() -> None:
    plain = plan_of(grant(SENSOR, Mode.read))
    assert states(plain, snap(SENSOR, "unknown"))["state"] == "unknown"
    assert states(plain, snap(SENSOR, ""))["state"] == "unknown"
    assert states(plain, snap(SENSOR, "text"))["state"] == "text"
    numeric = snap(SENSOR, "unknown", unit_of_measurement="W")
    assert states(plain, numeric)["state"] == "None"
    assert states(plain, snap(SENSOR, "", unit_of_measurement="W"))["state"] == "None"
    assert states(plain, snap(SENSOR, "unknown", device_class="timestamp"))["state"] == "None"


def test_enum_sensor_advertises_the_placeholder_and_never_publishes_outside_its_options() -> None:
    plan = plan_of(grant(SENSOR, Mode.read))
    enum = {"device_class": "enum", "options": ["a", "b"]}
    assert only(plan, snap(SENSOR, "a", **enum))["options"] == ["a", "b", "unknown"]
    assert only(plan, snap(SENSOR, "a", device_class="enum", options=["a", "unknown"]))["options"] == ["a", "unknown"]
    for state in ("other", "unknown", "", "unavailable-ish"):
        assert states(plan, snap(SENSOR, state, **enum))["state"] == "unknown"
    assert states(plan, snap(SENSOR, "b", **enum))["state"] == "b"


@pytest.mark.parametrize("options", [None, [], [""], ["A\tB"], ["x" * 300]])
def test_enum_sensor_without_a_usable_option_is_not_an_enum(options: RawJson) -> None:
    attributes: dict[str, RawJson] = {"device_class": "enum"}
    if options is not None:
        attributes["options"] = options
    payload = only(plan_of(grant(SENSOR, Mode.read)), snap(SENSOR, "a", **attributes))
    assert "device_class" not in payload and "options" not in payload


def test_select_sensor_without_options_shows_text_or_the_placeholder() -> None:
    plan = plan_of(grant(SELECT, Mode.read))
    assert "options" not in only(plan, snap(SELECT, "a"))
    assert states(plan, snap(SELECT, "a"))["state"] == "a"
    assert states(plan, snap(SELECT, "unknown"))["state"] == "unknown"


@pytest.mark.parametrize("empty", ["", "unknown"])
def test_no_state_payload_is_ever_empty(empty: str) -> None:
    for case in (
        grant(SENSOR, Mode.read),
        grant("binary_sensor.example_door", Mode.read),
        grant("button.example_press", Mode.read),
        grant("scene.example_scene", Mode.read),
        grant(SELECT, Mode.read),
        grant(SELECT),
        grant(NUMBER, Mode.read),
        grant("switch.example_plug"),
        grant("lock.example_door", actions=["lock"]),
        grant("cover.example_blind"),
        grant(CLIMATE),
        grant(FAN),
        grant(LIGHT),
        grant("media_player.example_tv", parts=["power", "volume", "mute", "source", "title", "state"], sources=["A"]),
        grant("remote.example_hub", Mode.read),
        grant("remote.example_hub", activities=["Watch"]),
    ):
        plan = plan_of(case)
        for text in (empty, "x"):
            snapshot = snap(case.entity, text, current_activity="", media_title="", source="", options=[""])
            for message in plan.state_messages({case.entity: snapshot}):
                assert message.payload != "", (case.entity, message.topic)


# ---- M6: expected state topics follow the plan ----------------------------------------------------------------------


def _short(topics: frozenset[str]) -> set[str]:
    """Reduce state topics to their channel names.

    Args:
        topics: Full topics of one grant.

    Returns:
        The last segments.
    """
    return {topic.rsplit("/", 1)[1] for topic in topics}


def test_expected_state_topics_of_a_narrowed_grant_shrink() -> None:
    read = plan_of(grant(CLIMATE, Mode.read)).expected_state_topics
    assert _short(read) == {"availability", "mode", "action", "current_temperature"}
    temperature = plan_of(grant(CLIMATE)).expected_state_topics
    assert _short(temperature) == {"availability", "mode", "action", "current_temperature", "target_temperature"}
    both = plan_of(grant(CLIMATE, actions=["set_temperature", "set_fan_mode", "set_preset_mode"]))
    assert _short(both.expected_state_topics) >= {"fan_mode", "preset_mode"}
    onoff = plan_of(grant(FAN, actions=["turn_on", "turn_off"])).expected_state_topics
    assert _short(onoff) == {"availability", "state"}
    wide = plan_of(grant(FAN, actions=["turn_on", "turn_off", "set_percentage", "set_direction"]))
    assert _short(wide.expected_state_topics) == {"availability", "state", "percentage", "direction"}
    only_direction = plan_of(grant(FAN, actions=["set_direction"])).expected_state_topics
    assert _short(only_direction) == {"availability", "state", "direction"}


def _every_plan() -> list[tuple[str, SatellitePlan]]:
    """Build one single-grant plan for every domain, mode and narrowing that changes the published channels.

    Returns:
        Pairs of a label and the plan.
    """
    hub = "remote.example_hub"
    tv_parts = ["power", "playback", "volume", "mute", "source", "title", "state"]
    grants: list[Grant] = [
        grant(LIGHT, actions=["turn_on", "turn_off", "brightness", "color", "color_temp"]),
        grant(LIGHT, actions=["turn_on", "turn_off"]),
        grant(LIGHT, Mode.read),
        grant("switch.example_plug"),
        grant("input_boolean.example_flag"),
        grant("switch.example_plug", Mode.read),
        grant("cover.example_blind", actions=["open", "close", "stop", "set_position", "set_tilt_position"]),
        grant("cover.example_blind", actions=["open"]),
        grant("cover.example_blind", Mode.read),
        grant(CLIMATE),
        grant(CLIMATE, Mode.read),
        grant(CLIMATE, actions=["set_temperature", "set_fan_mode", "set_preset_mode"]),
        grant(CLIMATE, actions=["set_fan_mode"], fan_modes=["auto"]),
        grant(FAN, actions=["turn_on", "turn_off", "set_percentage", "set_direction"]),
        grant(FAN, actions=["turn_on", "turn_off"]),
        grant(FAN, actions=["set_percentage"]),
        grant(FAN, Mode.read),
        grant("lock.example_door", actions=["lock", "unlock"]),
        grant("lock.example_door", Mode.read),
        grant(NUMBER),
        grant("input_number.example_helper", Mode.read),
        grant(SELECT),
        grant("input_select.example_helper", Mode.read),
        grant("button.example_press"),
        grant("input_button.example_helper", Mode.read),
        grant("scene.example_scene"),
        grant("scene.example_scene", Mode.read),
        grant("script.example_run"),
        grant("script.example_run", Mode.read),
        grant(SENSOR, Mode.read),
        grant("binary_sensor.example_door", Mode.read),
        grant("media_player.example_tv", parts=tv_parts, sources=["HDMI 1"]),
        grant("media_player.example_tv", parts=["power"]),
        grant("media_player.example_tv", Mode.read, parts=["title", "state"]),
        grant(hub, activities=["Watch"], buttons={"mute": {"command": "MUTE"}}),
        grant(hub, Mode.read),
        button(),
    ]
    return [(f"{item.grant_id}/{index}", plan_of(item)) for index, item in enumerate(grants)]


def _rich(entity: str) -> list[EntitySnapshot | None]:
    """Build the family of states a plan is tried with: absent, unavailable, unknown, rich and hostile.

    Args:
        entity: The entity id.

    Returns:
        The states, None for absent.
    """
    rich: dict[str, RawJson] = {
        "friendly_name": "Example",
        "supported_color_modes": ["rgb", "color_temp"],
        "min_color_temp_kelvin": 2000,
        "max_color_temp_kelvin": 6500,
        "brightness": 10,
        "color_mode": "rgb",
        "rgb_color": [1, 2, 3],
        "color_temp_kelvin": 3000,
        "current_position": 40,
        "current_tilt_position": 50,
        "hvac_modes": ["heat", "off"],
        "hvac_action": "heating",
        "current_temperature": 20.5,
        "temperature": 21,
        "min_temp": 7,
        "max_temp": 30,
        "fan_modes": ["auto", "low"],
        "fan_mode": "auto",
        "preset_modes": ["eco"],
        "preset_mode": "eco",
        "percentage": 50,
        "direction": "forward",
        "options": ["a", "b"],
        "min": 0,
        "max": 10,
        "step": 0.5,
        "volume_level": 0.3,
        "is_volume_muted": False,
        "source": "HDMI 1",
        "source_list": ["HDMI 1", "HDMI 2"],
        "media_title": "Show",
        "current_activity": "Watch",
        "unit_of_measurement": "W",
    }
    hostile: dict[str, RawJson] = {key: "\ud800x" for key in rich}
    return [
        None,
        snap(entity, "unavailable"),
        snap(entity, "unknown"),
        snap(entity, "on", **rich),
        snap(entity, "a", **rich),
        snap(entity, "heat", **rich),
        snap(entity, "locked", **rich),
        snap(entity, "", **hostile),
        snap(entity, "\ud800", **hostile),
    ]


@pytest.mark.parametrize(("label", "plan"), _every_plan(), ids=lambda value: value if isinstance(value, str) else "")
def test_published_state_topics_are_expected_and_expected_ones_are_published_for_some_state(
    label: str, plan: SatellitePlan
) -> None:
    del label
    expected = plan.expected_state_topics
    published: set[str] = set()
    entity = plan.grants[0].main_entity_id
    for snapshot in _rich(entity) if entity is not None else [None]:
        snapshots = {} if snapshot is None else {snapshot.entity_id: snapshot}
        topics = {message.topic for message in plan.state_messages(snapshots)}
        assert topics <= expected
        published |= topics
    assert expected <= published, sorted(expected - published)


# ---- M7: collisions -------------------------------------------------------------------------------------------------


def test_default_entity_id_collision_names_both_grants_and_the_id() -> None:
    tv = grant("media_player.example_tv", parts=["power"])
    plug = grant("switch.example_tv_power")
    with pytest.raises(ValueError, match=r"default_entity_id 'switch\.example_tv_power'") as raised:
        plan_of(tv, plug)
    message = str(raised.value)
    assert "media_player.example_tv" in message and "switch.example_tv_power" in message
    assert "grant 'media_player_example_tv'" in message and "grant 'switch_example_tv_power'" in message


def test_remote_discovery_topic_collision_names_both_remotes() -> None:
    first = grant("remote.example_hub", buttons={"button_a": {"command": "A"}})
    second = grant("remote.example_hub_button", buttons={"a": {"command": "B"}})
    with pytest.raises(ValueError, match="discovery topic") as raised:
        plan_of(first, second)
    message = str(raised.value)
    assert "remote.example_hub" in message and "remote.example_hub_button" in message
    assert "hasplitbridge_example_remote_example_hub_button_button_a" in message


def test_two_grants_of_one_entity_are_rejected() -> None:
    with pytest.raises(ValueError, match="light.example_ceiling"):
        plan_of(grant(LIGHT), grant(LIGHT, Mode.read))


def test_unrelated_grants_do_not_collide() -> None:
    plan = plan_of(grant("number.example_level"), grant("input_number.example_level_helper"), button())
    assert len(plan.grants) == 3


# ---- M9: the select display fallback honours the allow-list ---------------------------------------------------------


def test_select_display_sensor_honours_the_grant_option_list() -> None:
    plan = plan_of(grant(SELECT, Mode.read))
    assert only(plan, snap(SELECT, "a", options=["a", "b"]))["options"] == ["a", "b", "unknown"]
    listed = EntityGrant.model_validate({"entity": SELECT, "mode": "control", "options": ["a"]})
    plan = plan_of(listed)
    both = snap(SELECT, "b", options=["a", "b"])
    assert plan.grants[0].entities[0].component.value == "select"
    assert only(plan, both)["options"] == ["a"]
    # nothing allowed: the entity offers none of the listed options, so the control entity has no choices at all
    assert states(plan, snap(SELECT, "b", options=["b"]))["state"] == "None"


def test_select_display_variant_applies_the_allow_list_to_options_and_state() -> None:
    from hasplitbridge.mapping_display import select_sensor_discovery
    from hasplitbridge.mapping_display import select_sensor_states

    plan = plan_of(grant(SELECT, options=["a"], actions=["select_option"])).grants[0]
    entity = plan.entities[0]
    both = snap(SELECT, "b", options=["a", "b"])
    config = select_sensor_discovery(plan, entity, both)
    assert config["options"] == ("a", "unknown")
    assert select_sensor_states(plan, entity, both)[0].payload == "unknown"
    assert select_sensor_states(plan, entity, snap(SELECT, "a", options=["a", "b"]))[0].payload == "a"
    none_allowed = snap(SELECT, "b", options=["b"])
    assert "options" not in select_sensor_discovery(plan, entity, none_allowed)
    assert select_sensor_states(plan, entity, none_allowed)[0].payload == "unknown"


# ---- M10: advertised choices and hostile strings --------------------------------------------------------------------


@pytest.mark.parametrize("text", ["A\tB", "x" * 256, "", "a\nb", "\ud800"])
def test_unsendable_choices_are_not_advertised(text: str) -> None:
    assert not is_valid_string(text)
    options = ["good", text]

    assert only(plan_of(grant(SELECT)), snap(SELECT, "good", options=options))["options"] == ["good"]
    fan = plan_of(grant(CLIMATE, actions=["set_fan_mode", "set_preset_mode"]))
    payload = only(fan, snap(CLIMATE, "heat", fan_modes=options, preset_modes=options))
    assert payload["fan_modes"] == ["good"] and payload["preset_modes"] == ["good"]
    if text not in {"", "\ud800"}:  # a grant file cannot contain these
        media = plan_of(grant("media_player.example_tv", parts=["source"], sources=["good", text]))
        assert only(media)["options"] == ["good"]


def test_the_shared_choice_predicate_is_the_command_parser() -> None:
    assert is_valid_string("x" * 255) and is_valid_string("Wohnzimmer Übersicht") and is_valid_string(" ")
    assert not is_valid_string("x" * 256)


def _all_strings(value: RawJson) -> list[str]:
    """Collect every string of a JSON value.

    Args:
        value: A decoded JSON value.

    Returns:
        The strings.
    """
    if isinstance(value, str):
        return [value]
    if isinstance(value, Mapping):
        return [text for item in value.values() for text in _all_strings(item)]
    if isinstance(value, list):
        return [text for item in value for text in _all_strings(item)]
    return []


@pytest.mark.parametrize(("label", "plan"), _every_plan(), ids=lambda value: value if isinstance(value, str) else "")
def test_every_payload_for_hostile_strings_encodes_as_utf8(label: str, plan: SatellitePlan) -> None:
    del label
    entity = plan.grants[0].main_entity_id
    for snapshot in _rich(entity) if entity is not None else [None]:
        snapshots = {} if snapshot is None else {snapshot.entity_id: snapshot}
        for message in (*plan.discovery_messages(snapshots), *plan.state_messages(snapshots)):
            message.payload.encode("utf-8")
            message.topic.encode("utf-8")
            if message.payload.startswith(("{", "[")):
                assert all(text.encode("utf-8") for text in _all_strings(json.loads(message.payload)))


def test_hostile_attribute_strings_are_dropped_or_replaced_at_the_boundary() -> None:
    hostile = snap(SENSOR, "a\ud800b", unit_of_measurement="\ud800", friendly_name="N\ud800", options=["ok", "\ud800"])
    assert hostile.state == "a�b"
    assert hostile.unit_of_measurement is None and hostile.friendly_name is None and hostile.options == ("ok",)
    assert len(snap(SENSOR, "x" * 400).state) == 255
    assert snap(SENSOR, "1", unit_of_measurement="u" * 300).unit_of_measurement is None


# ---- COMMAND_TOPIC_KEYS ---------------------------------------------------------------------------------------------


def test_command_topic_keys_name_every_documented_command_option() -> None:
    documented = {
        "temperature_high_command_topic",
        "temperature_low_command_topic",
        "swing_mode_command_topic",
        "swing_horizontal_mode_command_topic",
        "target_humidity_command_topic",
        "oscillation_command_topic",
        "preset_mode_command_topic",
        "percentage_command_topic",
        "direction_command_topic",
        "fan_mode_command_topic",
        "temperature_command_topic",
        "set_position_topic",
        "tilt_command_topic",
        "command_topic",
    }
    assert documented <= COMMAND_TOPIC_KEYS


@pytest.mark.parametrize(("label", "plan"), _every_plan(), ids=lambda value: value if isinstance(value, str) else "")
def test_an_entity_without_a_route_has_no_command_option(label: str, plan: SatellitePlan) -> None:
    del label
    entity = plan.grants[0].main_entity_id
    snapshot = None if entity is None else _rich(entity)[3]
    snapshots = {} if snapshot is None else {snapshot.entity_id: snapshot}
    for item in plan.grants[0].entities:
        payload = json.loads(
            next(m.payload for m in plan.discovery_messages(snapshots) if m.topic == item.discovery_topic)
        )
        if not item.routes:
            assert not COMMAND_TOPIC_KEYS & payload.keys()
