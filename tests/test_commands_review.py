"""Regression tests of the review findings in the command decision (C1, C2, C3, C5)."""

import pytest

from hasplitbridge import commands
from hasplitbridge.commands import Accepted
from hasplitbridge.commands import RejectionReason
from hasplitbridge.grants import Mode
from hasplitbridge.mapping import ResolvedCommand
from tests.mapping_fixtures import grant
from tests.mapping_fixtures import plan_of
from tests.mapping_fixtures import snap
from tests.test_commands import bad
from tests.test_commands import ok
from tests.test_commands import run

NUMBER = "number.example_level"
CLIMATE = "climate.example_room"
LIGHT = "light.example_ceiling"
FAN = "fan.example_fan"
Reason = RejectionReason


# ---- C1: ranges fail closed -----------------------------------------------------------------------------------------


def test_number_without_any_real_bound_is_rejected_as_range_unknown() -> None:
    plan = plan_of(grant(NUMBER))
    for snaps in (
        {},
        {NUMBER: snap(NUMBER, "1")},
        {NUMBER: snap(NUMBER, "1", min=0)},
        {NUMBER: snap(NUMBER, "1", max=9)},
    ):
        rejection = bad(run(plan, NUMBER, "set", "999999", snaps), Reason.value_out_of_range)
        assert rejection.detail == "range unknown"
    bad(run(plan, NUMBER, "set", "5", {NUMBER: snap(NUMBER, "1", min=0)}), Reason.value_out_of_range)


def test_number_with_a_snapshot_range_is_bounded_but_an_unavailable_entity_reports_nothing() -> None:
    plan = plan_of(grant(NUMBER))
    snaps = {NUMBER: snap(NUMBER, "1", min=0, max=10)}
    assert ok(run(plan, NUMBER, "set", "10", snaps))[2] == {"value": 10}
    bad(run(plan, NUMBER, "set", "999999", snaps), Reason.value_out_of_range)
    gone = {NUMBER: snap(NUMBER, "unavailable", min=0, max=10)}
    assert bad(run(plan, NUMBER, "set", "5", gone), Reason.value_out_of_range).detail == "range unknown"


def test_number_with_a_grant_limit_is_bounded_without_a_snapshot() -> None:
    plan = plan_of(grant(NUMBER, limits={"value": [5, 15]}))
    assert ok(run(plan, NUMBER, "set", "15"))[2] == {"value": 15}
    bad(run(plan, NUMBER, "set", "15.5"), Reason.value_out_of_range)
    bad(run(plan, NUMBER, "set", "999999"), Reason.value_out_of_range)


def test_climate_temperature_without_a_real_bound_is_rejected() -> None:
    plan = plan_of(grant(CLIMATE))
    assert bad(run(plan, CLIMATE, "set_temperature", "21"), Reason.value_out_of_range).detail == "range unknown"
    half = {CLIMATE: snap(CLIMATE, "heat", min_temp=7)}
    assert bad(run(plan, CLIMATE, "set_temperature", "21", half), Reason.value_out_of_range).detail == "range unknown"
    full = {CLIMATE: snap(CLIMATE, "heat", min_temp=7, max_temp=30)}
    assert ok(run(plan, CLIMATE, "set_temperature", "21", full))[2] == {"temperature": 21}
    bad(run(plan, CLIMATE, "set_temperature", "300", full), Reason.value_out_of_range)
    limited = plan_of(grant(CLIMATE, limits={"temperature": [10, 25]}))
    assert ok(run(limited, CLIMATE, "set_temperature", "25"))[2] == {"temperature": 25}


