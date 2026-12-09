"""Tests of the pure core of ``suggest`` (US-015)."""

from pathlib import Path

import pytest
import yaml

from hasplitbridge.grants import EntityGrant
from hasplitbridge.grants import GlobalConfig
from hasplitbridge.grants import Mode
from hasplitbridge.grants import load_satellite
from hasplitbridge.suggest import AreaLookupError
from hasplitbridge.suggest import Suggestion
from hasplitbridge.suggest import SuggestionKind
from hasplitbridge.suggest import has_unknown
from hasplitbridge.suggest import render_suggestions
from hasplitbridge.suggest import resolve_area
from hasplitbridge.suggest import suggest
from tests.mapping_fixtures import snap

STATES = {
    "light.example_ceiling": snap("light.example_ceiling", "on", friendly_name="Example Ceiling"),
    "sensor.example_temperature": snap("sensor.example_temperature", "21"),
    "media_player.example_tv": snap("media_player.example_tv", "off", friendly_name="Example TV"),
    "automation.example_rule": snap("automation.example_rule", "on"),
}
"""Invented states of the main instance."""

HEADER = "satellite: example\nbroker: {host: broker.example.com, port: 1883}\ngrants:\n"
"""Satellite file text up to the ``grants:`` key."""


def kinds(items: tuple[Suggestion, ...]) -> dict[str, SuggestionKind]:
    """Map entity ids to their suggestion kind.

    Args:
        items: The suggestions.

    Returns:
        The kinds.
    """
    return {item.entity_id: item.kind for item in items}


def test_entry_for_a_supported_entity_and_friendly_name_as_comment() -> None:
    text = render_suggestions(suggest(["light.example_ceiling"], [], STATES), GlobalConfig())
    assert "- entity: light.example_ceiling  # Example Ceiling\n  mode: read\n" in text


def test_no_control_actions_limits_or_name_key() -> None:
    items = suggest(list(STATES), [], STATES)
    text = render_suggestions(items, GlobalConfig())
    for forbidden in ("control", "actions", "limits", "name:", "parts"):
        assert forbidden not in text.replace("add control deliberately", "")


def test_round_trip_through_the_loader(tmp_path: Path) -> None:
    items = suggest(["media_player.example_tv", "sensor.example_temperature", "automation.example_rule"], [], STATES)
    fragment = render_suggestions(items, GlobalConfig())
    path = tmp_path / "example.yaml"
    path.write_text(HEADER + fragment, encoding="utf-8")
    loaded = load_satellite(path)
    assert [g.entity for g in loaded.grants if isinstance(g, EntityGrant)] == [
        "media_player.example_tv",
        "sensor.example_temperature",
    ]
    assert all(isinstance(g, EntityGrant) and g.mode is Mode.read for g in loaded.grants)


def test_fragment_is_a_yaml_list_without_other_keys() -> None:
    fragment = render_suggestions(suggest(["light.example_ceiling"], [], STATES), GlobalConfig())
    assert yaml.safe_load(fragment) == [{"entity": "light.example_ceiling", "mode": "read"}]


def test_unsupported_domain_is_a_comment() -> None:
    items = suggest(["automation.example_rule"], [], STATES)
    assert kinds(items) == {"automation.example_rule": SuggestionKind.unsupported_domain}
    text = render_suggestions(items, GlobalConfig())
    assert "# skipped automation.example_rule: unsupported domain 'automation'" in text
    assert "- entity" not in text and not has_unknown(items)


def test_unknown_explicit_entity_is_a_comment_and_flagged() -> None:
    items = suggest(["light.example_missing", "not an id\nx"], [], STATES)
    assert has_unknown(items)
    text = render_suggestions(items, GlobalConfig())
    assert "# UNKNOWN light.example_missing: no such entity" in text
    assert "# UNKNOWN not an id\\x0ax: not a valid entity id" in text
    assert "- entity" not in text


