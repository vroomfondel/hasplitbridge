"""Tests of the remote command decision: every rule is attacked (US-006, US-008, US-014, US-016, FR-6, FR-7, FR-8)."""

from datetime import UTC
from datetime import datetime

import pytest

from hasplitbridge.commands import Accepted
from hasplitbridge.commands import CommandDecision
from hasplitbridge.commands import Rejection
from hasplitbridge.commands import RejectionReason
from hasplitbridge.commands import Result
from hasplitbridge.commands import decide
from hasplitbridge.commands import decide_limited
from hasplitbridge.commands import log_record
from hasplitbridge.grants import Action
from hasplitbridge.grants import GlobalConfig
from hasplitbridge.grants import Mode
from hasplitbridge.mapping import SatellitePlan
from hasplitbridge.mapping_types import COMMAND_TOPIC_KEYS
from hasplitbridge.mapping_types import GrantPlan
from hasplitbridge.payloads import MAX_PAYLOAD_BYTES
from hasplitbridge.ratelimit import CommandRateLimiter
from tests.mapping_fixtures import command_topic
from tests.mapping_fixtures import context
from tests.mapping_fixtures import grant
from tests.mapping_fixtures import plan_of
from tests.test_commands import bad
from tests.test_commands import ok
from tests.test_mapping_remote import ACTIVITIES
from tests.test_mapping_remote import BUTTONS
from tests.test_mapping_remote import GID
from tests.test_mapping_remote import HUB
from tests.test_mapping_remote import discovery
from tests.test_mapping_remote import full_hub
from tests.test_mapping_remote import hub
from tests.test_mapping_remote import hub_snap

Reason = RejectionReason
OTHER = "remote.example_other"
OTHER_GID = "remote_example_other"


def two_hubs() -> SatellitePlan:
    """Build a plan with the example hub and a second remote with a button of its own.

    Returns:
        The plan.
    """
    other = grant(OTHER, Mode.control, activities=["Other Activity"], buttons={"other_key": {"command": "OTHER"}})
    return plan_of(full_hub(), other)


def send(plan: SatellitePlan, channel: str, payload: bytes | str, grant_id: str = GID) -> CommandDecision:
    """Decide a command on a channel of a remote grant.

    Args:
        plan: The plan.
        channel: The command channel segment.
        payload: The payload.
        grant_id: The grant id.

    Returns:
        The decision.
    """
    raw = payload.encode() if isinstance(payload, str) else payload
    return decide(plan, command_topic(grant_id, channel), raw, {})


# ---- accepted commands ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("option", ["Watch TV", "Music"])
def test_a_listed_activity_calls_remote_turn_on_on_the_granted_entity(option: str) -> None:
    decision = send(plan_of(full_hub()), "set_activity", option)
    assert ok(decision) == ("remote.turn_on", HUB, {"activity": option})
    assert isinstance(decision, Accepted) and decision.actions == (Action.select_option,) and decision.value == option


def test_a_button_calls_send_command_with_the_grants_command_and_no_device() -> None:
    assert ok(send(plan_of(full_hub()), "button_volume_up", "PRESS")) == (
        "remote.send_command",
        HUB,
        {"command": "VOLUME_UP"},
    )


def test_a_button_with_a_device_passes_the_grants_device() -> None:
    decision = send(plan_of(full_hub()), "button_mute", "PRESS")
    assert ok(decision) == ("remote.send_command", HUB, {"command": "MUTE", "device": "Example TV"})
    assert isinstance(decision, Accepted) and decision.actions == (Action.press,) and decision.value == "PRESS"


def test_the_service_call_has_exactly_the_fixed_keys() -> None:
    decision = send(plan_of(full_hub()), "button_mute", "PRESS")
    assert isinstance(decision, Accepted)
    assert (decision.call.domain, decision.call.service) == ("remote", "send_command")
    assert set(decision.call.data) == {"command", "device"}


