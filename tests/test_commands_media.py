"""Tests of the media player command decision: every part, every rejection, injection attempts (US-007, US-014)."""

from datetime import UTC
from datetime import datetime

import pytest

from hasplitbridge.commands import Accepted
from hasplitbridge.commands import RejectionReason
from hasplitbridge.commands import Result
from hasplitbridge.commands import decide
from hasplitbridge.commands import decide_limited
from hasplitbridge.commands import log_record
from hasplitbridge.commands_media import MediaCommandError
from hasplitbridge.commands_media import MediaFailure
from hasplitbridge.commands_media import media_command
from hasplitbridge.grants import GlobalConfig
from hasplitbridge.grants import Mode
from hasplitbridge.hamodel import EntitySnapshot
from hasplitbridge.mapping import SatellitePlan
from hasplitbridge.mapping_types import CommandChannel
from hasplitbridge.ratelimit import CommandRateLimiter
from tests.mapping_fixtures import RawJson
from tests.mapping_fixtures import command_topic
from tests.mapping_fixtures import grant
from tests.mapping_fixtures import plan_of
from tests.mapping_fixtures import snap
from tests.test_commands import ok

TV = "media_player.example_tv"
GID = "media_player_example_tv"
ALL_PARTS = ["power", "playback", "volume", "mute", "source", "title", "state"]
SOURCES = ["HDMI 1", "HDMI 2"]
Reason = RejectionReason
TV_SNAP = snap(TV, "playing", source_list=["HDMI 1", "HDMI 2", "HDMI 3"], volume_level=0.2)


def tv_plan(parts: list[str] | None = None, **fields: RawJson) -> SatellitePlan:
    """Build a plan with one media player grant in control mode.

    Args:
        parts: The chosen parts, all by default.
        **fields: Further grant keys; ``sources`` defaults to two sources when ``source`` is chosen.

    Returns:
        The plan.
    """
    chosen = ALL_PARTS if parts is None else parts
    body: dict[str, RawJson] = dict(fields)
    if "source" in chosen:
        body.setdefault("sources", SOURCES)
    return plan_of(grant(TV, Mode.control, parts=chosen, **body))


def send(
    plan: SatellitePlan, channel: str, payload: bytes | str, snapshot: EntitySnapshot | None = TV_SNAP
) -> Accepted | Reason:
    """Decide a command and return the accepted command or the rejection reason.

    Args:
        plan: The plan.
        channel: The command channel.
        payload: The payload.
        snapshot: The state of the media player, None if absent.

    Returns:
        The accepted decision, or the reason of the rejection.
    """
    raw = payload.encode() if isinstance(payload, str) else payload
    decision = decide(plan, command_topic(GID, channel), raw, {} if snapshot is None else {TV: snapshot})
    return decision if isinstance(decision, Accepted) else decision.reason


def accepted(
    plan: SatellitePlan, channel: str, payload: bytes | str, snapshot: EntitySnapshot | None = TV_SNAP
) -> tuple[str, str | None, dict[str, RawJson]]:
    """Decide a command that must be accepted.

    Args:
        plan: The plan.
        channel: The command channel.
        payload: The payload.
        snapshot: The state of the media player.

    Returns:
        ``domain.service``, the target and the data.
    """
    raw = payload.encode() if isinstance(payload, str) else payload
    return ok(decide(plan, command_topic(GID, channel), raw, {} if snapshot is None else {TV: snapshot}))


# ---- accepted commands ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("payload", "service"), [("ON", "media_player.turn_on"), ("OFF", "media_player.turn_off")])
def test_power(payload: str, service: str) -> None:
    assert accepted(tv_plan(), "set_power", payload) == (service, TV, {})


@pytest.mark.parametrize(
    ("channel", "service"),
    [
        ("play", "media_player.media_play"),
        ("pause", "media_player.media_pause"),
        ("stop", "media_player.media_stop"),
        ("next", "media_player.media_next_track"),
        ("previous", "media_player.media_previous_track"),
    ],
)
def test_playback_buttons(channel: str, service: str) -> None:
    assert accepted(tv_plan(), channel, "PRESS") == (service, TV, {})


