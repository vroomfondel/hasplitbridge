"""Tests of the command decision: every rule is attacked (US-006, US-014, US-016, US-017, FR-1, FR-6, FR-7, FR-8)."""

from collections.abc import Mapping
from datetime import UTC
from datetime import datetime

import pytest

from hasplitbridge.commands import MAX_LOG_VALUE_CHARS
from hasplitbridge.commands import Accepted
from hasplitbridge.commands import CommandDecision
from hasplitbridge.commands import Rejection
from hasplitbridge.commands import RejectionReason
from hasplitbridge.commands import Result
from hasplitbridge.commands import apply_rate_limit
from hasplitbridge.commands import decide
from hasplitbridge.commands import decide_limited
from hasplitbridge.commands import log_record
from hasplitbridge.commands import render_payload
from hasplitbridge.grants import Action
from hasplitbridge.grants import GlobalConfig
from hasplitbridge.grants import JsonValue
from hasplitbridge.grants import Mode
from hasplitbridge.hamodel import EntitySnapshot
from hasplitbridge.mapping import SatellitePlan
from hasplitbridge.payloads import MAX_PAYLOAD_BYTES
from hasplitbridge.policy import GuardReason
from hasplitbridge.ratelimit import CommandRateLimiter
from tests.mapping_fixtures import RawJson
from tests.mapping_fixtures import button
from tests.mapping_fixtures import command_topic
from tests.mapping_fixtures import grant
from tests.mapping_fixtures import plan_of
from tests.mapping_fixtures import snap
from tests.test_mapping import CASES

Reason = RejectionReason
type Snaps = Mapping[str, EntitySnapshot]


def run(
    plan: SatellitePlan, entity: str, channel: str, payload: bytes | str, snaps: Snaps | None = None
) -> CommandDecision:
    """Decide a command for an entity grant.

    Args:
        plan: The plan.
        entity: The entity id (or the grant id of a free button).
        channel: The command channel.
        payload: The payload.
        snaps: The states.

    Returns:
        The decision.
    """
    raw = payload.encode() if isinstance(payload, str) else payload
    return decide(plan, command_topic(entity.replace(".", "_"), channel), raw, snaps or {})


def _plain(value: Mapping[str, JsonValue]) -> dict[str, RawJson]:
    """Convert read-only mappings and tuples into dicts and lists for comparison.

    Args:
        value: A JSON-like mapping.

    Returns:
        The plain equivalent.
    """

    def convert(item: JsonValue) -> RawJson:
        if isinstance(item, Mapping):
            return {key: convert(sub) for key, sub in item.items()}
        if isinstance(item, tuple):
            return [convert(sub) for sub in item]
        return item

    return {key: convert(item) for key, item in value.items()}


def ok(decision: CommandDecision) -> tuple[str, str | None, dict[str, RawJson]]:
    """Assert an accepted decision and flatten its call.

    Args:
        decision: The decision.

    Returns:
        ``domain.service``, the target and the data as a plain dict.
    """
    assert isinstance(decision, Accepted), decision
    call = decision.call
    return f"{call.domain}.{call.service}", call.entity_id, _plain(call.data)


def bad(decision: CommandDecision, reason: RejectionReason) -> Rejection:
    """Assert a rejection with a given reason.

    Args:
        decision: The decision.
        reason: The expected reason.

    Returns:
        The rejection.
    """
    assert isinstance(decision, Rejection), decision
    assert decision.reason is reason, decision
    return decision


# ---- light ----------------------------------------------------------------------------------------------------------

LIGHT = "light.example_ceiling"
LIGHT_ALL = ["turn_on", "turn_off", "brightness", "color", "color_temp"]
LIGHT_SNAP = snap(LIGHT, "on", min_color_temp_kelvin=2700, max_color_temp_kelvin=6000)


def light_plan(actions: list[str] | None = None, **fields: RawJson) -> SatellitePlan:
    """Build a plan with one light grant.

    Args:
        actions: The allowed actions, all by default.
        **fields: Further grant keys.

    Returns:
        The plan.
    """
    return plan_of(grant(LIGHT, actions=LIGHT_ALL if actions is None else actions, **fields))


def light(plan: SatellitePlan, payload: bytes | str) -> CommandDecision:
    """Send a payload to the light's command channel.

    Args:
        plan: The plan.
        payload: The payload.

    Returns:
        The decision.
    """
    return run(plan, LIGHT, "set", payload, {LIGHT: LIGHT_SNAP})


def test_light_on_off() -> None:
    plan = light_plan()
    assert ok(light(plan, '{"state":"ON"}')) == ("light.turn_on", LIGHT, {})
    assert ok(light(plan, '{"state":"OFF"}')) == ("light.turn_off", LIGHT, {})


def test_light_accepted_command_names_all_used_actions_and_value() -> None:
    decision = light(light_plan(), '{"state":"ON","brightness":5,"color_temp":3000}')
    assert isinstance(decision, Accepted)
    assert decision.actions == (Action.turn_on, Action.brightness, Action.color_temp)
    assert decision.value == '{"brightness":5,"color_temp":3000,"state":"ON"}'
    assert decision.satellite == "example" and decision.grant_id == "light_example_ceiling"


def test_light_all_fields_together() -> None:
    payload = '{"state":"ON","brightness":128,"color":{"r":1,"g":2,"b":3},"color_temp":3000}'
    assert ok(light(light_plan(), payload)) == (
        "light.turn_on",
        LIGHT,
        {"brightness": 128, "rgb_color": [1, 2, 3], "color_temp_kelvin": 3000},
    )