def test_the_activity_is_not_narrowed_by_the_entitys_own_list() -> None:
    plan = plan_of(full_hub())
    snapshots = {HUB: hub_snap("on", activity_list=["Something Else"])}
    decision = decide(plan, command_topic(GID, "set_activity"), b"Watch TV", snapshots)
    assert ok(decision)[2] == {"activity": "Watch TV"}


def test_a_command_is_validated_for_an_unavailable_or_absent_entity() -> None:
    plan = plan_of(full_hub())
    for snapshots in ({}, {HUB: hub_snap("unavailable")}):
        decision = decide(plan, command_topic(GID, "button_mute"), b"PRESS", snapshots)
        assert isinstance(decision, Accepted)


# ---- activity rejections --------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "option",
    [
        "Not Listed",
        "watch tv",
        "WATCH TV",
        "Watch tv",
        " Watch TV",
        "Watch TV ",
        "Watch  TV",
        "Wаtch TV",  # Cyrillic a
        "Ｗatch TV",  # full-width W
        "Musić",  # combining accent
        "{{ states('light.example_ceiling') }}",
        "{% for x in range(9) %}Music{% endfor %}",
        "${Music}",
        "Music; Watch TV",
        '{"activity": "Music"}',
        '"Music"',
        "['Music']",
        "Music,Watch TV",
        "remote.turn_off",
    ],
)
def test_an_activity_that_is_not_listed_byte_for_byte_is_out_of_range(option: str) -> None:
    rejection = bad(send(plan_of(full_hub()), "set_activity", option), Reason.value_out_of_range)
    assert rejection.actions == (Action.select_option,)


@pytest.mark.parametrize(
    "payload",
    [
        "Watch\u00a0TV".encode(),
        "Watch TV\u200b".encode(),
        b"",
        b"Music\n",
        b"\tMusic",
        b"Mu\x00sic",
        b"\xff\xfe",
        b"Music\xc3",
        b"x" * 256,
        b"\x1b[31mMusic",
    ],
)
def test_an_activity_payload_that_is_not_printable_text_is_invalid(payload: bytes) -> None:
    bad(send(plan_of(full_hub()), "set_activity", payload), Reason.invalid_payload)


def test_an_oversized_payload_is_invalid_on_both_kinds_of_channel() -> None:
    plan = plan_of(full_hub())
    big = b"A" * (MAX_PAYLOAD_BYTES + 1)
    bad(send(plan, "set_activity", big), Reason.invalid_payload)
    bad(send(plan, "button_mute", big), Reason.invalid_payload)


def test_an_activity_is_never_taken_from_a_json_object_with_injected_keys() -> None:
    plan = plan_of(full_hub())
    for body in (
        '{"activity": "Music", "entity_id": "light.example_ceiling"}',
        '{"command": "FORMAT_DISK", "device": "x"}',
        '{"service": "light.turn_off"}',
    ):
        decision = send(plan, "set_activity", body)
        bad(decision, Reason.value_out_of_range)
        assert not isinstance(decision, Accepted)


def test_a_listed_activity_with_trailing_text_is_still_not_listed() -> None:
    bad(send(plan_of(full_hub()), "set_activity", "Music\nremote.turn_off"), Reason.invalid_payload)
    bad(send(plan_of(full_hub()), "set_activity", "Music remote.turn_off"), Reason.value_out_of_range)


def test_a_listed_activity_that_looks_like_a_template_is_taken_literally_and_never_evaluated() -> None:
    template = "{{ 1 + 1 }}"
    plan = plan_of(hub(activities=[template]))
    assert ok(send(plan, "set_activity", template))[2] == {"activity": template}
    bad(send(plan, "set_activity", "2"), Reason.value_out_of_range)


def test_a_listed_activity_that_cannot_be_sent_is_not_accepted_either() -> None:
    plan = plan_of(hub(activities=["Good", "Bad\nName"]))
    bad(send(plan, "set_activity", "Bad\nName"), Reason.invalid_payload)
    assert ok(send(plan, "set_activity", "Good"))[2] == {"activity": "Good"}