@pytest.mark.parametrize(
    ("payload", "level"), [("0", 0.0), ("0.35", 0.35), ("1", 1.0), ("1.0", 1.0), ("0.5", 0.5), ("-0", 0.0)]
)
def test_volume_without_limit_accepts_zero_to_one(payload: str, level: float) -> None:
    assert accepted(tv_plan(), "set_volume", payload) == ("media_player.volume_set", TV, {"volume_level": level})


def test_volume_limit_is_inclusive_on_both_sides() -> None:
    plan = tv_plan(limits={"volume_level": [0.1, 0.6]})
    assert accepted(plan, "set_volume", "0.1")[2] == {"volume_level": 0.1}
    assert accepted(plan, "set_volume", "0.6")[2] == {"volume_level": 0.6}
    assert accepted(plan, "set_volume", "0.35")[2] == {"volume_level": 0.35}


def test_volume_data_is_a_float_and_never_clamped() -> None:
    decision = decide(tv_plan(), command_topic(GID, "set_volume"), b"1", {})
    assert isinstance(decision, Accepted)
    assert decision.call.data == {"volume_level": 1.0}
    assert isinstance(decision.call.data["volume_level"], float)


@pytest.mark.parametrize(("payload", "muted"), [("ON", True), ("OFF", False)])
def test_mute(payload: str, muted: bool) -> None:
    assert accepted(tv_plan(), "set_mute", payload) == ("media_player.volume_mute", TV, {"is_volume_muted": muted})


def test_source_exact_match_in_both_lists() -> None:
    assert accepted(tv_plan(), "set_source", "HDMI 2") == ("media_player.select_source", TV, {"source": "HDMI 2"})


def test_source_without_snapshot_uses_the_grant_list() -> None:
    assert accepted(tv_plan(), "set_source", "HDMI 1", None)[2] == {"source": "HDMI 1"}


def test_accepted_command_log_record_and_value() -> None:
    decision = decide(tv_plan(), command_topic(GID, "set_volume"), b"0.35", {})
    record = log_record(decision, datetime(2026, 1, 1, tzinfo=UTC))
    assert (record.satellite, record.grant, record.value, record.result) == ("example", GID, "0.35", Result.executed)


# ---- rejections -----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("channel", ["set_power", "play", "set_volume", "set_mute", "set_source", "set", "set_mode"])
def test_part_not_granted_is_unknown_topic(channel: str) -> None:
    plan = tv_plan(["title"])
    assert send(plan, channel, "ON") is Reason.unknown_topic
    assert send(plan, channel, "PRESS") is Reason.unknown_topic


def test_each_part_alone_leaves_the_others_unknown() -> None:
    only_volume = tv_plan(["volume"])
    for channel in ("set_power", "play", "pause", "stop", "next", "previous", "set_mute", "set_source"):
        assert send(only_volume, channel, "ON") is Reason.unknown_topic
    only_power = tv_plan(["power"])
    assert send(only_power, "set_volume", "0.5") is Reason.unknown_topic


def test_read_mode_has_no_command_route() -> None:
    plan = plan_of(grant(TV, Mode.read, parts=["title", "state"]))
    for channel in CommandChannel:
        assert send(plan, channel.value, "ON") is Reason.unknown_topic
        assert send(plan, channel.value, "PRESS") is Reason.unknown_topic


def test_unknown_grant_and_foreign_topics() -> None:
    plan = tv_plan()
    for topic in (
        command_topic("media_player_example_other", "set_power"),
        f"sat/example/state/{GID}/power",
        f"sat/other/cmd/{GID}/set_power",
        f"sat/example/cmd/{GID}/set_power/extra",
    ):
        decision = decide(plan, topic, b"ON", {})
        assert not isinstance(decision, Accepted)
        assert decision.reason is Reason.unknown_topic


@pytest.mark.parametrize(
    "payload",
    ["on", "On", "ON ", " ON", "ON\n", "1", "true", "TOGGLE", "", '{"state":"ON"}', "{{ 'ON' }}", b"ON\x00", b"\xff"],
)
def test_power_and_mute_reject_everything_but_the_exact_tokens(payload: bytes | str) -> None:
    plan = tv_plan()
    assert send(plan, "set_power", payload) is Reason.invalid_payload
    assert send(plan, "set_mute", payload) is Reason.invalid_payload