def test_light_brightness_limits_are_inclusive_and_never_clamped() -> None:
    plan = light_plan(limits={"brightness": [10, 200]})
    assert ok(light(plan, '{"state":"ON","brightness":10}'))[2] == {"brightness": 10}
    assert ok(light(plan, '{"state":"ON","brightness":200}'))[2] == {"brightness": 200}
    bad(light(plan, '{"state":"ON","brightness":9}'), Reason.value_out_of_range)
    bad(light(plan, '{"state":"ON","brightness":201}'), Reason.value_out_of_range)
    bad(light(plan, '{"state":"ON","brightness":-1}'), Reason.value_out_of_range)
    bad(light(plan, '{"state":"ON","brightness":256}'), Reason.value_out_of_range)


def test_light_kelvin_is_limit_intersected_with_the_entity_range() -> None:
    plan = light_plan(limits={"color_temp_kelvin": [2000, 5000]})
    assert ok(light(plan, '{"state":"ON","color_temp":2700}'))[2] == {"color_temp_kelvin": 2700}
    assert ok(light(plan, '{"state":"ON","color_temp":5000}'))[2] == {"color_temp_kelvin": 5000}
    bad(light(plan, '{"state":"ON","color_temp":2699}'), Reason.value_out_of_range)
    bad(light(plan, '{"state":"ON","color_temp":5001}'), Reason.value_out_of_range)


def test_light_colour_channels_are_checked() -> None:
    plan = light_plan()
    assert ok(light(plan, '{"state":"ON","color":{"r":0,"g":255,"b":0}}'))[2] == {"rgb_color": [0, 255, 0]}
    bad(light(plan, '{"state":"ON","color":{"r":256,"g":0,"b":0}}'), Reason.value_out_of_range)
    bad(light(plan, '{"state":"ON","color":{"r":-1,"g":0,"b":0}}'), Reason.value_out_of_range)


@pytest.mark.parametrize(
    ("actions", "payload", "missing"),
    [
        (["turn_off"], '{"state":"ON"}', "turn_on"),
        (["turn_on"], '{"state":"OFF"}', "turn_off"),
        (["turn_on", "turn_off"], '{"state":"ON","brightness":5}', "brightness"),
        (["turn_on", "brightness"], '{"state":"ON","color":{"r":1,"g":2,"b":3}}', "color"),
        (["turn_on", "brightness"], '{"state":"ON","color_temp":3000}', "color_temp"),
        (["turn_on", "brightness"], '{"state":"ON","brightness":0}', "turn_off"),
    ],
)
def test_light_action_not_allowed_rejects_everything(actions: list[str], payload: str, missing: str) -> None:
    rejection = bad(light(light_plan(actions), payload), Reason.action_not_allowed)
    assert missing in rejection.detail


def test_light_one_bad_field_rejects_the_whole_command() -> None:
    plan = light_plan(limits={"brightness": [10, 200]})
    bad(light(plan, '{"state":"ON","brightness":50,"color_temp":9999}'), Reason.value_out_of_range)
    bad(light(plan, '{"state":"ON","brightness":5,"color":{"r":1,"g":2,"b":3}}'), Reason.value_out_of_range)
    restricted = light_plan(["turn_on", "brightness"])
    bad(light(restricted, '{"state":"ON","brightness":50,"color":{"r":1,"g":2,"b":3}}'), Reason.action_not_allowed)


def test_light_brightness_zero_needs_turn_off_because_it_switches_the_light_off() -> None:
    assert ok(light(light_plan(), '{"state":"ON","brightness":0}'))[2] == {"brightness": 0}
    bad(light(light_plan(["turn_on", "brightness"]), '{"state":"ON","brightness":0}'), Reason.action_not_allowed)


@pytest.mark.parametrize(
    "payload",
    [
        b"",
        b"ON",
        b"[]",
        b"null",
        b'"ON"',
        b"{",
        b"{}",
        b'{"brightness":5}',
        b'{"state":"on"}',
        b'{"state":"ON "}',
        b'{"state":true}',
        b'{"state":{"a":1}}',
        b'{"state":"OFF","brightness":5}',
        b'{"state":"OFF","state":"ON"}',
        b'{"state":"ON","state":"ON"}',
        b'{"state":"ON","brightness":true}',
        b'{"state":"ON","brightness":"50"}',
        b'{"state":"ON","brightness":50.0}',
        b'{"state":"ON","brightness":null}',
        b'{"state":"ON","brightness":[50]}',
        b'{"state":"ON","brightness":NaN}',
        b'{"state":"ON","brightness":Infinity}',
        b'{"state":"ON","brightness":-Infinity}',
        b'{"state":"ON","brightness":1e999}',
        b'{"state":"ON","color_temp":1e999}',
        b'{"state":"ON","color_temp":"3000"}',
        b'{"state":"ON","color_temp":true}',
        b'{"state":"ON","transition":2}',
        b'{"state":"ON","effect":"x"}',
        b'{"state":"ON","flash":"short"}',
        b'{"state":"ON","white":100}',
        b'{"state":"ON","color_mode":"rgb"}',
        b'{"state":"ON","color":{"h":1,"s":2}}',
        b'{"state":"ON","color":{"x":0.1,"y":0.2}}',
        b'{"state":"ON","color":{"r":1,"g":2}}',
        b'{"state":"ON","color":{"r":1,"g":2,"b":3,"w":4}}',
        b'{"state":"ON","color":{"r":"1","g":2,"b":3}}',
        b'{"state":"ON","color":{"r":1.0,"g":2,"b":3}}',
        b'{"state":"ON","color":[1,2,3]}',
        b'{"state":"ON","color":{"r":{"a":1},"g":2,"b":3}}',
        b'{"state":"ON","entity_id":"light.example_other"}',
        b'{"state":"ON","service":"light.turn_off"}',
        b'{"state":"ON","domain":"lock"}',
        b'{"state":"ON","target":{"entity_id":"all"}}',
        b'{"state":"ON","data":{"brightness":1}}',
        b'{"state":"ON","variables":{"a":1}}',
        b'\xef\xbb\xbf{"state":"ON"}',
        b"\xff\xfe",
        b'{"state":"ON"}\x00',
        b'{"state":"ON"} trailing',
        b'{"state":"ON"}{"state":"OFF"}',
        b'{"state":"\xd0\x9eN"}',
        b"[" * 3000,
        b'{"state":"ON","brightness":' + b"9" * 5000 + b"}",
        b'{"state":"ON","x":"' + b"a" * (MAX_PAYLOAD_BYTES + 1) + b'"}',
    ],
)
def test_light_invalid_payloads(payload: bytes) -> None:
    assert not isinstance(light(light_plan(), payload), Accepted)
    bad(light(light_plan(), payload), Reason.invalid_payload)