# ---- button rejections ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "payload",
    [
        b"",
        b"press",
        b"Press",
        b"PRESS ",
        b" PRESS",
        b"PRESS\n",
        b"PRESS\x00",
        b"PRESSX",
        b"PRESS PRESS",
        b"ON",
        b"VOLUME_UP",
        b"\xff",
        b'{"command": "FORMAT_DISK", "device": "x", "entity_id": "light.example_ceiling", "service": "x.y"}',
        b'{"state": "PRESS"}',
        b"{{ 'PRESS' }}",
    ],
)
def test_a_button_payload_other_than_exactly_press_is_invalid(payload: bytes) -> None:
    rejection = bad(send(plan_of(full_hub()), "button_mute", payload), Reason.invalid_payload)
    assert rejection.actions in {(), (Action.press,)}


def test_a_button_that_is_not_in_the_grant_has_no_topic() -> None:
    plan = plan_of(full_hub())
    for channel in ("button_power", "button_", "button_volume_down", "button_mute_", "button_MUTE", "button", "mute"):
        bad(send(plan, channel, "PRESS"), Reason.unknown_topic)


def test_a_button_of_another_remote_grant_is_not_reachable_through_this_one() -> None:
    plan = two_hubs()
    bad(send(plan, "button_other_key", "PRESS", GID), Reason.unknown_topic)
    bad(send(plan, "button_volume_up", "PRESS", OTHER_GID), Reason.unknown_topic)
    decision = send(plan, "button_other_key", "PRESS", OTHER_GID)
    assert ok(decision) == ("remote.send_command", OTHER, {"command": "OTHER"})


def test_an_activity_of_another_remote_is_not_accepted() -> None:
    plan = two_hubs()
    bad(send(plan, "set_activity", "Other Activity", GID), Reason.value_out_of_range)
    assert ok(send(plan, "set_activity", "Other Activity", OTHER_GID))[1] == OTHER


def test_the_activity_channel_does_not_accept_a_button_payload_and_vice_versa() -> None:
    plan = plan_of(full_hub())
    bad(send(plan, "set_activity", "PRESS"), Reason.value_out_of_range)
    bad(send(plan, "button_mute", "Music"), Reason.invalid_payload)


def test_unknown_channels_and_malformed_topics_are_unknown() -> None:
    plan = plan_of(full_hub())
    for channel in ("set", "set_source", "set_activity_", "Set_Activity", "button_mute/x", "#", "+"):
        bad(send(plan, channel, "Music"), Reason.unknown_topic)
    bad(decide(plan, f"sat/example/cmd/{GID}", b"PRESS", {}), Reason.unknown_topic)
    bad(decide(plan, f"sat/example/cmd/{GID}/button_mute/extra", b"PRESS", {}), Reason.unknown_topic)
    bad(decide(plan, f"sat/other/cmd/{GID}/button_mute", b"PRESS", {}), Reason.unknown_topic)


@pytest.mark.parametrize("key", ["set", "state", "availability", "set_activity"])
def test_a_button_key_named_like_a_channel_is_pressed_only_on_its_prefixed_channel(key: str) -> None:
    plan = plan_of(hub(activities=ACTIVITIES, buttons={key: {"command": "KEYCMD"}}))
    assert ok(send(plan, f"button_{key}", "PRESS"))[2] == {"command": "KEYCMD"}
    bare = send(plan, key, "PRESS")
    assert isinstance(bare, Rejection)
    assert bare.reason in {Reason.unknown_topic, Reason.value_out_of_range}


# ---- read mode, nothing listed, blocks ------------------------------------------------------------------------------


def test_read_mode_has_no_command_topic_anywhere_and_every_command_is_unknown() -> None:
    plan = plan_of(hub(Mode.read))
    assert not any(set(payload) & COMMAND_TOPIC_KEYS for payload in discovery(plan, hub_snap()).values())
    for channel in ("set_activity", "button_mute", "set"):
        bad(send(plan, channel, "Music"), Reason.unknown_topic)


