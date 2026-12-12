"""Tests of the Universal Media Player package generator (US-013, FR-14)."""

from pathlib import Path

import pytest
import yaml

from hasplitbridge.grants import GlobalConfig
from hasplitbridge.grants import Mode
from hasplitbridge.mapping import SatellitePlan
from hasplitbridge.satellite_yaml import media_player_entry
from hasplitbridge.satellite_yaml import render_package
from hasplitbridge.satellite_yaml import render_packages
from tests.mapping_fixtures import RawJson
from tests.mapping_fixtures import grant
from tests.mapping_fixtures import plan_of

DATA = Path(__file__).parent / "data" / "satellite_yaml"
TV = "media_player.example_tv"
ALL_PARTS = ["power", "playback", "volume", "mute", "source", "title", "state"]
SOURCES = ["HDMI 1", "HDMI 2"]


def tv(parts: list[str], mode: Mode = Mode.control, entity: str = TV, **fields: RawJson) -> SatellitePlan:
    """Build a plan with one media player grant.

    Args:
        parts: The chosen parts.
        mode: The mode.
        entity: The entity id.
        **fields: Further grant keys; ``sources`` is set when ``source`` is chosen.

    Returns:
        The plan.
    """
    body: dict[str, RawJson] = dict(fields)
    if "source" in parts:
        body.setdefault("sources", SOURCES)
    return plan_of(grant(entity, mode, parts=parts, **body))


def parsed(text: str) -> dict[str, list[dict[str, RawJson]]]:
    """Parse a generated package back.

    Args:
        text: The package text.

    Returns:
        The YAML document.
    """
    document: dict[str, list[dict[str, RawJson]]] = yaml.safe_load(text)
    return document


def players(text: str) -> list[dict[str, RawJson]]:
    """Return the universal players of a package.

    Args:
        text: The package text.

    Returns:
        The list below ``media_player``.
    """
    return parsed(text)["media_player"]


def commands(player: dict[str, RawJson]) -> dict[str, RawJson]:
    """Return the commands of a player entry.

    Args:
        player: A universal player entry.

    Returns:
        The commands.
    """
    value = player["commands"]
    assert isinstance(value, dict)
    return value


def attributes(player: dict[str, RawJson]) -> dict[str, RawJson]:
    """Return the attributes of a player entry.

    Args:
        player: A universal player entry.

    Returns:
        The attributes.
    """
    value = player["attributes"]
    assert isinstance(value, dict)
    return value


# ---- expected files -------------------------------------------------------------------------------------------------


def expected(name: str) -> str:
    """Read an expected output file.

    Args:
        name: The file name below ``tests/data/satellite_yaml``.

    Returns:
        The text.
    """
    return (DATA / name).read_text(encoding="utf-8")


def test_example_media_player_matches_the_expected_file() -> None:
    plan = tv(["power", "playback", "volume", "source", "title"])
    assert render_package(plan) == expected("example_tv.yaml")


def test_all_parts_matches_the_expected_file() -> None:
    plan = tv(ALL_PARTS, name="Example TV", limits={"volume_level": [0, 0.6]})
    assert render_package(plan) == expected("all_parts.yaml")


def test_only_volume_matches_the_expected_file() -> None:
    assert render_package(tv(["volume"])) == expected("only_volume.yaml")


def test_read_mode_matches_the_expected_file() -> None:
    assert render_package(plan_of(grant(TV, Mode.read, parts=["title", "state"]))) == expected("read_mode.yaml")


def test_two_players_match_the_expected_file() -> None:
    plan = plan_of(
        grant(TV, parts=["power", "volume"], name="Example TV"),
        grant("media_player.example_radio", parts=["power", "playback", "mute"], device="Example Radio"),
    )
    assert render_package(plan) == expected("two_players.yaml")


def test_no_media_player_matches_the_expected_file() -> None:
    plan = plan_of(grant("light.example_ceiling"))
    assert render_package(plan) == expected("empty.yaml")
    assert yaml.safe_load(render_package(plan)) == {}