def test_light_payload_at_size_cap_boundary() -> None:
    padding = b" " * (MAX_PAYLOAD_BYTES - len(b'{"state":"ON"}'))
    assert isinstance(light(light_plan(), b'{"state":"ON"}' + padding), Accepted)
    bad(light(light_plan(), b'{"state":"ON"}' + padding + b" "), Reason.invalid_payload)


# ---- switch, input_boolean, fan on/off, lock, cover tokens ----------------------------------------------------------


SWITCH = "switch.example_plug"


@pytest.mark.parametrize(
    "payload",
    [
        b"on",
        b"On",
        b"ON ",
        b" ON",
        b"ON\n",
        b"\nON",
        b"ON\x00",
        b"TOGGLE",
        b"1",
        b"true",
        b"",
        b'"ON"',
        b'{"state":"ON"}',
        b"{{ 'ON' }}",
        b"{{ states('lock.example_door') }}",
        "ОN".encode(),
        "ON​".encode(),
        b"\xff",
        b"ON" * 3000,
    ],
)
def test_switch_invalid_payloads(payload: bytes) -> None:
    bad(run(plan_of(grant(SWITCH)), SWITCH, "set", payload), Reason.invalid_payload)


def test_switch_on_off_and_input_boolean_service_domain() -> None:
    plan = plan_of(grant(SWITCH), grant("input_boolean.example_flag"))
    assert ok(run(plan, SWITCH, "set", "ON")) == ("switch.turn_on", SWITCH, {})
    assert ok(run(plan, SWITCH, "set", "OFF")) == ("switch.turn_off", SWITCH, {})
    assert ok(run(plan, "input_boolean.example_flag", "set", "ON"))[0] == "input_boolean.turn_on"


def test_switch_action_not_allowed() -> None:
    plan = plan_of(grant(SWITCH, actions=["turn_on"]))
    assert ok(run(plan, SWITCH, "set", "ON"))[0] == "switch.turn_on"
    bad(run(plan, SWITCH, "set", "OFF"), Reason.action_not_allowed)


def test_message_content_can_never_change_target_or_service() -> None:
    plan = plan_of(grant(SWITCH), grant("lock.example_door", actions=["lock"]))
    for payload in (
        "ON lock.example_door",
        "ON;lock.unlock",
        "lock.unlock",
        "UNLOCK",
        "ON\nentity_id: lock.example_door",
    ):
        decision = run(plan, SWITCH, "set", payload)
        assert isinstance(decision, Rejection)
    # a command on the switch topic can only ever target the switch
    assert ok(run(plan, SWITCH, "set", "ON"))[1] == SWITCH
    # the lock topic accepts no switch token
    bad(run(plan, "lock.example_door", "set", "ON"), Reason.invalid_payload)


def test_fan_on_off_percentage_and_direction() -> None:
    fan = "fan.example_fan"
    plan = plan_of(
        grant(fan, actions=["turn_on", "turn_off", "set_percentage", "set_direction"], limits={"percentage": [20, 80]})
    )
    assert ok(run(plan, fan, "set", "ON")) == ("fan.turn_on", fan, {})
    assert ok(run(plan, fan, "set", "OFF"))[0] == "fan.turn_off"
    assert ok(run(plan, fan, "set_percentage", "20")) == ("fan.set_percentage", fan, {"percentage": 20})
    assert ok(run(plan, fan, "set_percentage", "80"))[2] == {"percentage": 80}
    bad(run(plan, fan, "set_percentage", "19"), Reason.value_out_of_range)
    bad(run(plan, fan, "set_percentage", "81"), Reason.value_out_of_range)
    bad(run(plan, fan, "set_percentage", "-1"), Reason.value_out_of_range)
    bad(run(plan, fan, "set_percentage", "50.0"), Reason.invalid_payload)
    assert ok(run(plan, fan, "set_direction", "forward")) == ("fan.set_direction", fan, {"direction": "forward"})
    assert ok(run(plan, fan, "set_direction", "reverse"))[2] == {"direction": "reverse"}
    bad(run(plan, fan, "set_direction", "backward"), Reason.invalid_payload)
    bad(run(plan, fan, "set_direction", "Forward"), Reason.invalid_payload)


def test_fan_percentage_zero_needs_turn_off() -> None:
    fan = "fan.example_fan"
    plan = plan_of(grant(fan, actions=["turn_on", "set_percentage"]))
    bad(run(plan, fan, "set_percentage", "0"), Reason.action_not_allowed)
    assert ok(run(plan, fan, "set_percentage", "1"))[2] == {"percentage": 1}
    with_off = plan_of(grant(fan, actions=["turn_on", "turn_off", "set_percentage"]))
    assert ok(run(with_off, fan, "set_percentage", "0"))[2] == {"percentage": 0}