@pytest.mark.parametrize(
    "payload",
    ["press", "Press", "PRESS ", "PRESS\n", "ON", "1", "", '{"state":"PRESS"}', "{{ 'PRESS' }}", b"PRESS\x00"],
)
def test_buttons_reject_everything_but_press(payload: bytes | str) -> None:
    for channel in ("play", "pause", "stop", "next", "previous"):
        assert send(tv_plan(), channel, payload) is Reason.invalid_payload


@pytest.mark.parametrize(
    "payload",
    [
        "",
        "abc",
        ".5",
        "+0.5",
        "0.5 ",
        "0.5\n",
        "0,5",
        "1e-1",
        "5e-1",
        "NaN",
        "nan",
        "Infinity",
        "-Infinity",
        "0x1",
        "--1",
    ]
    + ['{"volume_level":0.5}', "{{ 0.5 }}", "[0.5]", "0.5.5", b"\xff", b"0.5\x00"],
)
def test_volume_rejects_non_plain_decimals(payload: bytes | str) -> None:
    assert send(tv_plan(), "set_volume", payload) is Reason.invalid_payload


@pytest.mark.parametrize("payload", ["-0.01", "1.01", "2", "100", "-1", "99999999999999999999"])
def test_volume_outside_zero_to_one_without_limit(payload: str) -> None:
    assert send(tv_plan(), "set_volume", payload) is Reason.value_out_of_range


@pytest.mark.parametrize("payload", ["0.09", "0.0999", "0.6001", "0.61", "1", "0"])
def test_volume_outside_the_grant_limit(payload: str) -> None:
    assert send(tv_plan(limits={"volume_level": [0.1, 0.6]}), "set_volume", payload) is Reason.value_out_of_range


def test_rejected_volume_is_never_clamped() -> None:
    decision = decide(tv_plan(limits={"volume_level": [0, 0.6]}), command_topic(GID, "set_volume"), b"0.7", {})
    assert not isinstance(decision, Accepted)
    assert decision.reason is Reason.value_out_of_range


@pytest.mark.parametrize("payload", ["HDMI 3", "hdmi 1", "HDMI 1 ", " HDMI 1", "HDMI  1", "HDMI", "Tuner"])
def test_source_not_in_the_grant_list(payload: str) -> None:
    assert send(tv_plan(), "set_source", payload) is Reason.value_out_of_range


def test_source_in_grant_but_not_offered_by_the_entity() -> None:
    offered = snap(TV, "on", source_list=["HDMI 2"])
    assert send(tv_plan(), "set_source", "HDMI 1", offered) is Reason.value_out_of_range
    assert isinstance(send(tv_plan(), "set_source", "HDMI 2", offered), Accepted)
    assert send(tv_plan(), "set_source", "HDMI 1", snap(TV, "off")) is Reason.value_out_of_range


@pytest.mark.parametrize(
    "payload", ["", "HDMI 1\x00", "HDMI 1\r", "HDMI 1\n", "HDMI\t1", "x" * 300, b"\xff", b"HDMI 1\xc3"]
)
def test_source_invalid_payloads(payload: bytes | str) -> None:
    assert send(tv_plan(), "set_source", payload) is Reason.invalid_payload


def test_source_payloads_that_look_like_json_or_templates_are_not_options() -> None:
    for payload in ('{"source":"HDMI 1"}', '"HDMI 1"', "{{ 'HDMI 1' }}", "['HDMI 1']"):
        assert send(tv_plan(), "set_source", payload) is Reason.value_out_of_range


def test_command_for_an_absent_entity_is_validated_against_the_grant() -> None:
    assert isinstance(send(tv_plan(), "set_power", "ON", None), Accepted)
    assert send(tv_plan(), "set_volume", "5", None) is Reason.value_out_of_range
    assert send(tv_plan(), "set_source", "HDMI 3", None) is Reason.value_out_of_range


# ---- injection ------------------------------------------------------------------------------------------------------


INJECTIONS: list[str] = [
    '{"service":"homeassistant.restart","entity_id":"all","volume_level":0.5}',
    '{"entity_id":"light.example_ceiling"}',
    "media_player.turn_off",
    "0.5\nmedia_player.turn_off",
    "{{ states('lock.example_door') }}",
    "__import__('os')",
    "0.5; DROP",
    "ON,entity_id=all",
    "light.example_ceiling",
]


