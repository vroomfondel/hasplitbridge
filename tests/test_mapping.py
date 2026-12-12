"""Tests of the mapping: discovery payloads and state messages for every domain (US-005, US-006, US-009, US-017)."""

import json
from dataclasses import dataclass

import pytest

from hasplitbridge.grants import GlobalConfig
from hasplitbridge.grants import Grant
from hasplitbridge.grants import JsonValue
from hasplitbridge.grants import Mode
from hasplitbridge.hamodel import EntitySnapshot
from hasplitbridge.mapping import SatellitePlan
from hasplitbridge.mapping import entity_discovery
from hasplitbridge.mapping_types import COMMAND_TOPIC_KEYS
from hasplitbridge.mapping_types import FORBIDDEN_DISCOVERY_KEYS
from hasplitbridge.mapping_types import Message
from hasplitbridge.mapping_types import canonical_json
from hasplitbridge.policy import GuardReason
from tests.mapping_fixtures import RawJson
from tests.mapping_fixtures import button
from tests.mapping_fixtures import command_topic
from tests.mapping_fixtures import context
from tests.mapping_fixtures import expected_base
from tests.mapping_fixtures import grant
from tests.mapping_fixtures import plan_of
from tests.mapping_fixtures import snap
from tests.mapping_fixtures import state_topic

type Payload = dict[str, RawJson]

SECRET = "secret_note_value"
"""A value that must never appear in any message."""


@dataclass(frozen=True)
class Case:
    """One domain example.

    Attributes:
        entity: The entity id.
        control: The grant in control mode.
        snapshot: An example state.
        name: The expected entity name.
        control_component: Expected component in control mode.
        control_extra: Expected keys beyond the common ones in control mode.
        control_states: Expected state messages (topic suffix, payload) in control mode, availability last.
        read_component: Expected component in read mode.
        read_extra: Expected keys beyond the common ones in read mode.
        read_states: Expected state messages in read mode.
    """

    entity: str
    control: Grant
    snapshot: EntitySnapshot
    name: str
    control_component: str
    control_extra: Payload
    control_states: tuple[tuple[str, str], ...]
    read_component: str
    read_extra: Payload
    read_states: tuple[tuple[str, str], ...]

    @property
    def grant_id(self) -> str:
        """The grant id of the entity.

        Returns:
            The identifier.
        """
        return self.entity.replace(".", "_")


def _attrs(**extra: RawJson) -> dict[str, RawJson]:
    """Build attributes with a leaking extra attribute.

    Args:
        **extra: The attributes of the example.

    Returns:
        The attributes plus ``secret_note``.
    """
    return {**extra, "secret_note": SECRET}


def _snap(entity: str, state: str, **attributes: RawJson) -> EntitySnapshot:
    """Build a snapshot that carries a secret attribute.

    Args:
        entity: The entity id.
        state: The state.
        **attributes: The attributes.

    Returns:
        The snapshot.
    """
    return snap(entity, state, **_attrs(**attributes))


def _ctrl(entity: str, **fields: RawJson) -> Grant:
    """Build a control grant.

    Args:
        entity: The entity id.
        **fields: Further keys.

    Returns:
        The grant.
    """
    return grant(entity, Mode.control, **fields)


def _gid(entity: str) -> str:
    """Return the grant id of an entity.

    Args:
        entity: The entity id.

    Returns:
        The grant id.
    """
    return entity.replace(".", "_")


ON_OFF_BINARY: Payload = {}
"""Placeholder to keep the table readable; the state topic is added per case."""


def _st(entity: str, channel: str = "state") -> str:
    """Build a state topic of an entity.

    Args:
        entity: The entity id.
        channel: The channel.

    Returns:
        The topic.
    """
    return state_topic(_gid(entity), channel)


def _cmd(entity: str, channel: str = "set") -> str:
    """Build a command topic of an entity.

    Args:
        entity: The entity id.
        channel: The channel.

    Returns:
        The topic.
    """
    return command_topic(_gid(entity), channel)


def _avail(entity: str) -> tuple[str, str]:
    """Build the expected ``online`` message of an entity.

    Args:
        entity: The entity id.

    Returns:
        The topic suffix and payload.
    """
    return ("availability", "online")