def test_fan_without_on_off_actions_rejects_on_and_off() -> None:
    fan = "fan.example_fan"
    plan = plan_of(grant(fan, actions=["set_percentage"]))
    bad(run(plan, fan, "set", "ON"), Reason.action_not_allowed)
    bad(run(plan, fan, "set", "OFF"), Reason.action_not_allowed)
    assert ok(run(plan, fan, "set_percentage", "10"))[1] == fan
    bad(run(plan, fan, "set_direction", "forward"), Reason.unknown_topic)


LOCK = "lock.example_door"


def test_lock_lock_unlock_and_no_code() -> None:
    plan = plan_of(grant(LOCK, actions=["lock", "unlock"]), guards={LOCK: GuardReason.lock_domain})
    assert ok(run(plan, LOCK, "set", "LOCK")) == ("lock.lock", LOCK, {})
    assert ok(run(plan, LOCK, "set", "UNLOCK")) == ("lock.unlock", LOCK, {})
    for payload in ("lock", "OPEN", "UNLOCK 1234", '{"action":"UNLOCK","code":"1234"}', "LOCK\n"):
        bad(run(plan, LOCK, "set", payload), Reason.invalid_payload)


def test_lock_listed_action_only() -> None:
    plan = plan_of(grant(LOCK, actions=["lock"]))
    assert ok(run(plan, LOCK, "set", "LOCK"))[0] == "lock.lock"
    bad(run(plan, LOCK, "set", "UNLOCK"), Reason.action_not_allowed)


def test_lock_without_action_list_has_no_command_route() -> None:
    plan = plan_of(grant(LOCK), guards={LOCK: GuardReason.lock_domain})
    for payload in ("LOCK", "UNLOCK"):
        bad(run(plan, LOCK, "set", payload), Reason.unknown_topic)


COVER = "cover.example_blind"


def test_cover_tokens_and_actions() -> None:
    plan = plan_of(grant(COVER, actions=["open", "close"]))
    assert ok(run(plan, COVER, "set", "OPEN")) == ("cover.open_cover", COVER, {})
    assert ok(run(plan, COVER, "set", "CLOSE")) == ("cover.close_cover", COVER, {})
    bad(run(plan, COVER, "set", "STOP"), Reason.action_not_allowed)
    for payload in ("open", "STOP ", "stop", "50", "OPEN\x00"):
        bad(run(plan, COVER, "set", payload), Reason.invalid_payload)
    default = plan_of(grant(COVER))
    assert ok(run(default, COVER, "set", "STOP"))[0] == "cover.stop_cover"
    bad(run(default, COVER, "set_position", "50"), Reason.unknown_topic)


def test_cover_position_and_tilt_limits() -> None:
    plan = plan_of(
        grant(
            COVER,
            actions=["set_position", "set_tilt_position"],
            limits={"position": [10, 90], "tilt_position": [0, 50]},
        )
    )
    assert ok(run(plan, COVER, "set_position", "10")) == ("cover.set_cover_position", COVER, {"position": 10})
    assert ok(run(plan, COVER, "set_position", "90"))[2] == {"position": 90}
    bad(run(plan, COVER, "set_position", "9"), Reason.value_out_of_range)
    bad(run(plan, COVER, "set_position", "91"), Reason.value_out_of_range)
    assert ok(run(plan, COVER, "set_tilt", "0")) == ("cover.set_cover_tilt_position", COVER, {"tilt_position": 0})
    assert ok(run(plan, COVER, "set_tilt", "50"))[2] == {"tilt_position": 50}
    bad(run(plan, COVER, "set_tilt", "51"), Reason.value_out_of_range)
    bad(run(plan, COVER, "set_tilt", "stop"), Reason.invalid_payload)
    bad(run(plan, COVER, "set", "OPEN"), Reason.unknown_topic)


@pytest.mark.parametrize(
    "payload", ["", "abc", "5.5", "1e1", "+5", "05", "- 5", "٣", " 5", "5 ", "NaN", "Infinity", "true", "{}", "9" * 30]
)
def test_integer_channels_reject_non_plain_integers(payload: str) -> None:
    plan = plan_of(grant(COVER, actions=["set_position"]))
    bad(run(plan, COVER, "set_position", payload), Reason.invalid_payload)


# ---- climate --------------------------------------------------------------------------------------------------------

CLIMATE = "climate.example_room"
CLIMATE_SNAP = snap(
    CLIMATE, "heat", min_temp=7, max_temp=30, fan_modes=["auto", "low", "high"], preset_modes=["eco", "comfort"]
)


def climate(plan: SatellitePlan, channel: str, payload: str) -> CommandDecision:
    """Send a payload to a climate channel with the example state.

    Args:
        plan: The plan.
        channel: The channel.
        payload: The payload.

    Returns:
        The decision.
    """
    return run(plan, CLIMATE, channel, payload, {CLIMATE: CLIMATE_SNAP})


def test_climate_temperature_limits_with_entity_range() -> None:
    plan = plan_of(grant(CLIMATE, limits={"temperature": [18, 40]}))
    assert ok(climate(plan, "set_temperature", "18")) == ("climate.set_temperature", CLIMATE, {"temperature": 18})
    assert ok(climate(plan, "set_temperature", "30"))[2] == {"temperature": 30}
    assert ok(climate(plan, "set_temperature", "20.5"))[2] == {"temperature": 20.5}
    bad(climate(plan, "set_temperature", "17.9"), Reason.value_out_of_range)
    bad(climate(plan, "set_temperature", "30.1"), Reason.value_out_of_range)
    bad(climate(plan, "set_temperature", "99"), Reason.value_out_of_range)


