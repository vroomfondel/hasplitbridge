"""Tests of the decomposed media player mapping: entities, discovery, state per part (US-007, US-009, FR-12)."""

import json

import pytest

from hasplitbridge.grants import PART_SERVICES
from hasplitbridge.grants import GlobalConfig
from hasplitbridge.grants import Mode
from hasplitbridge.hamodel import EntitySnapshot
from hasplitbridge.mapping import BEHAVIOURS
from hasplitbridge.mapping import SatellitePlan
from hasplitbridge.mapping import entity_discovery
from hasplitbridge.mapping import grant_state_messages
from hasplitbridge.mapping_media import BUTTON_SERVICES
from hasplitbridge.mapping_media import MUTE_SERVICE
from hasplitbridge.mapping_media import POWER_SERVICES
from hasplitbridge.mapping_media import SOURCE_SERVICE
from hasplitbridge.mapping_media import VOLUME_SERVICE
from hasplitbridge.mapping_types import COMMAND_TOPIC_KEYS
from hasplitbridge.mapping_types import FORBIDDEN_DISCOVERY_KEYS
from hasplitbridge.mapping_types import StateChannel
from hasplitbridge.mapping_types import canonical_json
from tests.mapping_fixtures import RawJson
from tests.mapping_fixtures import grant
from tests.mapping_fixtures import plan_of
from tests.mapping_fixtures import snap
from tests.mapping_fixtures import state_topic

TV = "media_player.example_tv"
GID = "media_player_example_tv"
ALL_PARTS = ["power", "playback", "volume", "mute", "source", "title", "state"]
SOURCES = ["HDMI 1", "HDMI 2"]
SECRET = "secret_note_value"
LEAKS: dict[str, RawJson] = {
    "secret_note": SECRET,
    "entity_picture": "/api/media_player_proxy/secret_picture",
    "media_content_id": SECRET,
    "app_name": SECRET,
}
PLAYING = snap(
    TV,
    "playing",
    friendly_name="Example TV",
    volume_level=0.35,
    is_volume_muted=False,
    source="HDMI 2",
    source_list=["HDMI 1", "HDMI 2", "HDMI 3"],
    media_title="Example Show",
    **LEAKS,
)
DEVICE_ID = f"hasplitbridge_example_{GID}"


def tv_plan(parts: list[str] | None = None, mode: Mode = Mode.control, **fields: RawJson) -> SatellitePlan:
    """Build a plan with one media player grant.

    Args:
        parts: The chosen parts, all by default.
        mode: The mode.
        **fields: Further grant keys; ``sources`` is set when the part ``source`` is chosen.

    Returns:
        The plan.
    """
    chosen = ALL_PARTS if parts is None else parts
    body: dict[str, RawJson] = dict(fields)
    if "source" in chosen:
        body.setdefault("sources", SOURCES)
    return plan_of(grant(TV, mode, parts=chosen, **body))


def expected(
    suffix: str, name: str, component: str, device: str = TV, channel: str | None = None, **extra: RawJson
) -> dict[str, RawJson]:
    """Build the expected discovery payload of one part.

    Args:
        suffix: The entity suffix.
        name: The expected entity name (the part label).
        component: The MQTT platform.
        device: The expected device name.
        channel: The state channel, None for an entity without a state topic.
        **extra: Further expected keys (command topic, limits, options).

    Returns:
        The payload.
    """
    payload: dict[str, RawJson] = {
        "name": name,
        "unique_id": f"hasplitbridge_example_{GID}_{suffix}",
        "default_entity_id": f"{component}.example_tv_{suffix}",
        "device": {"identifiers": [DEVICE_ID], "manufacturer": "hasplitbridge", "name": device},
        "origin": {"name": "hasplitbridge", "sw_version": "0.0.1"},
        "availability": [{"topic": "sat/example/bridge/status"}, {"topic": state_topic(GID, "availability")}],
        "availability_mode": "all",
    }
    if channel is not None:
        payload["state_topic"] = state_topic(GID, channel)
    payload.update(extra)
    return payload