def _cases() -> list[Case]:
    """Build the example of every domain.

    Returns:
        One case per domain except ``media_player`` and ``remote``.
    """
    light = "light.example_ceiling"
    switch = "switch.example_plug"
    flag = "input_boolean.example_flag"
    cover = "cover.example_blind"
    climate = "climate.example_room"
    fan = "fan.example_fan"
    lock = "lock.example_door"
    number = "number.example_level"
    inumber = "input_number.example_level"
    select = "select.example_mode"
    iselect = "input_select.example_mode"
    btn = "button.example_press"
    ibtn = "input_button.example_press"
    scene = "scene.example_scene"
    script = "script.example_good_night"
    sensor = "sensor.example_temperature"
    binary = "binary_sensor.example_motion"
    st = _st
    cmd = _cmd
    return [
        Case(
            light,
            _ctrl(
                light,
                actions=["turn_on", "turn_off", "brightness", "color", "color_temp"],
                limits={"brightness": [10, 200], "color_temp_kelvin": [2500, 6000]},
            ),
            _snap(
                light,
                "on",
                friendly_name="Ceiling",
                brightness=100,
                color_mode="color_temp",
                supported_color_modes=["color_temp", "hs"],
                rgb_color=[1, 2, 3],
                color_temp_kelvin=3000,
                min_color_temp_kelvin=2000,
                max_color_temp_kelvin=6500,
            ),
            "Ceiling",
            "light",
            {
                "schema": "json",
                "command_topic": cmd(light),
                "state_topic": st(light),
                "supported_color_modes": ["rgb", "color_temp"],
                "brightness": True,
                "color_temp_kelvin": True,
                "flash": False,
                "transition": False,
                "min_kelvin": 2500,
                "max_kelvin": 6000,
            },
            (("state", '{"brightness":100,"color_mode":"color_temp","color_temp":3000,"state":"ON"}'), _avail(light)),
            "binary_sensor",
            {"state_topic": st(light)},
            (("state", "ON"), _avail(light)),
        ),
        Case(
            switch,
            _ctrl(switch),
            _snap(switch, "off", friendly_name="Plug"),
            "Plug",
            "switch",
            {"command_topic": cmd(switch), "state_topic": st(switch)},
            (("state", "OFF"), _avail(switch)),
            "binary_sensor",
            {"state_topic": st(switch)},
            (("state", "OFF"), _avail(switch)),
        ),
        Case(
            flag,
            _ctrl(flag),
            _snap(flag, "on", friendly_name="Flag"),
            "Flag",
            "switch",
            {"command_topic": cmd(flag), "state_topic": st(flag)},
            (("state", "ON"), _avail(flag)),
            "binary_sensor",
            {"state_topic": st(flag)},
            (("state", "ON"), _avail(flag)),
        ),
        Case(
            cover,
            _ctrl(cover, actions=["open", "close", "set_position"], limits={"position": [10, 90]}),
            _snap(cover, "open", friendly_name="Blind", current_position=40, device_class="blind"),
            "Blind",
            "cover",
            {
                "state_topic": st(cover),
                "device_class": "blind",
                "position_topic": st(cover, "position"),
                "command_topic": cmd(cover),
                "payload_stop": None,
                "set_position_topic": cmd(cover, "set_position"),
            },
            (("state", "open"), ("position", "40"), _avail(cover)),
            "cover",
            {"state_topic": st(cover), "device_class": "blind", "position_topic": st(cover, "position")},
            (("state", "open"), ("position", "40"), _avail(cover)),
        ),
        Case(
            climate,
            _ctrl(
                climate,
                actions=["set_temperature", "set_fan_mode", "set_preset_mode"],
                limits={"temperature": [18, 23]},
                fan_modes=["low", "high"],
                preset_modes=["eco"],
            ),
            _snap(
                climate,
                "heat",
                friendly_name="Room",
                hvac_modes=["heat", "off", "heat_cool"],
                min_temp=7,
                max_temp=30,
                target_temp_step=0.5,
                temperature=21,
                current_temperature=20.5,
                hvac_action="heating",
                fan_modes=["auto", "low", "high"],
                fan_mode="low",
                preset_modes=["eco", "comfort"],
                preset_mode="comfort",
            ),
            "Room",
            "climate",
            {
                "temperature_unit": "C",
                "current_temperature_topic": st(climate, "current_temperature"),
                "action_topic": st(climate, "action"),
                "modes": ["off", "heat"],
                "mode_state_topic": st(climate, "mode"),
                "temperature_command_topic": cmd(climate, "set_temperature"),
                "temperature_state_topic": st(climate, "target_temperature"),
                "min_temp": 18,
                "max_temp": 23,
                "temp_step": 0.5,
                "fan_mode_command_topic": cmd(climate, "set_fan_mode"),
                "fan_mode_state_topic": st(climate, "fan_mode"),
                "fan_modes": ["low", "high"],
                "preset_mode_command_topic": cmd(climate, "set_preset_mode"),
                "preset_mode_state_topic": st(climate, "preset_mode"),
                "preset_modes": ["eco"],
            },
            (
                ("mode", "heat"),
                ("action", "heating"),
                ("current_temperature", "20.5"),
                ("target_temperature", "21"),
                ("fan_mode", "low"),
                ("preset_mode", "None"),
                _avail(climate),
            ),
            "climate",
            {
                "temperature_unit": "C",
                "current_temperature_topic": st(climate, "current_temperature"),
                "action_topic": st(climate, "action"),
                "modes": ["off", "heat"],
                "mode_state_topic": st(climate, "mode"),
            },
            (("mode", "heat"), ("action", "heating"), ("current_temperature", "20.5"), _avail(climate)),
        ),
        Case(
            fan,
            _ctrl(
                fan,
                actions=["turn_on", "turn_off", "set_percentage", "set_direction"],
                limits={"percentage": [20, 80]},
            ),
            _snap(fan, "on", friendly_name="Fan", percentage=50, direction="forward"),
            "Fan",
            "fan",
            {
                "state_topic": st(fan),
                "retain": False,
                "command_topic": cmd(fan),
                "percentage_command_topic": cmd(fan, "set_percentage"),
                "percentage_state_topic": st(fan, "percentage"),
                "direction_command_topic": cmd(fan, "set_direction"),
                "direction_state_topic": st(fan, "direction"),
            },
            (("state", "ON"), ("percentage", "50"), ("direction", "forward"), _avail(fan)),
            "binary_sensor",
            {"state_topic": st(fan)},
            (("state", "ON"), _avail(fan)),
        ),
        Case(
            lock,
            _ctrl(lock, actions=["lock", "unlock"]),
            _snap(lock, "locked", friendly_name="Door"),
            "Door",
            "lock",
            {"state_topic": st(lock), "command_topic": cmd(lock)},
            (("state", "LOCKED"), _avail(lock)),
            "binary_sensor",
            {"state_topic": st(lock), "device_class": "lock"},
            (("state", "OFF"), _avail(lock)),
        ),
        Case(
            number,
            _ctrl(number, limits={"value": [5, 15]}),
            _snap(number, "10", friendly_name="Level", min=0, max=20, step=0.5, unit_of_measurement="%", mode="slider"),
            "Level",
            "number",
            {
                "state_topic": st(number),
                "min": 5,
                "max": 15,
                "step": 0.5,
                "unit_of_measurement": "%",
                "mode": "slider",
                "command_topic": cmd(number),
            },
            (("state", "10"), _avail(number)),
            "sensor",
            {"state_topic": st(number), "unit_of_measurement": "%"},
            (("state", "10"), _avail(number)),
        ),
        Case(
            inumber,
            _ctrl(inumber),
            _snap(inumber, "3", friendly_name="Level", min=0, max=10, step=1, mode="box"),
            "Level",
            "number",
            {"state_topic": st(inumber), "min": 0, "max": 10, "step": 1, "mode": "box", "command_topic": cmd(inumber)},
            (("state", "3"), _avail(inumber)),
            "sensor",
            {"state_topic": st(inumber)},
            (("state", "3"), _avail(inumber)),
        ),
        Case(
            select,
            _ctrl(select, options=["a", "b"]),
            _snap(select, "a", friendly_name="Mode", options=["a", "b", "c"]),
            "Mode",
            "select",
            {"state_topic": st(select), "options": ["a", "b"], "command_topic": cmd(select)},
            (("state", "a"), _avail(select)),
            "sensor",
            {"state_topic": st(select), "device_class": "enum", "options": ["a", "b", "c", "unknown"]},
            (("state", "a"), _avail(select)),
        ),
        Case(
            iselect,
            _ctrl(iselect),
            _snap(iselect, "c", friendly_name="Mode", options=["a", "b", "c"]),
            "Mode",
            "select",
            {"state_topic": st(iselect), "options": ["a", "b", "c"], "command_topic": cmd(iselect)},
            (("state", "c"), _avail(iselect)),
            "sensor",
            {"state_topic": st(iselect), "device_class": "enum", "options": ["a", "b", "c", "unknown"]},
            (("state", "c"), _avail(iselect)),
        ),
        Case(
            btn,
            _ctrl(btn),
            _snap(btn, "2026-01-01T00:00:00+00:00", friendly_name="Press"),
            "Press",
            "button",
            {"command_topic": cmd(btn)},
            (_avail(btn),),
            "sensor",
            {"state_topic": st(btn)},
            (("state", "2026-01-01T00:00:00+00:00"), _avail(btn)),
        ),
        Case(
            ibtn,
            _ctrl(ibtn),
            _snap(ibtn, "unknown", friendly_name="Press"),
            "Press",
            "button",
            {"command_topic": cmd(ibtn)},
            (_avail(ibtn),),
            "sensor",
            {"state_topic": st(ibtn)},
            (("state", "unknown"), _avail(ibtn)),
        ),
        Case(
            scene,
            _ctrl(scene),
            _snap(scene, "unknown", friendly_name="Scene"),
            "Scene",
            "scene",
            {"command_topic": cmd(scene)},
            (_avail(scene),),
            "sensor",
            {"state_topic": st(scene)},
            (("state", "unknown"), _avail(scene)),
        ),
        Case(
            script,
            _ctrl(script, data={"level": 2}),
            _snap(script, "off", friendly_name="Good night"),
            "Good night",
            "button",
            {"command_topic": cmd(script)},
            (_avail(script),),
            "binary_sensor",
            {"state_topic": st(script), "device_class": "running"},
            (("state", "OFF"), _avail(script)),
        ),
        Case(
            sensor,
            grant(sensor, Mode.read),
            _snap(
                sensor,
                "21.5",
                friendly_name="Temperature",
                device_class="temperature",
                unit_of_measurement="°C",
                state_class="measurement",
            ),
            "Temperature",
            "sensor",
            {
                "state_topic": st(sensor),
                "device_class": "temperature",
                "unit_of_measurement": "°C",
                "state_class": "measurement",
            },
            (("state", "21.5"), _avail(sensor)),
            "sensor",
            {
                "state_topic": st(sensor),
                "device_class": "temperature",
                "unit_of_measurement": "°C",
                "state_class": "measurement",
            },
            (("state", "21.5"), _avail(sensor)),
        ),
        Case(
            binary,
            grant(binary, Mode.read),
            _snap(binary, "on", friendly_name="Motion", device_class="motion"),
            "Motion",
            "binary_sensor",
            {"state_topic": st(binary), "device_class": "motion"},
            (("state", "ON"), _avail(binary)),
            "binary_sensor",
            {"state_topic": st(binary), "device_class": "motion"},
            (("state", "ON"), _avail(binary)),
        ),
    ]