@pytest.mark.parametrize(
    "payload", ["NaN", "nan", "Infinity", "-Infinity", "1e999", "1e1", "abc", "", "21,5", ".5", "5.", "+21", "{{ 21 }}"]
)
def test_climate_temperature_invalid_payloads(payload: str) -> None:
    bad(climate(plan_of(grant(CLIMATE)), "set_temperature", payload), Reason.invalid_payload)


def test_climate_has_no_mode_channel_in_any_form() -> None:
    plan = plan_of(grant(CLIMATE, actions=["set_temperature", "set_fan_mode", "set_preset_mode"]))
    for channel in ("set_mode", "set_hvac_mode", "mode", "set", "set_power"):
        bad(climate(plan, channel, "heat"), Reason.unknown_topic)
    assert all(
        route.channel.value not in {"set_mode", "set_hvac_mode"}
        for entity in plan.grants[0].entities
        for route in entity.routes
    )


def test_climate_fan_and_preset_modes_use_the_intersection() -> None:
    plan = plan_of(
        grant(
            CLIMATE,
            actions=["set_fan_mode", "set_preset_mode"],
            fan_modes=["low", "high", "turbo"],
            preset_modes=["eco"],
        )
    )
    assert ok(climate(plan, "set_fan_mode", "low")) == ("climate.set_fan_mode", CLIMATE, {"fan_mode": "low"})
    bad(climate(plan, "set_fan_mode", "auto"), Reason.value_out_of_range)
    bad(climate(plan, "set_fan_mode", "turbo"), Reason.value_out_of_range)
    bad(climate(plan, "set_fan_mode", "LOW"), Reason.value_out_of_range)
    assert ok(climate(plan, "set_preset_mode", "eco")) == ("climate.set_preset_mode", CLIMATE, {"preset_mode": "eco"})
    bad(climate(plan, "set_preset_mode", "comfort"), Reason.value_out_of_range)
    bad(climate(plan, "set_temperature", "20"), Reason.unknown_topic)


def test_climate_fan_mode_without_grant_list_accepts_what_the_entity_offers() -> None:
    plan = plan_of(grant(CLIMATE, actions=["set_fan_mode"]))
    assert ok(climate(plan, "set_fan_mode", "auto"))[2] == {"fan_mode": "auto"}
    bad(climate(plan, "set_fan_mode", "turbo"), Reason.value_out_of_range)
    bad(run(plan, CLIMATE, "set_fan_mode", "auto"), Reason.value_out_of_range)


# ---- number, select -------------------------------------------------------------------------------------------------

NUMBER = "number.example_level"


def test_number_limits_and_service_domain() -> None:
    plan = plan_of(grant(NUMBER, limits={"value": [5, 15]}), grant("input_number.example_helper"))
    snaps = {NUMBER: snap(NUMBER, "1", min=0, max=10)}
    assert ok(run(plan, NUMBER, "set", "5", snaps)) == ("number.set_value", NUMBER, {"value": 5})
    assert ok(run(plan, NUMBER, "set", "10", snaps))[2] == {"value": 10}
    assert ok(run(plan, NUMBER, "set", "7.25", snaps))[2] == {"value": 7.25}
    bad(run(plan, NUMBER, "set", "4.99", snaps), Reason.value_out_of_range)
    bad(run(plan, NUMBER, "set", "10.01", snaps), Reason.value_out_of_range)
    helper = {"input_number.example_helper": snap("input_number.example_helper", "1", min=0, max=10)}
    assert ok(run(plan, "input_number.example_helper", "set", "3", helper))[0] == "input_number.set_value"


@pytest.mark.parametrize(
    "payload", ["NaN", "Infinity", "-Infinity", "1e999", "1e2", "0x10", "1_000", "1,5", "--1", "", "5%"]
)
def test_number_invalid_payloads(payload: str) -> None:
    bad(run(plan_of(grant(NUMBER)), NUMBER, "set", payload), Reason.invalid_payload)


SELECT = "select.example_mode"
SELECT_SNAP = snap(SELECT, "a", options=["a", "b", "c", "{{ 1 + 1 }}"])


def test_select_option_must_be_in_entity_options_and_grant_list() -> None:
    plan = plan_of(grant(SELECT, options=["a", "b", "x"]), grant("input_select.example_helper"))
    snaps = {SELECT: SELECT_SNAP}
    assert ok(run(plan, SELECT, "set", "a", snaps)) == ("select.select_option", SELECT, {"option": "a"})
    bad(run(plan, SELECT, "set", "c", snaps), Reason.value_out_of_range)
    bad(run(plan, SELECT, "set", "x", snaps), Reason.value_out_of_range)
    bad(run(plan, SELECT, "set", "A", snaps), Reason.value_out_of_range)
    bad(run(plan, SELECT, "set", "а", snaps), Reason.value_out_of_range)  # Cyrillic a
    bad(run(plan, SELECT, "set", "a ", snaps), Reason.value_out_of_range)
    bad(run(plan, SELECT, "set", "a\n", snaps), Reason.invalid_payload)
    bad(run(plan, SELECT, "set", "", snaps), Reason.invalid_payload)
    bad(run(plan, SELECT, "set", "a" * 300, snaps), Reason.invalid_payload)
    assert (
        ok(
            run(
                plan,
                "input_select.example_helper",
                "set",
                "a",
                {"input_select.example_helper": snap("input_select.example_helper", "a", options=["a"])},
            )
        )[0]
        == "input_select.select_option"
    )