def cmd(channel: str) -> str:
    """Build the expected command topic.

    Args:
        channel: The channel.

    Returns:
        The topic.
    """
    return f"sat/example/cmd/{GID}/{channel}"


def discovery(plan: SatellitePlan, suffix: str | None, snapshot: EntitySnapshot | None = None) -> dict[str, RawJson]:
    """Build the discovery payload of one entity as a plain dict.

    Args:
        plan: The plan.
        suffix: The entity suffix.
        snapshot: The state, if present.

    Returns:
        The payload, round-tripped through the canonical JSON.
    """
    grant_plan = plan.grants[0]
    entity = next(item for item in grant_plan.entities if item.suffix == suffix)
    parsed: dict[str, RawJson] = json.loads(canonical_json(entity_discovery(grant_plan, entity, snapshot)))
    return parsed


def states(plan: SatellitePlan, snapshot: EntitySnapshot | None) -> list[tuple[str, str]]:
    """Build the state messages as (topic suffix, payload) pairs.

    Args:
        plan: The plan.
        snapshot: The state of the media player, None if absent.

    Returns:
        The pairs, topic shortened to ``<channel>``.
    """
    prefix = f"sat/example/state/{GID}/"
    return [
        (message.topic.removeprefix(prefix), message.payload)
        for message in plan.state_messages({} if snapshot is None else {TV: snapshot})
    ]


# ---- entities and identifiers ---------------------------------------------------------------------------------------


def test_all_parts_make_eleven_entities_with_the_suffix_scheme() -> None:
    entities = tv_plan().grants[0].entities
    assert [(e.suffix, e.component.value, e.default_entity_id) for e in entities] == [
        ("power", "switch", "switch.example_tv_power"),
        ("play", "button", "button.example_tv_play"),
        ("pause", "button", "button.example_tv_pause"),
        ("stop", "button", "button.example_tv_stop"),
        ("next", "button", "button.example_tv_next"),
        ("previous", "button", "button.example_tv_previous"),
        ("volume", "number", "number.example_tv_volume"),
        ("mute", "switch", "switch.example_tv_mute"),
        ("source", "select", "select.example_tv_source"),
        ("title", "sensor", "sensor.example_tv_title"),
        ("state", "sensor", "sensor.example_tv_state"),
    ]
    for entity in entities:
        assert entity.unique_id == entity.object_id == f"hasplitbridge_example_{GID}_{entity.suffix}"
        assert entity.discovery_topic == (
            f"sat/example/discovery/{entity.component.value}/hasplitbridge_example_{GID}_{entity.suffix}/config"
        )


def test_command_channels_are_distinct_per_part() -> None:
    channels = [route.channel.value for e in tv_plan().grants[0].entities for route in e.routes]
    assert channels == [
        "set_power",
        "play",
        "pause",
        "stop",
        "next",
        "previous",
        "set_volume",
        "set_mute",
        "set_source",
    ]


@pytest.mark.parametrize(
    ("parts", "suffixes"),
    [
        (["power"], ["power"]),
        (["playback"], ["play", "pause", "stop", "next", "previous"]),
        (["volume"], ["volume"]),
        (["mute"], ["mute"]),
        (["source"], ["source"]),
        (["title"], ["title"]),
        (["state"], ["state"]),
        (["power", "title"], ["power", "title"]),
    ],
)
def test_only_chosen_parts_exist(parts: list[str], suffixes: list[str]) -> None:
    plan = tv_plan(parts)
    assert [e.suffix for e in plan.grants[0].entities] == suffixes
    assert len(plan.expected_discovery_topics) == len(suffixes)
    assert plan.main_entity_ids == {TV}
    assert {topic.split("/")[-2] for topic in plan.expected_discovery_topics} == {
        f"hasplitbridge_example_{GID}_{suffix}" for suffix in suffixes
    }