CASES = _cases()
"""Every domain of the table with an example."""


def _discovery(plan: SatellitePlan, snapshot: EntitySnapshot | None) -> tuple[str, Payload]:
    """Build the one discovery message of a single-entity plan.

    Args:
        plan: The plan.
        snapshot: The state of its entity.

    Returns:
        The topic and the parsed payload.
    """
    snapshots = {} if snapshot is None else {snapshot.entity_id: snapshot}
    (message,) = plan.discovery_messages(snapshots)
    parsed: Payload = json.loads(message.payload)
    return message.topic, parsed


def _states(plan: SatellitePlan, snapshot: EntitySnapshot | None) -> list[Message]:
    """Build the state messages of a plan.

    Args:
        plan: The plan.
        snapshot: The state of its entity.

    Returns:
        The messages.
    """
    snapshots = {} if snapshot is None else {snapshot.entity_id: snapshot}
    return list(plan.state_messages(snapshots))


def _read(case: Case) -> Grant:
    """Build the read-mode grant of a case.

    Args:
        case: The case.

    Returns:
        A grant without mode ``control``.
    """
    return grant(case.entity, Mode.read)


def test_cases_cover_every_domain_but_the_decomposed_ones() -> None:
    from hasplitbridge.grants import Domain

    covered = {case.entity.partition(".")[0] for case in CASES}
    # Covered by tests/test_mapping_tracker.py and tests/test_mapping_alarm.py.
    assert covered == {domain.value for domain in Domain} - {
        "media_player",
        "remote",
        "person",
        "device_tracker",
        "alarm_control_panel",
    }
    assert len(covered) == 17


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.entity)
def test_control_mode_discovery_and_state(case: Case) -> None:
    plan = plan_of(case.control)
    topic, payload = _discovery(plan, case.snapshot)
    expected: Payload = {
        **expected_base(case.grant_id, case.name, f"{case.control_component}.{case.entity.partition('.')[2]}")
    }
    expected.update(case.control_extra)
    assert payload == expected
    assert topic == f"sat/example/discovery/{case.control_component}/hasplitbridge_example_{case.grant_id}/config"
    states = _states(plan, case.snapshot)
    assert [(m.topic, m.payload) for m in states] == [
        (state_topic(case.grant_id, channel), value) for channel, value in case.control_states
    ]


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.entity)
def test_read_mode_discovery_and_state(case: Case) -> None:
    plan = plan_of(_read(case))
    topic, payload = _discovery(plan, case.snapshot)
    expected: Payload = {
        **expected_base(case.grant_id, case.name, f"{case.read_component}.{case.entity.partition('.')[2]}")
    }
    expected.update(case.read_extra)
    assert payload == expected
    assert topic == f"sat/example/discovery/{case.read_component}/hasplitbridge_example_{case.grant_id}/config"
    states = _states(plan, case.snapshot)
    assert [(m.topic, m.payload) for m in states] == [
        (state_topic(case.grant_id, channel), value) for channel, value in case.read_states
    ]


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.entity)
def test_read_mode_has_no_command_topic_and_no_command_route(case: Case) -> None:
    plan = plan_of(_read(case))
    _, payload = _discovery(plan, case.snapshot)
    assert not (set(payload) & COMMAND_TOPIC_KEYS)
    assert not (set(payload) & FORBIDDEN_DISCOVERY_KEYS)
    assert all(not key.endswith("command_topic") and not key.endswith("_topic_set") for key in payload)
    assert all(not entity.routes for grant_plan in plan.grants for entity in grant_plan.entities)


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.entity)
@pytest.mark.parametrize("mode", [Mode.read, Mode.control])
def test_no_attribute_leaks_into_any_message(case: Case, mode: Mode) -> None:
    candidate = case.control if mode is Mode.control else _read(case)
    plan = plan_of(candidate)
    snapshots = {case.entity: case.snapshot}
    for message in (*plan.discovery_messages(snapshots), *plan.state_messages(snapshots)):
        assert "secret_note" not in message.payload
        assert SECRET not in message.payload
        assert "secret_note" not in message.topic
    assert "json_attributes_topic" not in json.dumps(_discovery(plan, case.snapshot)[1])


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.entity)
def test_control_discovery_never_has_forbidden_keys(case: Case) -> None:
    _, payload = _discovery(plan_of(case.control), case.snapshot)
    assert not (set(payload) & FORBIDDEN_DISCOVERY_KEYS)
    assert "mode_command_topic" not in payload