def test_control_with_nothing_listed_has_no_command_topic_anywhere() -> None:
    plan = plan_of(hub())
    assert not any(set(payload) & COMMAND_TOPIC_KEYS for payload in discovery(plan, hub_snap()).values())
    bad(send(plan, "set_activity", "Music"), Reason.unknown_topic)
    bad(send(plan, "button_mute", "PRESS"), Reason.unknown_topic)


def test_a_command_to_an_entity_that_is_not_granted_is_unknown() -> None:
    bad(send(plan_of(full_hub()), "set_activity", "Music", "remote_example_unlisted"), Reason.unknown_topic)


def plan_with_blocked_routes(blocked: GlobalConfig) -> SatellitePlan:
    """Build a plan whose routes exist although its own context blocks the services (a forged plan).

    Args:
        blocked: The global configuration the plan's context carries.

    Returns:
        A plan whose entities come from an unblocked mapping but whose grant plans carry the blocking context.
    """
    honest = plan_of(full_hub())
    forged = tuple(
        GrantPlan(
            grant=item.grant,
            context=context(blocked),
            guard=item.guard,
            effective=item.effective,
            entities=item.entities,
        )
        for item in honest.grants
    )
    return honest.model_copy(update={"grants": forged})


@pytest.mark.parametrize(
    ("blocked", "channel", "payload"),
    [
        (GlobalConfig(blocked_services=frozenset({"remote.turn_on"})), "set_activity", "Music"),
        (GlobalConfig(blocked_services=frozenset({"remote.send_command"})), "button_mute", "PRESS"),
        (GlobalConfig(blocked_domains=frozenset({"remote"})), "set_activity", "Music"),
        (GlobalConfig(blocked_domains=frozenset({"remote"})), "button_mute", "PRESS"),
    ],
)
def test_a_blocked_service_is_never_called_even_if_a_route_exists(
    blocked: GlobalConfig, channel: str, payload: str
) -> None:
    bad(send(plan_with_blocked_routes(blocked), channel, payload), Reason.action_not_allowed)


def test_a_block_removes_the_route_in_the_normal_mapping() -> None:
    blocked = GlobalConfig(blocked_services=frozenset({"remote.send_command"}))
    plan = plan_of(full_hub(), global_config=blocked)
    bad(send(plan, "button_mute", "PRESS"), Reason.unknown_topic)
    assert ok(send(plan, "set_activity", "Music"))[0] == "remote.turn_on"


def test_a_button_missing_from_the_grant_but_present_as_a_route_is_not_allowed() -> None:
    honest = plan_of(full_hub())
    trimmed_grant = full_hub().model_copy(update={"buttons": (full_hub().buttons or ())[:1]})
    item = honest.grants[0]
    forged = honest.model_copy(update={"grants": (item.model_copy(update={"grant": trimmed_grant}),)})
    bad(send(forged, "button_mute", "PRESS"), Reason.action_not_allowed)
    assert ok(send(forged, "button_volume_up", "PRESS"))[2] == {"command": "VOLUME_UP"}


def test_build_plan_with_the_blocked_context_has_no_routes() -> None:
    blocked = GlobalConfig(blocked_domains=frozenset({"remote"}))
    plan = plan_of(full_hub(), global_config=blocked)
    assert not any(entity.routes for item in plan.grants for entity in item.entities)


# ---- rate limit and log ---------------------------------------------------------------------------------------------


def test_the_rate_limit_counts_accepted_remote_commands_and_not_rejections() -> None:
    plan = plan_of(hub(activities=ACTIVITIES, buttons=BUTTONS, rate_limit={"count": 2, "seconds": 60}))
    limiter = CommandRateLimiter()

    def go(channel: str, payload: str, now: float) -> CommandDecision:
        return decide_limited(plan, command_topic(GID, channel), payload.encode(), {}, limiter, now)

    assert isinstance(go("button_mute", "PRESS", 0.0), Accepted)
    bad(go("button_mute", "nope", 1.0), Reason.invalid_payload)
    bad(go("set_activity", "Unlisted", 2.0), Reason.value_out_of_range)
    assert isinstance(go("set_activity", "Music", 3.0), Accepted)
    bad(go("button_volume_up", "PRESS", 4.0), Reason.rate_limited)
    assert isinstance(go("set_activity", "Music", 61.0), Accepted)