def test_unchosen_part_has_no_state_and_no_route() -> None:
    plan = tv_plan(["power"])
    topics = {message.topic for message in plan.state_messages({TV: PLAYING})}
    assert topics == {state_topic(GID, "power"), state_topic(GID, "availability")}
    assert plan.resolve_command(cmd("set_volume")) is None
    assert plan.resolve_command(cmd("play")) is None
    assert plan.resolve_command(cmd("set_power")) is not None
    assert plan.expected_state_topics == {state_topic(GID, "power"), state_topic(GID, "availability")}


def test_expected_state_topics_cover_every_published_topic() -> None:
    plan = tv_plan()
    published = {message.topic for message in plan.state_messages({TV: PLAYING})}
    assert published <= plan.expected_state_topics
    assert state_topic(GID, "availability") in plan.expected_state_topics


def test_device_name_rules_and_identifier_from_grant_id() -> None:
    assert discovery(tv_plan(["power"], device="Living Room"), "power")["device"] == {
        "identifiers": [DEVICE_ID],
        "manufacturer": "hasplitbridge",
        "name": "Living Room",
    }
    assert discovery(tv_plan(["power"], name="Lounge"), "power")["device"] == {
        "identifiers": [DEVICE_ID],
        "manufacturer": "hasplitbridge",
        "name": "Lounge",
    }
    friendly = discovery(tv_plan(["power"]), "power", PLAYING)["device"]
    assert friendly == {"identifiers": [DEVICE_ID], "manufacturer": "hasplitbridge", "name": "Example TV"}
    assert discovery(tv_plan(["power"]), "power")["device"] == {
        "identifiers": [DEVICE_ID],
        "manufacturer": "hasplitbridge",
        "name": TV,
    }
    both = tv_plan(["power"], device="Living Room", name="Lounge")
    assert discovery(both, "power")["device"] == {
        "identifiers": [DEVICE_ID],
        "manufacturer": "hasplitbridge",
        "name": "Living Room",
    }


def test_two_players_with_the_same_device_name_do_not_merge() -> None:
    first = plan_of(grant(TV, parts=["power"], device="Living Room"))
    second = plan_of(grant("media_player.example_radio", parts=["power"], device="Living Room"))
    assert discovery(first, "power")["device"] != discovery(second, "power")["device"]


def test_standard_domains_keep_the_default_device() -> None:
    plan = plan_of(grant("light.example_ceiling"))
    assert discovery(plan, None)["device"] == {
        "identifiers": ["hasplitbridge_example_bridge_example"],
        "manufacturer": "hasplitbridge",
        "name": "Bridge example",
    }


# ---- discovery: exact payloads --------------------------------------------------------------------------------------


def test_discovery_power_switch() -> None:
    assert discovery(tv_plan(), "power") == expected(
        "power", "Power", "switch", channel="power", command_topic=cmd("set_power")
    )


@pytest.mark.parametrize("suffix", ["play", "pause", "stop", "next", "previous"])
def test_discovery_playback_buttons(suffix: str) -> None:
    assert discovery(tv_plan(), suffix) == expected(suffix, suffix.capitalize(), "button", command_topic=cmd(suffix))


def test_discovery_volume_number_without_limit_uses_zero_to_one() -> None:
    assert discovery(tv_plan(), "volume") == expected(
        "volume", "Volume", "number", channel="volume", command_topic=cmd("set_volume"), min=0, max=1, step=0.01
    )


def test_discovery_volume_number_with_grant_limit() -> None:
    plan = tv_plan(limits={"volume_level": [0.1, 0.6]})
    assert discovery(plan, "volume") == expected(
        "volume", "Volume", "number", channel="volume", command_topic=cmd("set_volume"), min=0.1, max=0.6, step=0.01
    )
    with_state = discovery(plan, "volume", PLAYING)
    assert (with_state["min"], with_state["max"], with_state["step"]) == (0.1, 0.6, 0.01)