def test_free_button_discovery_and_no_state() -> None:
    plan = plan_of(button())
    topic, payload = _discovery(plan, None)
    expected: Payload = {
        **expected_base(
            "button_example_rest_action", "Example", "button.example_rest_action", entity_availability=False
        ),
        "command_topic": command_topic("button_example_rest_action", "set"),
    }
    assert payload == expected
    assert topic == "sat/example/discovery/button/hasplitbridge_example_button_example_rest_action/config"
    assert plan.state_messages({}) == ()
    assert plan.main_entity_ids == frozenset()


def test_free_button_with_blocked_service_has_no_entity() -> None:
    plan = plan_of(button(), global_config=GlobalConfig(blocked_services=frozenset({"rest_command.example"})))
    assert plan.discovery_messages({}) == ()
    assert plan.expected_discovery_topics == frozenset()
    assert plan.resolve_command(command_topic("button_example_rest_action", "set")) is None


# ---- naming, device, identifiers ------------------------------------------------------------------------------------


def test_name_precedence_grant_then_friendly_name_then_entity_id() -> None:
    entity = "switch.example_plug"
    named = plan_of(grant(entity, name="Wall plug"))
    assert _discovery(named, snap(entity, "on", friendly_name="Plug"))[1]["name"] == "Wall plug"
    plain = plan_of(grant(entity))
    assert _discovery(plain, snap(entity, "on", friendly_name="Plug"))[1]["name"] == "Plug"
    assert _discovery(plain, snap(entity, "on"))[1]["name"] == entity
    assert _discovery(plain, None)[1]["name"] == entity