@pytest.mark.parametrize("payload", INJECTIONS)
def test_nothing_in_a_payload_changes_service_target_or_data_keys(payload: str) -> None:
    plan = tv_plan()
    for channel in ("set_power", "play", "set_volume", "set_mute", "set_source"):
        decision = decide(plan, command_topic(GID, channel), payload.encode(), {TV: TV_SNAP})
        assert not isinstance(decision, Accepted)


def test_accepted_calls_always_target_the_granted_entity_with_fixed_keys() -> None:
    plan = tv_plan()
    cases = {
        "set_power": "ON",
        "play": "PRESS",
        "set_volume": "0.5",
        "set_mute": "ON",
        "set_source": "HDMI 1",
    }
    keys = {
        "set_power": set(),
        "play": set(),
        "set_volume": {"volume_level"},
        "set_mute": {"is_volume_muted"},
        "set_source": {"source"},
    }
    for channel, payload in cases.items():
        decision = decide(plan, command_topic(GID, channel), payload.encode(), {TV: TV_SNAP})
        assert isinstance(decision, Accepted)
        assert decision.call.entity_id == TV
        assert decision.call.domain == "media_player"
        assert set(decision.call.data) == keys[channel]


# ---- blocks, rate limit, defence in depth ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("channel", "payload", "service"),
    [
        ("set_power", "ON", "media_player.turn_on"),
        ("set_power", "OFF", "media_player.turn_off"),
        ("play", "PRESS", "media_player.media_play"),
        ("set_volume", "0.5", "media_player.volume_set"),
        ("set_mute", "ON", "media_player.volume_mute"),
        ("set_source", "HDMI 1", "media_player.select_source"),
    ],
)
def test_a_blocked_service_is_refused_even_with_a_stale_route(channel: str, payload: str, service: str) -> None:
    plan = tv_plan()
    blocked = GlobalConfig(blocked_services=frozenset({service}))
    grant_plan = plan.grants[0].model_copy(
        update={"context": plan.grants[0].context.model_copy(update={"global_config": blocked})}
    )
    stale = plan.model_copy(update={"grants": (grant_plan,)})
    assert send(stale, channel, payload) is Reason.action_not_allowed


def test_a_blocked_domain_is_refused_even_with_a_stale_route() -> None:
    plan = tv_plan()
    blocked = GlobalConfig(blocked_domains=frozenset({"media_player"}))
    grant_plan = plan.grants[0].model_copy(
        update={"context": plan.grants[0].context.model_copy(update={"global_config": blocked})}
    )
    stale = plan.model_copy(update={"grants": (grant_plan,)})
    for channel in ("set_power", "play", "set_volume", "set_mute", "set_source"):
        assert send(stale, channel, "ON") is Reason.action_not_allowed


def test_media_command_rejects_foreign_plans_and_channels() -> None:
    plan = tv_plan()
    light = plan_of(grant("light.example_ceiling"))
    with pytest.raises(MediaCommandError) as foreign:
        media_command(light.grants[0], CommandChannel.set_power, None, "ON")
    assert foreign.value.reason is MediaFailure.unknown_topic
    with pytest.raises(MediaCommandError) as other:
        media_command(plan.grants[0], CommandChannel.set, None, "ON")
    assert other.value.reason is MediaFailure.unknown_topic


def test_rate_limit_counts_only_accepted_media_commands() -> None:
    plan = plan_of(grant(TV, Mode.control, parts=["power"], rate_limit={"count": 2, "seconds": 60}))
    limiter = CommandRateLimiter()
    topic = command_topic(GID, "set_power")

    def go(payload: bytes, now: float) -> str:
        decision = decide_limited(plan, topic, payload, {}, limiter, now)
        return "ok" if isinstance(decision, Accepted) else decision.reason.value

    assert [go(b"nope", 0.0), go(b"ON", 1.0), go(b"OFF", 2.0), go(b"ON", 3.0), go(b"ON", 61.5)] == [
        "invalid_payload",
        "ok",
        "ok",
        "rate_limited",
        "ok",
    ]