def test_discovery_mute_switch() -> None:
    assert discovery(tv_plan(), "mute") == expected(
        "mute", "Mute", "switch", channel="mute", command_topic=cmd("set_mute")
    )


def test_discovery_source_select_without_snapshot_is_the_grant_list() -> None:
    assert discovery(tv_plan(), "source") == expected(
        "source", "Source", "select", channel="source", command_topic=cmd("set_source"), options=SOURCES
    )


def test_discovery_source_select_is_the_intersection_in_grant_order() -> None:
    plan = tv_plan(sources=["HDMI 3", "HDMI 1", "Tuner"])
    options = discovery(plan, "source", PLAYING)["options"]
    assert options == ["HDMI 3", "HDMI 1"]
    reordered = snap(TV, "on", source_list=["HDMI 1", "HDMI 3"])
    assert discovery(plan, "source", reordered)["options"] == ["HDMI 3", "HDMI 1"]
    assert discovery(plan, "source", snap(TV, "off"))["options"] == []


def test_discovery_title_and_state_sensors() -> None:
    assert discovery(tv_plan(), "title") == expected("title", "Title", "sensor", channel="title")
    assert discovery(tv_plan(), "state") == expected("state", "State", "sensor", channel="state")


def test_discovery_has_no_forbidden_keys_and_display_parts_have_no_command_topic() -> None:
    plan = tv_plan()
    for item in plan.grants[0].entities:
        payload = discovery(plan, item.suffix or "", PLAYING)
        assert not FORBIDDEN_DISCOVERY_KEYS & payload.keys()
        has_command = bool(COMMAND_TOPIC_KEYS & payload.keys())
        assert has_command is bool(item.routes)
        assert "json_attributes_topic" not in payload


def test_entity_name_is_the_part_label_not_the_grant_name() -> None:
    plan = tv_plan(name="Lounge TV")
    names = [discovery(plan, item.suffix or "")["name"] for item in plan.grants[0].entities]
    assert names == ["Power", "Play", "Pause", "Stop", "Next", "Previous", "Volume", "Mute", "Source", "Title", "State"]


# ---- states ---------------------------------------------------------------------------------------------------------


def test_states_of_every_part() -> None:
    assert states(tv_plan(), PLAYING) == [
        ("power", "ON"),
        ("volume", "0.35"),
        ("mute", "OFF"),
        ("source", "HDMI 2"),
        ("title", "Example Show"),
        ("state", "playing"),
        ("availability", "online"),
    ]


@pytest.mark.parametrize(
    ("state", "payload"),
    [("off", "OFF"), ("standby", "OFF"), ("on", "ON"), ("idle", "ON"), ("paused", "ON"), ("unknown", "None")],
)
def test_power_state(state: str, payload: str) -> None:
    assert states(tv_plan(["power"]), snap(TV, state))[0] == ("power", payload)


def test_muted_state() -> None:
    assert states(tv_plan(["mute"]), snap(TV, "on", is_volume_muted=True))[0] == ("mute", "ON")


def test_volume_state_inside_and_outside_the_limit() -> None:
    plan = tv_plan(["volume"], limits={"volume_level": [0, 0.6]})
    assert states(plan, snap(TV, "on", volume_level=0.6))[0] == ("volume", "0.6")
    assert states(plan, snap(TV, "on", volume_level=0))[0] == ("volume", "0")
    assert states(plan, snap(TV, "on", volume_level=0.61))[0] == ("volume", "None")
    assert states(plan, snap(TV, "on", volume_level=1))[0] == ("volume", "None")


def test_source_state_not_offered_is_reset() -> None:
    plan = tv_plan(["source"])
    assert states(plan, snap(TV, "on", source="HDMI 3", source_list=["HDMI 1", "HDMI 3"]))[0] == ("source", "None")
    assert states(plan, snap(TV, "on", source="HDMI 1", source_list=["HDMI 1"]))[0] == ("source", "HDMI 1")
    assert states(plan, snap(TV, "on", source="HDMI 1"))[0] == ("source", "None")