def test_name_is_cleaned_of_control_characters() -> None:
    entity = "switch.example_plug"
    payload = _discovery(plan_of(grant(entity)), snap(entity, "on", friendly_name="Plug\n\x00evil"))[1]
    assert payload["name"] == "Plugevil"


def test_html_escaped_friendly_name_is_decoded_once() -> None:
    entity = "switch.example_plug"
    payload = _discovery(plan_of(grant(entity)), snap(entity, "on", friendly_name="65&quot; TV &amp;amp; Hi-Fi"))[1]
    assert payload["name"] == '65" TV &amp; Hi-Fi'


def test_device_from_grant_with_slug_and_default_device() -> None:
    entity = "switch.example_plug"
    custom = _discovery(plan_of(grant(entity, device="Living Room!")), None)[1]
    assert custom["device"] == {
        "identifiers": ["hasplitbridge_example_living_room"],
        "manufacturer": "hasplitbridge",
        "name": "Living Room!",
    }
    default = _discovery(plan_of(grant(entity)), None)[1]
    assert default["device"] == {
        "identifiers": ["hasplitbridge_example_bridge_example"],
        "manufacturer": "hasplitbridge",
        "name": "Bridge example",
    }


def test_identifier_scheme_and_default_entity_id_follow_the_component() -> None:
    plan = plan_of(grant("light.example_ceiling", Mode.read), grant("light.example_lamp"))
    controllable, display = plan.grants[1].entities[0], plan.grants[0].entities[0]
    assert controllable.unique_id == controllable.object_id == "hasplitbridge_example_light_example_lamp"
    assert controllable.default_entity_id == "light.example_lamp"
    assert display.default_entity_id == "binary_sensor.example_ceiling"
    assert controllable.suffix is None


# ---- entity absent / unavailable / unknown --------------------------------------------------------------------------


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.entity)
def test_absent_entity_gives_minimal_discovery_and_offline(case: Case) -> None:
    plan = plan_of(case.control)
    _, payload = _discovery(plan, None)
    assert payload["unique_id"] == f"hasplitbridge_example_{case.grant_id}"
    assert payload["name"] == case.entity
    assert payload["availability_mode"] == "all"
    assert "secret_note" not in json.dumps(payload)
    assert _states(plan, None) == [Message(topic=state_topic(case.grant_id, "availability"), payload="offline")]


def test_minimal_light_discovery_is_onoff_only() -> None:
    plan = plan_of(grant("light.example_ceiling", actions=["turn_on", "turn_off", "brightness", "color"]))
    _, payload = _discovery(plan, None)
    assert payload["supported_color_modes"] == ["onoff"]
    assert payload["brightness"] is False
    assert "min_kelvin" not in payload


def test_unavailable_entity_is_offline_without_state_messages() -> None:
    entity = "switch.example_plug"
    plan = plan_of(grant(entity))
    messages = _states(plan, snap(entity, "unavailable"))
    assert messages == [Message(topic=state_topic("switch_example_plug", "availability"), payload="offline")]


def test_unknown_state_is_available_with_reset_payload() -> None:
    entity = "switch.example_plug"
    plan = plan_of(grant(entity))
    messages = _states(plan, snap(entity, "unknown"))
    assert [(m.topic.rsplit("/", 1)[1], m.payload) for m in messages] == [("state", "None"), ("availability", "online")]


def test_unknown_light_state_is_json_null_and_sensor_enum_outside_options_is_reset() -> None:
    entity = "light.example_ceiling"
    messages = _states(plan_of(grant(entity)), snap(entity, "unknown"))
    assert messages[0].payload == '{"state":null}'
    sensor = "sensor.example_mode"
    enum = snap(sensor, "other", device_class="enum", options=["a", "b"])
    assert _states(plan_of(grant(sensor, Mode.read)), enum)[0].payload == "unknown"