def test_area_entity_without_state_is_noted_but_not_unknown() -> None:
    items = suggest([], ["light.example_disabled"], STATES)
    assert kinds(items) == {"light.example_disabled": SuggestionKind.no_state}
    assert not has_unknown(items)


def test_already_granted_is_skipped_with_a_comment() -> None:
    items = suggest(["light.example_ceiling", "sensor.example_temperature"], [], STATES, {"light.example_ceiling"})
    text = render_suggestions(items, GlobalConfig(), "example")
    assert "# skipped light.example_ceiling: already granted in satellite 'example'" in text
    assert "- entity: sensor.example_temperature" in text and "- entity: light.example_ceiling" not in text


def test_sorted_and_deduplicated() -> None:
    items = suggest(["sensor.example_temperature", "light.example_ceiling"], ["light.example_ceiling"], STATES)
    assert [i.entity_id for i in items] == ["light.example_ceiling", "sensor.example_temperature"]
    swapped = suggest(["light.example_ceiling", "sensor.example_temperature"], [], STATES)
    assert render_suggestions(items, GlobalConfig()) == render_suggestions(swapped, GlobalConfig())


def test_blocked_domain_still_gets_a_read_entry_with_a_note() -> None:
    items = suggest(["light.example_ceiling"], [], STATES)
    text = render_suggestions(items, GlobalConfig(blocked_domains=frozenset({"light"})))
    assert "domain blocked globally, control impossible" in text and "mode: read" in text


@pytest.mark.parametrize(
    "name",
    [
        "Living # Room",
        "Key: value",
        "Say \"hi\" and 'bye'",
        "{{ states('x') }}",
        "line1\nline2: injected\n- entity: lock.example_door",
        "carriage\rreturn",
        "separator next\u0085line",
        "tab\tchar",
        "back\\slash",
    ],
)
def test_friendly_name_cannot_break_out_of_the_comment(name: str, tmp_path: Path) -> None:
    states = {"light.example_ceiling": snap("light.example_ceiling", "on", friendly_name=name)}
    fragment = render_suggestions(suggest(["light.example_ceiling"], [], states), GlobalConfig())
    assert len(fragment.splitlines()) == 3
    assert yaml.safe_load(fragment) == [{"entity": "light.example_ceiling", "mode": "read"}]
    path = tmp_path / "example.yaml"
    path.write_text(HEADER + fragment, encoding="utf-8")
    assert [g.entity for g in load_satellite(path).grants if isinstance(g, EntityGrant)] == ["light.example_ceiling"]


def test_very_long_friendly_name_is_capped() -> None:
    states = {"light.example_ceiling": snap("light.example_ceiling", "on", friendly_name="x" * 5000)}
    fragment = render_suggestions(suggest(["light.example_ceiling"], [], states), GlobalConfig())
    assert len(fragment) < 500


# ---- area resolution ------------------------------------------------------------------------------------------------

AREAS = {"area_1": "Example Room", "area_2": "Other Room"}
ENTITY_AREAS: dict[str, str | None] = {
    "light.example_ceiling": "area_1",
    "sensor.example_temperature": "area_1",
    "light.example_other": "area_2",
    "light.example_none": None,
}


def test_area_by_name_case_insensitive_and_by_id() -> None:
    expected = ("light.example_ceiling", "sensor.example_temperature")
    assert resolve_area("example room", ENTITY_AREAS, AREAS) == expected
    assert resolve_area("area_1", ENTITY_AREAS, AREAS) == expected


def test_unknown_area() -> None:
    with pytest.raises(AreaLookupError, match="no area 'Nowhere'"):
        resolve_area("Nowhere", ENTITY_AREAS, AREAS)


def test_ambiguous_area_name() -> None:
    with pytest.raises(AreaLookupError, match="ambiguous"):
        resolve_area("example room", ENTITY_AREAS, {"a": "Example Room", "b": "EXAMPLE ROOM"})


def test_area_with_no_entities_is_empty() -> None:
    assert resolve_area("Other Room", {}, AREAS) == ()