def test_colour_temperature_without_a_real_bound_is_rejected() -> None:
    plan = plan_of(grant(LIGHT, actions=["turn_on", "color_temp"]))
    body = '{"state":"ON","color_temp":2700}'
    assert bad(run(plan, LIGHT, "set", body), Reason.value_out_of_range).detail == "range unknown"
    own = {LIGHT: snap(LIGHT, "on", min_color_temp_kelvin=2000, max_color_temp_kelvin=6500)}
    assert ok(run(plan, LIGHT, "set", body, own))[2] == {"color_temp_kelvin": 2700}
    bad(run(plan, LIGHT, "set", '{"state":"ON","color_temp":39000}', own), Reason.value_out_of_range)
    limited = plan_of(grant(LIGHT, actions=["turn_on", "color_temp"], limits={"color_temp_kelvin": [2200, 4000]}))
    assert ok(run(limited, LIGHT, "set", body))[2] == {"color_temp_kelvin": 2700}
    bad(run(limited, LIGHT, "set", '{"state":"ON","color_temp":4001}'), Reason.value_out_of_range)


# ---- C2: rejection order --------------------------------------------------------------------------------------------


def test_light_fields_are_all_type_checked_before_any_range_or_action() -> None:
    plan = plan_of(grant(LIGHT, actions=["turn_on", "turn_off", "color", "brightness", "color_temp"]))
    body = '{"state":"ON","color":{"r":999,"g":0,"b":0},"color_temp":"warm"}'
    bad(run(plan, LIGHT, "set", body), Reason.invalid_payload)


def test_light_actions_are_checked_before_the_colour_range() -> None:
    plan = plan_of(grant(LIGHT, actions=["turn_on", "turn_off"]))
    body = '{"state":"ON","color":{"r":999,"g":0,"b":0}}'
    bad(run(plan, LIGHT, "set", body), Reason.action_not_allowed)
    colour = plan_of(grant(LIGHT, actions=["turn_on", "color"]))
    bad(run(colour, LIGHT, "set", body), Reason.value_out_of_range)
    assert ok(run(colour, LIGHT, "set", '{"state":"ON","color":{"r":255,"g":0,"b":0}}'))[2] == {
        "rgb_color": [255, 0, 0]
    }


def test_fan_percentage_zero_checks_the_action_before_the_range() -> None:
    plan = plan_of(grant(FAN, actions=["set_percentage"], limits={"percentage": [10, 100]}))
    bad(run(plan, FAN, "set_percentage", "0"), Reason.action_not_allowed)
    bad(run(plan, FAN, "set_percentage", "5"), Reason.value_out_of_range)
    allowed = plan_of(grant(FAN, actions=["set_percentage", "turn_off"], limits={"percentage": [10, 100]}))
    bad(run(allowed, FAN, "set_percentage", "0"), Reason.value_out_of_range)


# ---- C3: the logged value is the validated one ----------------------------------------------------------------------


def test_the_logged_value_of_a_decimal_is_the_value_that_is_sent() -> None:
    plan = plan_of(grant(NUMBER, limits={"value": [0, 100]}), grant(CLIMATE, limits={"temperature": [5, 30]}))
    for entity, channel, key in ((NUMBER, "set", "value"), (CLIMATE, "set_temperature", "temperature")):
        decision = run(plan, entity, channel, "21.50000000000000000001")
        assert isinstance(decision, Accepted)
        assert decision.value == "21.5"
        assert decision.call.data[key] == 21.5


# ---- C5: an action-less route is rejected, never unpacked -----------------------------------------------------------


def test_a_fan_with_only_a_percentage_has_a_set_route_without_actions_and_rejects_on_off() -> None:
    plan = plan_of(grant(FAN, actions=["set_percentage"]))
    route = plan.grants[0].entities[0].route("set")
    assert route is not None
    assert route.actions == frozenset()
    bad(run(plan, FAN, "set", "ON"), Reason.action_not_allowed)
    bad(run(plan, FAN, "set", "OFF"), Reason.action_not_allowed)


def test_a_route_without_a_single_action_is_rejected_and_never_raises() -> None:
    plan = plan_of(grant("button.example_press", Mode.control))
    resolved = plan.resolve_command("sat/example/cmd/button_example_press/set")
    assert resolved is not None
    empty = resolved.route.model_copy(update={"actions": frozenset()})
    broken = ResolvedCommand(grant=resolved.grant, entity=resolved.entity, route=empty)
    with pytest.raises(commands._Reject) as raised:
        commands._press(broken.grant, broken, "PRESS")
    assert raised.value.reason is Reason.action_not_allowed