def test_state_messages_for_a_snapshot_of_another_entity_raise() -> None:
    plan = plan_of(grant("switch.example_plug"))
    other = snap("switch.example_other", "on")
    with pytest.raises(ValueError, match="another entity"):
        plan.state_messages({"switch.example_plug": other})


# ---- light capabilities ---------------------------------------------------------------------------------------------


LIGHT = "light.example_ceiling"


def _light_modes(actions: list[str], **attributes: RawJson) -> RawJson:
    """Compute the ``supported_color_modes`` of a light grant.

    Args:
        actions: The allowed actions.
        **attributes: The attributes of the main light.

    Returns:
        The value of ``supported_color_modes``.
    """
    plan = plan_of(grant(LIGHT, actions=actions))
    return _discovery(plan, snap(LIGHT, "on", **attributes))[1]["supported_color_modes"]


def test_light_onoff_without_brightness_or_colour_actions() -> None:
    assert _light_modes(["turn_on", "turn_off"], supported_color_modes=["rgb"]) == ["onoff"]


def test_light_brightness_only_needs_main_support() -> None:
    assert _light_modes(["turn_on", "brightness"], supported_color_modes=["brightness"]) == ["brightness"]
    assert _light_modes(["turn_on", "brightness"], supported_color_modes=["onoff"]) == ["onoff"]


def test_light_colour_subset_is_allowed_and_supported() -> None:
    attrs = {"supported_color_modes": ["xy", "color_temp"]}
    kelvin = {"min_color_temp_kelvin": 2000, "max_color_temp_kelvin": 6500}
    assert _light_modes(["turn_on", "color", "color_temp"], **attrs, **kelvin) == ["rgb", "color_temp"]
    assert _light_modes(["turn_on", "color", "color_temp"], **attrs) == ["rgb"]
    assert _light_modes(["turn_on", "color"], **attrs) == ["rgb"]
    assert _light_modes(["turn_on", "color_temp"], supported_color_modes=["rgbww"]) == ["onoff"]
    assert _light_modes(["turn_on", "color", "brightness"], supported_color_modes=["color_temp"]) == ["brightness"]


def test_light_colour_without_brightness_action_sends_brightness_false() -> None:
    plan = plan_of(grant(LIGHT, actions=["turn_on", "color"]))
    payload = _discovery(plan, snap(LIGHT, "on", supported_color_modes=["rgb"]))[1]
    assert payload["supported_color_modes"] == ["rgb"]
    assert payload["brightness"] is False


def test_light_state_hides_what_is_not_offered() -> None:
    plan = plan_of(grant(LIGHT, actions=["turn_on", "turn_off"]))
    full = snap(LIGHT, "on", brightness=10, color_mode="rgb", rgb_color=[1, 2, 3], supported_color_modes=["rgb"])
    assert _states(plan, full)[0].payload == '{"state":"ON"}'
    assert _states(plan, snap(LIGHT, "off", brightness=10))[0].payload == '{"state":"OFF"}'


def test_light_rgb_state_from_hs_main_mode() -> None:
    plan = plan_of(grant(LIGHT, actions=["turn_on", "color", "brightness"]))
    on = snap(LIGHT, "on", brightness=10, color_mode="hs", rgb_color=[1, 2, 3], supported_color_modes=["hs"])
    assert (
        _states(plan, on)[0].payload == '{"brightness":10,"color":{"b":3,"g":2,"r":1},"color_mode":"rgb","state":"ON"}'
    )


# ---- narrowed limits ------------------------------------------------------------------------------------------------


def test_climate_range_is_intersection_of_entity_and_grant() -> None:
    entity = "climate.example_room"
    plan = plan_of(grant(entity, limits={"temperature": [5, 40]}))
    payload = _discovery(plan, snap(entity, "heat", min_temp=7, max_temp=30))[1]
    assert (payload["min_temp"], payload["max_temp"]) == (7, 30)
    plan = plan_of(grant(entity, limits={"temperature": [18, 23]}))
    payload = _discovery(plan, snap(entity, "heat", min_temp=7, max_temp=30))[1]
    assert (payload["min_temp"], payload["max_temp"]) == (18, 23)


def test_climate_fahrenheit_unit_and_unsupported_mode_dropped() -> None:
    from hasplitbridge.hamodel import TemperatureUnit

    entity = "climate.example_room"
    plan = plan_of(grant(entity), unit=TemperatureUnit.fahrenheit)
    payload = _discovery(plan, snap(entity, "heat_cool", hvac_modes=["heat_cool"]))[1]
    assert payload["temperature_unit"] == "F"
    assert payload["modes"] == ["off"]
    assert payload["mode_state_topic"] == state_topic("climate_example_room", "mode")
    first = _states(plan, snap(entity, "heat_cool", hvac_modes=["heat_cool"]))[0]
    assert (first.topic.endswith("/mode"), first.payload) == (True, "None")


def test_climate_without_fan_mode_intersection_has_no_fan_topics() -> None:
    entity = "climate.example_room"
    plan = plan_of(grant(entity, actions=["set_fan_mode"], fan_modes=["turbo"]))
    payload = _discovery(plan, snap(entity, "heat", fan_modes=["auto", "low"]))[1]
    assert "fan_mode_command_topic" not in payload
    assert "fan_modes" not in payload