def test_select_template_is_never_evaluated() -> None:
    plan = plan_of(grant(SELECT))
    snaps = {SELECT: SELECT_SNAP}
    # not in the list: out of range (a literal), nothing is evaluated
    bad(run(plan, SELECT, "set", "{{ states('lock.example_door') }}", snaps), Reason.value_out_of_range)
    # in the list: forwarded as the literal text
    assert ok(run(plan, SELECT, "set", "{{ 1 + 1 }}", snaps))[2] == {"option": "{{ 1 + 1 }}"}


def test_select_without_entity_and_without_grant_list_accepts_nothing() -> None:
    plan = plan_of(grant(SELECT))
    bad(run(plan, SELECT, "set", "a"), Reason.value_out_of_range)
    listed = plan_of(grant(SELECT, options=["a"]))
    assert ok(run(listed, SELECT, "set", "a"))[2] == {"option": "a"}


# ---- buttons, scene, script, free button ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "payload",
    [
        b"press",
        b"PRESS ",
        b" PRESS",
        b"PRESS\n",
        b"PRESS\x00",
        b"",
        b'{"press":1}',
        b"ON",
        b"PRESSPRESS",
        "PRЕSS".encode(),
    ],
)
def test_button_invalid_payloads(payload: bytes) -> None:
    plan = plan_of(
        grant("button.example_press"), grant("scene.example_scene"), grant("script.example_good_night"), button()
    )
    for grant_id in ("button.example_press", "script.example_good_night", "button_example_rest_action"):
        bad(run(plan, grant_id, "set", payload), Reason.invalid_payload)


def test_button_and_input_button() -> None:
    plan = plan_of(grant("button.example_press"), grant("input_button.example_helper"))
    assert ok(run(plan, "button.example_press", "set", "PRESS")) == ("button.press", "button.example_press", {})
    assert ok(run(plan, "input_button.example_helper", "set", "PRESS"))[0] == "input_button.press"


def test_scene_activate() -> None:
    plan = plan_of(grant("scene.example_scene"))
    assert ok(run(plan, "scene.example_scene", "set", "ON")) == ("scene.turn_on", "scene.example_scene", {})
    for payload in ("on", "OFF", "PRESS", "ON "):
        bad(run(plan, "scene.example_scene", "set", payload), Reason.invalid_payload)


def test_script_start_with_fixed_variables_only() -> None:
    script = "script.example_good_night"
    plan = plan_of(grant(script, data={"level": 2, "nested": {"a": [1, 2]}}), grant("script.example_plain"))
    assert ok(run(plan, script, "set", "PRESS")) == (
        "script.turn_on",
        script,
        {"variables": {"level": 2, "nested": {"a": [1, 2]}}},
    )
    assert ok(run(plan, "script.example_plain", "set", "PRESS")) == ("script.turn_on", "script.example_plain", {})
    for payload in (
        '{"variables":{"level":9}}',
        'PRESS {"level":9}',
        '{"entity_id":"script.example_plain"}',
        "level=9",
    ):
        bad(run(plan, script, "set", payload), Reason.invalid_payload)


def test_free_button_fixed_service_data_and_no_target() -> None:
    plan = plan_of(button())
    assert ok(run(plan, "button_example_rest_action", "set", "PRESS")) == ("rest_command.example", None, {"level": 2})
    for payload in ('{"service":"lock.unlock","data":{"level":9}}', "rest_command.other", "PRESS lock.unlock"):
        bad(run(plan, "button_example_rest_action", "set", payload), Reason.invalid_payload)


def test_free_button_service_blocked_globally_has_no_route() -> None:
    plan = plan_of(button(), global_config=GlobalConfig(blocked_domains=frozenset({"rest_command"})))
    bad(run(plan, "button_example_rest_action", "set", "PRESS"), Reason.unknown_topic)


def test_free_button_data_is_immutable_and_independent_per_call() -> None:
    plan = plan_of(button())
    first = run(plan, "button_example_rest_action", "set", "PRESS")
    assert isinstance(first, Accepted)
    with pytest.raises(TypeError):
        first.call.data["level"] = 9  # type: ignore[index]  # the mapping is read-only; the test attempts the write
    assert ok(run(plan, "button_example_rest_action", "set", "PRESS"))[2] == {"level": 2}


# ---- unknown topics -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "topic",
    [
        "sat/example/cmd/switch_example_other/set",
        "sat/example/cmd/switch_example_plug/set_position",
        "sat/example/cmd/switch_example_plug/other",
        "sat/example/cmd/switch_example_plug",
        "sat/example/cmd/switch_example_plug/set/",
        "sat/example/cmd/switch_example_plug/set/extra",
        "sat/example/cmd/switch_example_plug/+",
        "sat/example/cmd/+/set",
        "sat/example/cmd/#",
        "sat/example/cmd/Switch_Example_Plug/set",
        "sat/example/cmd//set",
        "sat/example/state/switch_example_plug/set",
        "sat/example/discovery/switch/x/config",
        "sat/other/cmd/switch_example_plug/set",
        "sat/examples/cmd/switch_example_plug/set",
        "other/example/cmd/switch_example_plug/set",
        "/sat/example/cmd/switch_example_plug/set",
        "sat/example/cmd/switch_example_plug/set\x00",
        "sat/example/cmd/switch_example_plug/set\n",
        "sat/example/cmd/switch_example_plug/" + "a" * 600,
        "",
        "sat/example/status",
    ],
)
def test_unknown_topics_are_rejected(topic: str) -> None:
    plan = plan_of(grant(SWITCH), grant("sensor.example_temperature", Mode.read))
    decision = decide(plan, topic, b"ON", {})
    rejection = bad(decision, Reason.unknown_topic)
    assert rejection.satellite == "example"