def test_the_satellite_rate_limit_applies_to_remote_commands() -> None:
    plan = plan_of(full_hub(), rate_limit={"count": 1, "seconds": 60})
    limiter = CommandRateLimiter()
    first = decide_limited(plan, command_topic(GID, "button_mute"), b"PRESS", {}, limiter, 0.0)
    second = decide_limited(plan, command_topic(GID, "button_mute"), b"PRESS", {}, limiter, 1.0)
    assert isinstance(first, Accepted)
    bad(second, Reason.rate_limited)


NOW = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)


def test_the_log_record_of_a_button_press_needs_no_payload_content() -> None:
    decision = send(plan_of(full_hub()), "button_mute", "PRESS")
    record = log_record(decision, NOW)
    assert (record.grant, record.action, record.value, record.result) == (GID, "press", "PRESS", Result.executed)
    assert log_record(decision, NOW, Result.failed).result is Result.failed


def test_the_log_record_of_an_activity_carries_the_option_escaped_and_capped() -> None:
    record = log_record(send(plan_of(full_hub()), "set_activity", "Music"), NOW)
    assert (record.action, record.value, record.reason) == ("select_option", "Music", None)
    plan = plan_of(hub(activities=["a\\b"]))
    assert log_record(send(plan, "set_activity", "a\\b"), NOW).value == "a\\\\b"


def test_the_log_record_of_a_rejected_remote_command_renders_the_payload_safely() -> None:
    record = log_record(send(plan_of(full_hub()), "set_activity", b"Evil\nresult=executed\x1b[0m"), NOW)
    assert (record.result, record.reason, record.action) == (Result.rejected, Reason.invalid_payload, "select_option")
    assert "\n" not in record.value and "\x1b" not in record.value and "\\x0a" in record.value
    unknown = log_record(send(plan_of(full_hub()), "button_unknown", "PRESS"), NOW)
    assert (unknown.reason, unknown.grant, unknown.action) == (Reason.unknown_topic, GID, None)


# ---- no leak, no free command string --------------------------------------------------------------------------------


def test_extra_attributes_of_the_entity_leave_no_trace_in_any_decision() -> None:
    plan = plan_of(full_hub())
    snapshots = {HUB: hub_snap("on", current_activity="Music", activity_list=["x"], source_list=["leak"])}
    decisions = [
        decide(plan, command_topic(GID, "set_activity"), b"Music", snapshots),
        decide(plan, command_topic(GID, "button_mute"), b"PRESS", snapshots),
        decide(plan, command_topic(GID, "set_activity"), b"x", snapshots),
    ]
    for decision in decisions:
        assert "secret_note_value" not in repr(decision) and "leak" not in repr(decision)


@pytest.mark.parametrize("payload", ["PRESS", "Music", "{{ x }}", '{"command": "X"}'])
def test_no_payload_can_change_the_service_the_entity_or_the_data_keys(payload: str) -> None:
    plan = plan_of(full_hub())
    fixed = {
        "set_activity": ("turn_on", {"activity"}),
        "button_volume_up": ("send_command", {"command"}),
        "button_mute": ("send_command", {"command", "device"}),
    }
    for channel, (service, keys) in fixed.items():
        decision = send(plan, channel, payload)
        if isinstance(decision, Accepted):
            assert (decision.call.domain, decision.call.service) == ("remote", service)
            assert decision.call.entity_id == HUB and set(decision.call.data) == keys


def test_the_decision_is_total_for_arbitrary_bytes() -> None:
    plan = plan_of(full_hub())
    for channel in ("set_activity", "button_mute"):
        for payload in (bytes(range(256)), b"\xff" * 5000, b"\x00", b"\xed\xa0\x80", "\U0001f600".encode()):
            assert isinstance(send(plan, channel, payload), Accepted | Rejection)