def test_cover_all_actions_keep_payloads_and_disabled_ones_are_null() -> None:
    entity = "cover.example_blind"
    full = _discovery(plan_of(grant(entity)), None)[1]
    assert {"payload_open", "payload_close", "payload_stop"}.isdisjoint(full)
    only_open = _discovery(plan_of(grant(entity, actions=["open"])), None)[1]
    assert only_open["payload_close"] is None and only_open["payload_stop"] is None
    assert "payload_open" not in only_open
    tilt = _discovery(
        plan_of(grant(entity, actions=["set_tilt_position"])), snap(entity, "open", current_tilt_position=3)
    )[1]
    assert "command_topic" not in tilt
    assert tilt["tilt_command_topic"] == command_topic("cover_example_blind", "set_tilt")
    assert tilt["tilt_status_topic"] == state_topic("cover_example_blind", "tilt")


def test_number_without_a_known_range_gets_a_placeholder_and_is_offline() -> None:
    entity = "number.example_level"
    for plan, snapshot in (
        (plan_of(grant(entity)), None),
        (plan_of(grant(entity)), snap(entity, "1")),
        (plan_of(grant(entity)), snap(entity, "1", min=0)),
        (plan_of(grant(entity, limits={"value": [50, 60]})), snap(entity, "1", min=0, max=10)),
        (plan_of(grant(entity, limits={"value": [5, 5]})), snap(entity, "1", min=0, max=10)),
    ):
        payload = _discovery(plan, snapshot)[1]
        assert (payload["min"], payload["max"]) == (0, 1)
    plan = plan_of(grant(entity))
    assert _states(plan, snap(entity, "1"))[-1].payload == "offline"
    assert _states(plan, snap(entity, "1", min=0, max=10))[-1].payload == "online"


def test_select_options_are_the_intersection_in_entity_order() -> None:
    entity = "select.example_mode"
    plan = plan_of(grant(entity, options=["c", "a", "x"]))
    assert _discovery(plan, snap(entity, "a", options=["a", "b", "c"]))[1]["options"] == ["a", "c"]
    assert _states(plan, snap(entity, "b", options=["a", "b", "c"]))[0].payload == "None"
    assert _discovery(plan, None)[1]["options"] == ["c", "a", "x"]


def test_fan_retain_is_false_and_other_platforms_do_not_set_retain() -> None:
    assert _discovery(plan_of(grant("fan.example_fan")), None)[1]["retain"] is False
    assert "retain" not in _discovery(plan_of(grant("switch.example_plug")), None)[1]


# ---- garbage attributes ---------------------------------------------------------------------------------------------


GARBAGE: dict[str, RawJson] = {
    "friendly_name": 5,
    "device_class": "Bad Class!",
    "unit_of_measurement": ["x"],
    "state_class": {"a": 1},
    "options": "not-a-list",
    "supported_features": "7",
    "brightness": True,
    "color_mode": 3,
    "supported_color_modes": "rgb",
    "rgb_color": [1, 2],
    "color_temp_kelvin": -5,
    "min_color_temp_kelvin": "x",
    "current_position": 500,
    "current_tilt_position": "a",
    "current_temperature": float("nan"),
    "temperature": float("inf"),
    "min_temp": [],
    "max_temp": None,
    "hvac_action": 1,
    "hvac_modes": [1, None, "heat"],
    "fan_modes": {"a": "b"},
    "preset_modes": [[]],
    "percentage": 1e999,
    "direction": 7,
    "min": "a",
    "max": True,
    "step": -1,
    "mode": {},
    "target_temp_step": 0,
}


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.entity)
@pytest.mark.parametrize("mode", [Mode.read, Mode.control])
def test_garbage_attributes_never_crash_the_mapping(case: Case, mode: Mode) -> None:
    candidate = case.control if mode is Mode.control else _read(case)
    garbage = EntitySnapshot.model_validate({"entity_id": case.entity, "state": "on", "attributes": GARBAGE})
    plan = plan_of(candidate)
    messages = (*plan.discovery_messages({case.entity: garbage}), *plan.state_messages({case.entity: garbage}))
    assert messages
    assert all(
        isinstance(json.loads(m.payload) if m.topic.endswith("config") else m.payload, (dict, str)) for m in messages
    )


# ---- plan: topics, filters, clean-up, guard changes -----------------------------------------------------------------


def test_plan_collects_topics_and_entity_ids() -> None:
    plan = plan_of(grant("light.example_ceiling"), grant("sensor.example_temperature", Mode.read), button())
    assert plan.main_entity_ids == {"light.example_ceiling", "sensor.example_temperature"}
    assert plan.expected_discovery_topics == {
        "sat/example/discovery/light/hasplitbridge_example_light_example_ceiling/config",
        "sat/example/discovery/sensor/hasplitbridge_example_sensor_example_temperature/config",
        "sat/example/discovery/button/hasplitbridge_example_button_example_rest_action/config",
    }
    assert state_topic("light_example_ceiling", "availability") in plan.expected_state_topics
    assert state_topic("light_example_ceiling", "state") in plan.expected_state_topics
    assert plan.grants_for_entity("light.example_ceiling")[0].grant_id == "light_example_ceiling"
    assert plan.grants_for_entity("light.example_other") == ()