def test_unknown_topic_of_a_known_grant_names_the_grant_only_if_strictly_parsed() -> None:
    plan = plan_of(grant(SWITCH))
    named = bad(decide(plan, command_topic("switch_example_plug", "other"), b"x", {}), Reason.unknown_topic)
    assert named.grant_id == "switch_example_plug"
    assert bad(decide(plan, "sat/example/cmd/a b/set", b"x", {}), Reason.unknown_topic).grant_id is None


def test_a_command_channel_of_another_component_is_unknown() -> None:
    plan = plan_of(grant(SWITCH), grant(LIGHT))
    for channel in ("set_position", "set_tilt", "set_percentage", "set_temperature", "set_direction", "set_fan_mode"):
        bad(run(plan, SWITCH, channel, "ON"), Reason.unknown_topic)
        bad(run(plan, LIGHT, channel, '{"state":"ON"}'), Reason.unknown_topic)


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.entity)
def test_read_mode_grants_accept_no_command_on_any_channel(case: object) -> None:
    from tests.test_mapping import Case

    assert isinstance(case, Case)
    plan = plan_of(grant(case.entity, Mode.read))
    for channel in (
        "set",
        "set_position",
        "set_tilt",
        "set_temperature",
        "set_fan_mode",
        "set_preset_mode",
        "set_percentage",
        "set_direction",
    ):
        for payload in ("ON", "PRESS", '{"state":"ON"}', "1"):
            bad(run(plan, case.entity, channel, payload), Reason.unknown_topic)


def test_no_grant_means_no_command_at_all() -> None:
    plan = plan_of(grant(SWITCH))
    bad(run(plan, "switch.example_ungranted", "set", "ON"), Reason.unknown_topic)
    empty = plan_of()
    bad(run(empty, SWITCH, "set", "ON"), Reason.unknown_topic)


# ---- guarded entities (US-017, FR-20, FR-21) ------------------------------------------------------------------------


def test_guarded_switch_without_list_rejects_every_command() -> None:
    entity = "switch.example_gate"
    plan = plan_of(grant(entity), guards={entity: GuardReason.label_on_entity})
    for payload in ("ON", "OFF"):
        bad(run(plan, entity, "set", payload), Reason.unknown_topic)


def test_guarded_switch_with_list_only_the_listed_action() -> None:
    entity = "switch.example_gate"
    plan = plan_of(grant(entity, actions=["turn_on"]), guards={entity: GuardReason.label_on_device})
    assert ok(run(plan, entity, "set", "ON"))[0] == "switch.turn_on"
    bad(run(plan, entity, "set", "OFF"), Reason.action_not_allowed)


def test_unguarded_switch_has_defaults_and_label_set_later_tightens() -> None:
    entity = "switch.example_gate"
    before = plan_of(grant(entity))
    assert ok(run(before, entity, "set", "OFF"))[0] == "switch.turn_off"
    after = plan_of(grant(entity), guards={entity: GuardReason.label_on_entity})
    bad(run(after, entity, "set", "OFF"), Reason.unknown_topic)
    bad(run(after, entity, "set", "ON"), Reason.unknown_topic)


def test_gate_cover_without_list_is_display_only_and_with_list_only_the_listed() -> None:
    entity = "cover.example_gate"
    guard = GuardReason.cover_device_class
    bare = plan_of(grant(entity), guards={entity: guard})
    for payload in ("OPEN", "CLOSE", "STOP"):
        bad(run(bare, entity, "set", payload), Reason.unknown_topic)
    listed = plan_of(grant(entity, actions=["open"]), guards={entity: guard})
    assert ok(run(listed, entity, "set", "OPEN"))[0] == "cover.open_cover"
    bad(run(listed, entity, "set", "CLOSE"), Reason.action_not_allowed)


def test_global_blocks_remove_commands() -> None:
    plan = plan_of(grant(SWITCH), global_config=GlobalConfig(blocked_services=frozenset({"switch.turn_off"})))
    assert ok(run(plan, SWITCH, "set", "ON"))[0] == "switch.turn_on"
    bad(run(plan, SWITCH, "set", "OFF"), Reason.action_not_allowed)


# ---- entity absent / unavailable ------------------------------------------------------------------------------------


def test_command_for_an_absent_or_unavailable_entity_is_still_validated_normally() -> None:
    plan = plan_of(grant(SWITCH))
    assert ok(run(plan, SWITCH, "set", "ON"))[0] == "switch.turn_on"
    assert ok(run(plan, SWITCH, "set", "ON", {SWITCH: snap(SWITCH, "unavailable")}))[0] == "switch.turn_on"
    bad(run(plan, SWITCH, "set", "FOO"), Reason.invalid_payload)


# ---- rate limit composition (US-016) --------------------------------------------------------------------------------


def test_rate_limit_counts_only_accepted_commands() -> None:
    plan = plan_of(grant(SWITCH, rate_limit={"count": 2, "seconds": 60}))
    limiter = CommandRateLimiter()

    def send(payload: str, now: float) -> CommandDecision:
        return decide_limited(plan, command_topic("switch_example_plug", "set"), payload.encode(), {}, limiter, now)

    for index in range(5):
        bad(send("garbage", float(index)), Reason.invalid_payload)
    assert isinstance(send("ON", 10.0), Accepted)
    assert isinstance(send("OFF", 11.0), Accepted)
    limited = bad(send("ON", 12.0), Reason.rate_limited)
    assert limited.grant_id == "switch_example_plug" and limited.actions == (Action.turn_on,)
    bad(send("garbage", 13.0), Reason.invalid_payload)
    assert isinstance(send("ON", 71.0), Accepted)