def test_unknown_state_and_missing_attributes_reset() -> None:
    assert states(tv_plan(), snap(TV, "unknown")) == [
        ("power", "None"),
        ("volume", "None"),
        ("mute", "None"),
        ("source", "None"),
        ("title", "unknown"),
        ("state", "unknown"),
        ("availability", "online"),
    ]


@pytest.mark.parametrize(
    "garbage",
    [None, "loud", True, [0.5], {"a": 1}, -0.5, 1.5, 1e400, "0.5"],
)
def test_volume_garbage_resets(garbage: RawJson) -> None:
    assert states(tv_plan(["volume"]), snap(TV, "on", volume_level=garbage))[0] == ("volume", "None")


@pytest.mark.parametrize("garbage", [None, "ON", 1, 0, "true", [True]])
def test_mute_garbage_resets(garbage: RawJson) -> None:
    assert states(tv_plan(["mute"]), snap(TV, "on", is_volume_muted=garbage))[0] == ("mute", "None")


@pytest.mark.parametrize("garbage", [None, 5, True, [], {"a": 1}, ""])
def test_source_and_title_garbage_reset(garbage: RawJson) -> None:
    plan = tv_plan(["source", "title"])
    result = states(plan, snap(TV, "on", source=garbage, source_list=garbage, media_title=garbage))
    assert result[:2] == [("source", "None"), ("title", "unknown")]


def test_long_title_and_state_are_capped() -> None:
    result = states(tv_plan(["title", "state"]), snap(TV, "on", media_title="x" * 400))
    assert result[0] == ("title", "x" * 255)


def test_no_attribute_leaks_into_any_message() -> None:
    plan = tv_plan()
    messages = [*plan.discovery_messages({TV: PLAYING}), *plan.state_messages({TV: PLAYING})]
    for message in messages:
        assert SECRET not in message.payload
        assert "secret_picture" not in message.payload
        assert "entity_picture" not in message.payload


def test_absent_entity_is_offline_with_minimal_discovery() -> None:
    plan = tv_plan()
    assert states(plan, None) == [("availability", "offline")]
    assert len(plan.discovery_messages({})) == 11
    assert discovery(plan, "volume")["max"] == 1


def test_unavailable_entity_is_offline_without_state() -> None:
    assert states(tv_plan(), snap(TV, "unavailable", volume_level=0.2)) == [("availability", "offline")]


def test_snapshot_of_another_entity_is_rejected() -> None:
    with pytest.raises(ValueError, match="another entity"):
        grant_state_messages(tv_plan().grants[0], snap("media_player.example_other", "on"))


# ---- read mode ------------------------------------------------------------------------------------------------------


def test_read_mode_without_parts_is_the_state_sensor_only() -> None:
    plan = plan_of(grant(TV, Mode.read))
    assert [e.suffix for e in plan.grants[0].entities] == ["state"]
    assert plan.grants[0].entities[0].routes == ()


def test_read_mode_has_no_command_topic_anywhere() -> None:
    plan = plan_of(grant(TV, Mode.read, parts=["title", "state"]))
    assert [e.suffix for e in plan.grants[0].entities] == ["title", "state"]
    for message in plan.discovery_messages({TV: PLAYING}):
        assert not COMMAND_TOPIC_KEYS & json.loads(message.payload).keys()
    assert plan.resolve_command(cmd("set_power")) is None
    assert plan.resolve_command(cmd("play")) is None


def test_read_mode_state_sensor_publishes_the_state() -> None:
    plan = plan_of(grant(TV, Mode.read, parts=["title", "state"]))
    assert states(plan, PLAYING) == [("title", "Example Show"), ("state", "playing"), ("availability", "online")]