def test_expected_files_are_valid_yaml() -> None:
    for path in DATA.glob("*.yaml"):
        assert yaml.safe_load(path.read_text(encoding="utf-8")) is not None


# ---- content --------------------------------------------------------------------------------------------------------


def test_output_is_byte_stable_without_timestamps() -> None:
    first = render_package(tv(ALL_PARTS))
    assert first == render_package(tv(ALL_PARTS))
    assert first.endswith("\n")
    assert not any(char.isdigit() for char in first.split("media_player:")[0].replace("_2", ""))


def test_all_parts_are_mapped() -> None:
    (player,) = players(render_package(tv(ALL_PARTS)))
    assert player["platform"] == "universal"
    assert player["unique_id"] == "hasplitbridge_example_media_player_example_tv"
    assert attributes(player) == {
        "state": "sensor.example_tv_state",
        "volume_level": "number.example_tv_volume",
        "is_volume_muted": "switch.example_tv_mute",
        "source": "select.example_tv_source",
        "source_list": "select.example_tv_source|options",
        "media_title": "sensor.example_tv_title",
    }
    assert set(commands(player)) == {
        "turn_on",
        "turn_off",
        "volume_set",
        "volume_mute",
        "select_source",
        "media_play",
        "media_pause",
        "media_stop",
        "media_next_track",
        "media_previous_track",
    }
    assert commands(player)["volume_set"] == {
        "action": "number.set_value",
        "target": {"entity_id": "number.example_tv_volume"},
        "data": {"value": "{{ volume_level }}"},
    }
    assert commands(player)["select_source"] == {
        "action": "select.select_option",
        "target": {"entity_id": "select.example_tv_source"},
        "data": {"option": "{{ source }}"},
    }
    assert commands(player)["media_next_track"] == {
        "action": "button.press",
        "target": {"entity_id": "button.example_tv_next"},
    }
    assert commands(player)["turn_on"] == {
        "action": "switch.turn_on",
        "target": {"entity_id": "switch.example_tv_power"},
    }


def test_mute_command_chooses_on_or_off_by_the_variable() -> None:
    (player,) = players(render_package(tv(["mute"])))
    assert commands(player)["volume_mute"] == [
        {
            "choose": [
                {
                    "conditions": [{"condition": "template", "value_template": "{{ is_volume_muted }}"}],
                    "sequence": [{"action": "switch.turn_on", "target": {"entity_id": "switch.example_tv_mute"}}],
                }
            ],
            "default": [{"action": "switch.turn_off", "target": {"entity_id": "switch.example_tv_mute"}}],
        }
    ]


def test_state_comes_from_the_state_sensor_else_from_the_power_switch() -> None:
    assert attributes(players(render_package(tv(["power", "state"])))[0])["state"] == "sensor.example_tv_state"
    assert attributes(players(render_package(tv(["power"])))[0])["state"] == "switch.example_tv_power"
    assert "state" not in attributes(players(render_package(tv(["volume"])))[0])


@pytest.mark.parametrize("part", ["power", "playback", "volume", "mute", "source", "title", "state"])
def test_a_part_that_is_not_chosen_leaves_no_trace(part: str) -> None:
    others = [item for item in ALL_PARTS if item != part]
    text = render_package(tv(others))
    for entity in {
        "power": ["switch.example_tv_power"],
        "playback": [f"button.example_tv_{name}" for name in ("play", "pause", "stop", "next", "previous")],
        "volume": ["number.example_tv_volume"],
        "mute": ["switch.example_tv_mute"],
        "source": ["select.example_tv_source"],
        "title": ["sensor.example_tv_title"],
        "state": ["sensor.example_tv_state"],
    }[part]:
        assert entity not in text


def test_only_satellite_entity_ids_are_referenced() -> None:
    plan = tv(ALL_PARTS)
    text = render_package(plan)
    ids = {entity.default_entity_id for entity in plan.grants[0].entities}
    assert f"entity_id: {TV}" not in text
    for line in text.splitlines():
        if "entity_id:" in line:
            assert line.split("entity_id:")[1].strip() in ids


def test_ids_come_from_the_mapping() -> None:
    plan = tv(["volume"])
    (entity,) = plan.grants[0].entities
    assert attributes(players(render_package(plan))[0])["volume_level"] == entity.default_entity_id