def test_rate_limit_uses_satellite_limit_without_grant_limit_and_ignores_rejections() -> None:
    plan = plan_of(grant(SWITCH), rate_limit={"count": 1, "seconds": 60})
    limiter = CommandRateLimiter()
    unknown = decide(plan, "sat/example/cmd/nope/set", b"ON", {})
    assert apply_rate_limit(unknown, plan, limiter, 0.0) is unknown
    first = decide(plan, command_topic("switch_example_plug", "set"), b"ON", {})
    assert apply_rate_limit(first, plan, limiter, 1.0) is first
    again = decide(plan, command_topic("switch_example_plug", "set"), b"ON", {})
    bad(apply_rate_limit(again, plan, limiter, 2.0), Reason.rate_limited)


def test_rate_limit_without_configuration_never_limits() -> None:
    plan = plan_of(grant(SWITCH))
    limiter = CommandRateLimiter()
    for index in range(100):
        assert isinstance(
            decide_limited(plan, command_topic("switch_example_plug", "set"), b"ON", {}, limiter, float(index)),
            Accepted,
        )


def test_rate_limit_rejects_a_non_finite_clock() -> None:
    plan = plan_of(grant(SWITCH, rate_limit={"count": 1, "seconds": 60}))
    accepted = decide(plan, command_topic("switch_example_plug", "set"), b"ON", {})
    with pytest.raises(ValueError, match="finite"):
        apply_rate_limit(accepted, plan, CommandRateLimiter(), float("nan"))


# ---- log record (US-014) --------------------------------------------------------------------------------------------

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)


def test_log_record_of_an_executed_and_a_failed_command() -> None:
    plan = plan_of(grant(LIGHT, actions=LIGHT_ALL))
    decision = light(plan, '{"state":"ON","brightness":5}')
    record = log_record(decision, NOW)
    assert record.fields() == {
        "time": "2026-12-09T12:00:00+00:00",
        "satellite": "example",
        "grant": "light_example_ceiling",
        "action": "turn_on+brightness",
        "value": '{"brightness":5,"state":"ON"}',
        "result": "executed",
        "reason": None,
        "detail": None,
    }
    assert log_record(decision, NOW, Result.failed).result is Result.failed


def test_log_record_of_a_rejection_has_reason_and_all_fields() -> None:
    plan = plan_of(grant(SWITCH, actions=["turn_on"]))
    record = log_record(run(plan, SWITCH, "set", "OFF"), NOW, Result.executed)
    assert record.result is Result.rejected
    assert record.reason is Reason.action_not_allowed
    assert record.action == "turn_off"
    assert record.value == "OFF"
    assert record.grant == "switch_example_plug" and record.satellite == "example"
    assert set(record.fields()) == {"time", "satellite", "grant", "action", "value", "result", "reason", "detail"}


def test_log_record_requires_an_aware_time_and_covers_every_reason() -> None:
    plan = plan_of(grant(SWITCH))
    with pytest.raises(ValueError, match="timezone"):
        log_record(run(plan, SWITCH, "set", "ON"), datetime(2026, 12, 9))
    assert {reason.value for reason in Reason} == {
        "unknown_topic",
        "action_not_allowed",
        "value_out_of_range",
        "invalid_payload",
        "rate_limited",
    }


def test_log_value_is_escaped_and_capped_so_a_satellite_cannot_forge_lines() -> None:
    plan = plan_of(grant(SWITCH))
    payload = b"ON\n2026-12-09T12:00:00 satellite=evil result=executed\r\x1b[31m\x00\xff\\n" + b"A" * 1000
    rejection = bad(run(plan, SWITCH, "set", payload), Reason.invalid_payload)
    assert "\n" not in rejection.value and "\r" not in rejection.value and "\x1b" not in rejection.value
    assert "\x00" not in rejection.value
    assert "\\x0a2026" in rejection.value and "\\\\n" in rejection.value and "\\xff" in rejection.value
    assert len(rejection.value) <= MAX_LOG_VALUE_CHARS + len("...(truncated)")
    assert rejection.value.endswith("...(truncated)")
    record = log_record(rejection, NOW)
    assert "\n" not in "".join(str(item) for item in record.fields().values())


def test_render_payload_short_and_unicode() -> None:
    assert render_payload(b"PRESS") == "PRESS"
    assert render_payload("Grüße".encode()) == "Grüße"
    assert render_payload(b"\x80") == "\\x80"
    assert render_payload(b"\xe2\x80\xa8") == "\\u2028"
    assert render_payload(b"a" * 600).endswith("...(truncated)")


def test_huge_json_integer_is_out_of_range_not_a_crash() -> None:
    bad(light(light_plan(), b'{"state":"ON","brightness":' + b"9" * 400 + b"}"), Reason.value_out_of_range)


def test_the_accepted_value_is_rendered_safely_too() -> None:
    entity = "select.example_mode"
    plan = plan_of(grant(entity))
    value = "a" * 200
    decision = run(plan, entity, "set", value, {entity: snap(entity, "x", options=[value])})
    assert isinstance(decision, Accepted)
    assert len(decision.value) <= MAX_LOG_VALUE_CHARS + len("...(truncated)")
    assert decision.call.data["option"] == value


def test_decide_never_raises_on_any_bytes() -> None:
    plan = plan_of(grant(LIGHT, actions=LIGHT_ALL), grant(SWITCH), grant("climate.example_room"))
    topics = [command_topic("light_example_ceiling", "set"), command_topic("switch_example_plug", "set"), "x"]
    payloads = [
        bytes(range(256)),
        b"\x00" * 10,
        b"{" * 5000,
        b'{"state":"ON","a":' * 300,
        b"\xff" * 5000,
        "\U0001f600".encode(),
    ]
    for topic in topics:
        for payload in payloads:
            assert isinstance(decide(plan, topic, payload, {}), Accepted | Rejection)