# ---- global blocks (FR-12) ------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("blocked", "gone"),
    [
        ("media_player.volume_set", {"set_volume": "volume"}),
        ("media_player.volume_mute", {"set_mute": "mute"}),
        ("media_player.select_source", {"set_source": "source"}),
        ("media_player.media_stop", {"play": "play", "pause": "pause", "stop": "stop", "next": "next"}),
        ("media_player.turn_off", {"set_power": "power"}),
    ],
)
def test_blocked_service_removes_the_part_and_every_route(blocked: str, gone: dict[str, str]) -> None:
    plan = plan_of(
        grant(TV, parts=ALL_PARTS, sources=SOURCES), global_config=GlobalConfig(blocked_services=frozenset({blocked}))
    )
    suffixes = {e.suffix for e in plan.grants[0].entities}
    assert not set(gone.values()) & suffixes
    assert {"title", "state"} <= suffixes
    for channel in gone:
        assert plan.resolve_command(cmd(channel)) is None


def test_blocked_domain_leaves_display_parts_only() -> None:
    plan = plan_of(
        grant(TV, parts=ALL_PARTS, sources=SOURCES),
        global_config=GlobalConfig(blocked_domains=frozenset({"media_player"})),
    )
    assert [e.suffix for e in plan.grants[0].entities] == ["title", "state"]
    assert all(not e.routes for e in plan.grants[0].entities)


def test_service_tables_are_a_subset_of_the_fixed_part_services() -> None:
    used = {*POWER_SERVICES.values(), *BUTTON_SERVICES.values(), VOLUME_SERVICE, MUTE_SERVICE, SOURCE_SERVICE}
    allowed = {service for services in PART_SERVICES.values() for service in services}
    assert used == allowed


# ---- framework behaviour for media grants ---------------------------------------------------------------------------


def test_states_channels_are_declared_for_cleanup() -> None:
    plan = tv_plan()
    for entity in plan.grants[0].entities:
        declared = BEHAVIOURS[entity.kind].channels(plan.grants[0], entity)
        for message in BEHAVIOURS[entity.kind].states(plan.grants[0], entity, PLAYING):
            assert StateChannel(message.topic.rsplit("/", 1)[1]) in declared


def test_discovery_messages_are_stable() -> None:
    assert tv_plan().discovery_messages({TV: PLAYING}) == tv_plan().discovery_messages({TV: PLAYING})


# ---- hamodel accessors ----------------------------------------------------------------------------------------------


def test_snapshot_accessors_read_valid_values() -> None:
    assert PLAYING.volume_level == 0.35
    assert PLAYING.is_volume_muted is False
    assert PLAYING.source == "HDMI 2"
    assert PLAYING.source_list == ("HDMI 1", "HDMI 2", "HDMI 3")
    assert PLAYING.media_title == "Example Show"


@pytest.mark.parametrize("garbage", [None, "x", True, False, [], {}, float("nan"), -0.01, 1.01, 1e308 * 10, [0.5]])
def test_snapshot_volume_level_never_raises(garbage: RawJson) -> None:
    assert snap(TV, "on", volume_level=garbage).volume_level is None


@pytest.mark.parametrize("garbage", [None, 1, 0, "true", "on", [], {}, [True]])
def test_snapshot_is_volume_muted_accepts_booleans_only(garbage: RawJson) -> None:
    assert snap(TV, "on", is_volume_muted=garbage).is_volume_muted is None


@pytest.mark.parametrize("garbage", [None, 1, True, "", [], {}, ["a"]])
def test_snapshot_text_accessors_never_raise(garbage: RawJson) -> None:
    result = snap(TV, "on", source=garbage, media_title=garbage)
    assert result.source is None
    assert result.media_title is None


@pytest.mark.parametrize("garbage", [None, "HDMI 1", 5, True, {}, [1, None, "", ["x"], {"a": 1}]])
def test_snapshot_source_list_drops_garbage(garbage: RawJson) -> None:
    assert snap(TV, "on", source_list=garbage).source_list == ()


def test_snapshot_source_list_keeps_valid_unique_entries_only() -> None:
    assert snap(TV, "on", source_list=["HDMI 1", 3, "HDMI 1", "", "HDMI 2"]).source_list == ("HDMI 1", "HDMI 2")