def test_header_explains_placement_and_id_suffixes_and_has_no_secrets() -> None:
    text = render_package(tv(["power"]))
    assert "packages" in text
    assert "_2" in text
    assert text.startswith("# Generated by hasplitbridge")
    for forbidden in ("password", "token", "broker", "host", "sat/example"):
        assert forbidden not in text.lower().replace("homeassistant", "")


def test_read_mode_gets_no_universal_player() -> None:
    plan = plan_of(grant(TV, Mode.read, parts=["title", "state"]))
    assert media_player_entry(plan.grants[0]) is None
    assert yaml.safe_load(render_package(plan)) == {}


def test_blocked_part_is_not_referenced() -> None:
    plan = plan_of(
        grant(TV, parts=["power", "volume"]),
        global_config=GlobalConfig(blocked_services=frozenset({"media_player.volume_set"})),
    )
    (player,) = players(render_package(plan))
    assert "volume_set" not in commands(player)
    assert "volume_level" not in attributes(player)


def test_other_domains_are_not_included() -> None:
    plan = plan_of(grant("light.example_ceiling"), grant(TV, parts=["power"]))
    assert len(players(render_package(plan))) == 1


def test_two_players_have_different_ids_and_unique_ids() -> None:
    plan = plan_of(grant(TV, parts=["power"]), grant("media_player.example_radio", parts=["power"]))
    first, second = players(render_package(plan))
    assert first["unique_id"] != second["unique_id"]
    assert commands(first)["turn_on"] != commands(second)["turn_on"]


# ---- quoting --------------------------------------------------------------------------------------------------------


NASTY_NAMES = [
    "a: b",
    "# not a comment",
    'it\'s "quoted"',
    "{{ states('lock.example_door') }}",
    "{% if true %}x{% endif %}",
    "- dash",
    "!include secrets.yaml",
    "!secret x",
    "&anchor *alias",
    "yes",
    "null",
    "123",
    "0x1F",
    "[a, b]",
    "{a: b}",
    "'",
    '"',
    "ä ö ü ß",
    "trailing space ",
    "50% off | pipe > fold",
    "key: [x]: y",
    "@at `tick",
]


def test_player_without_name_uses_the_object_id_so_the_entity_id_matches_the_main_instance() -> None:
    (player,) = players(render_package(tv(["power"])))
    assert player["name"] == "example_tv"


@pytest.mark.parametrize("name", NASTY_NAMES)
def test_names_are_quoted_and_round_trip(name: str) -> None:
    plan = tv(["power"], name=name.strip() or "x")
    (player,) = players(render_package(plan))
    assert player["name"] == name.strip()
    assert set(player) == {"platform", "name", "unique_id", "attributes", "commands"}


def test_names_with_newlines_cannot_break_the_document() -> None:
    plan = tv(["power"], name="line one\nline two: {{ x }}\n- injected: true")
    text = render_package(plan)
    document = parsed(text)
    assert list(document) == ["media_player"]
    (player,) = document["media_player"]
    assert set(player) == {"platform", "name", "unique_id", "attributes", "commands"}
    assert "\n- injected" not in text


def test_sources_never_reach_the_package() -> None:
    plan = tv(["source"], sources=["x: {{ y }}", "# z"])
    text = render_package(plan)
    assert "{{ y }}" not in text
    assert "# z" not in text


def test_grant_strings_cannot_add_keys_or_templates_to_commands() -> None:
    plan = tv(ALL_PARTS, name="{{ evil }}", device="{{ worse }}")
    (player,) = players(render_package(plan))
    rendered = yaml.safe_dump(commands(player))
    assert "evil" not in rendered
    assert "worse" not in rendered


# ---- several satellites ---------------------------------------------------------------------------------------------


def test_render_packages_by_satellite() -> None:
    plan = tv(["power"])
    result = render_packages([plan])
    assert list(result) == ["example"]
    assert result["example"] == render_package(plan)
    with pytest.raises(ValueError, match="twice"):
        render_packages([plan, plan])