def test_plan_resolves_only_its_own_command_topics() -> None:
    plan = plan_of(grant("switch.example_plug"))
    resolved = plan.resolve_command(command_topic("switch_example_plug", "set"))
    assert resolved is not None and resolved.grant.grant_id == "switch_example_plug"
    assert plan.resolve_command(command_topic("switch_example_plug", "set_position")) is None
    assert plan.resolve_command(command_topic("switch_example_other", "set")) is None
    assert plan.resolve_command("sat/other/cmd/switch_example_plug/set") is None
    assert plan.resolve_command("sat/example/cmd/switch_example_plug/set/extra") is None
    assert plan.resolve_command("sat/example/cmd/switch_example_plug/#") is None


@pytest.mark.parametrize(
    ("entity", "guard_kwargs", "display_component", "control_component"),
    [
        ("switch.example_gate", {}, "binary_sensor", "switch"),
        ("lock.example_door", {"actions": ["lock"]}, "binary_sensor", "lock"),
        ("cover.example_garage", {"actions": ["open"]}, "cover", "cover"),
    ],
)
def test_guarded_entity_without_action_list_is_display_only(
    entity: str, guard_kwargs: dict[str, RawJson], display_component: str, control_component: str
) -> None:
    guard = GuardReason.label_on_entity
    guarded_no_list = plan_of(grant(entity), guards={entity: guard})
    entity_plan = guarded_no_list.grants[0]
    assert entity_plan.effective == frozenset()
    assert entity_plan.entities[0].component.value == display_component
    assert all(not e.routes for e in entity_plan.entities)
    listed = plan_of(grant(entity, **guard_kwargs), guards={entity: guard}) if guard_kwargs else None
    if listed is not None:
        assert listed.grants[0].entities[0].component.value == control_component
        assert listed.grants[0].entities[0].routes


def test_guard_label_set_later_changes_component_and_expected_topics() -> None:
    entity = "switch.example_gate"
    before = plan_of(grant(entity))
    after = plan_of(grant(entity), guards={entity: GuardReason.label_on_device})
    old_topic = "sat/example/discovery/switch/hasplitbridge_example_switch_example_gate/config"
    new_topic = "sat/example/discovery/binary_sensor/hasplitbridge_example_switch_example_gate/config"
    assert before.expected_discovery_topics == {old_topic}
    assert after.expected_discovery_topics == {new_topic}
    assert before.resolve_command(command_topic("switch_example_gate", "set")) is not None
    assert after.resolve_command(command_topic("switch_example_gate", "set")) is None


def test_guarded_switch_with_list_keeps_only_listed_actions() -> None:
    entity = "switch.example_gate"
    plan = plan_of(grant(entity, actions=["turn_on"]), guards={entity: GuardReason.label_on_entity})
    assert plan.grants[0].effective == {"turn_on"}


def test_global_block_removes_actions_and_makes_display_only() -> None:
    entity = "switch.example_plug"
    plan = plan_of(grant(entity), global_config=GlobalConfig(blocked_services=frozenset({"switch.turn_off"})))
    (route,) = plan.grants[0].entities[0].routes
    assert {a.value for a in route.actions} == {"turn_on"}
    blocked = plan_of(grant(entity), global_config=GlobalConfig(blocked_domains=frozenset({"switch"})))
    assert blocked.grants[0].entities[0].component.value == "binary_sensor"


def test_plan_rejects_a_context_of_another_satellite() -> None:
    from pathlib import Path

    from hasplitbridge.grants import Broker
    from hasplitbridge.grants import SatelliteConfig
    from hasplitbridge.mapping import build_plan

    config = SatelliteConfig(
        path=Path("other.yaml"), satellite="other", broker=Broker(host="broker.example.com", port=1883), grants=()
    )
    with pytest.raises(ValueError, match="does not belong"):
        build_plan(config, context(), {})


# ---- serialisation --------------------------------------------------------------------------------------------------


def test_canonical_json_is_byte_stable_and_sorted() -> None:
    value: JsonValue = {"b": 1, "a": ("x", {"d": None, "c": "ä"})}
    assert canonical_json(value) == '{"a":["x",{"c":"ä","d":null}],"b":1}'
    assert canonical_json({"a": 1, "b": 2}) == canonical_json({"b": 2, "a": 1})


def test_discovery_payload_is_stable_across_builds_and_immutable() -> None:
    entity = "light.example_ceiling"
    first = plan_of(grant(entity)).discovery_messages({})
    second = plan_of(grant(entity)).discovery_messages({})
    assert first == second
    plan = plan_of(grant(entity))
    payload = entity_discovery(plan.grants[0], plan.grants[0].entities[0], None)
    with pytest.raises(TypeError):
        payload["name"] = "x"  # type: ignore[index]  # the mapping is read-only; the test attempts the write
    device = payload["device"]
    assert isinstance(device, type(payload))
    assert json.loads(canonical_json(payload)) == json.loads(first[0].payload)
