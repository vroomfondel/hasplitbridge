"""Tests of the pure core of ``check`` (US-011, US-017)."""

import json
from pathlib import Path

import pytest

from hasplitbridge.check import SEVERITIES
from hasplitbridge.check import Finding
from hasplitbridge.check import FindingCode
from hasplitbridge.check import Severity
from hasplitbridge.check import check_config
from hasplitbridge.check import check_grant
from hasplitbridge.check import exit_code
from hasplitbridge.check import render_json
from hasplitbridge.check import render_report
from hasplitbridge.grants import BridgeConfig
from hasplitbridge.grants import Broker
from hasplitbridge.grants import EntityGrant
from hasplitbridge.grants import GlobalConfig
from hasplitbridge.grants import Grant
from hasplitbridge.grants import Mode
from hasplitbridge.grants import SatelliteConfig
from hasplitbridge.hamodel import EntitySnapshot
from hasplitbridge.policy import GuardReason
from tests.mapping_fixtures import RawJson
from tests.mapping_fixtures import button
from tests.mapping_fixtures import grant
from tests.mapping_fixtures import snap

BLOCKING = GlobalConfig(blocked_services=frozenset({"light.turn_off"}))
"""A global configuration that silently removes the default action ``turn_off`` of lights."""


def run(
    entity_grant: EntityGrant,
    snapshot: EntitySnapshot | None,
    guard: GuardReason | None = None,
    global_config: GlobalConfig | None = None,
) -> tuple[Finding, ...]:
    """Check one grant.

    Args:
        entity_grant: The grant.
        snapshot: The entity state.
        guard: The guard classification.
        global_config: The global configuration.

    Returns:
        The findings.
    """
    return check_grant("example", entity_grant, global_config or GlobalConfig(), snapshot, guard)


def codes(findings: tuple[Finding, ...]) -> list[FindingCode]:
    """List the codes of findings.

    Args:
        findings: The findings.

    Returns:
        The codes in order.
    """
    return [f.code for f in findings]


def test_every_code_has_a_severity() -> None:
    """Every finding code has a severity, and the problems are the ones that must fail.

    Raises:
        AssertionError: If a code has no severity.
    """
    assert set(SEVERITIES) == set(FindingCode)
    notices = {c for c, s in SEVERITIES.items() if s is Severity.notice}
    assert notices == {
        FindingCode.entity_unavailable,
        FindingCode.list_not_reported,
        FindingCode.guarded_controllable,
        FindingCode.guarded_display_only,
        FindingCode.blocked_action_dropped,
    }


# ---- existence ------------------------------------------------------------------------------------------------------


def test_missing_entity_is_a_problem() -> None:
    found = run(grant("light.example_ceiling"), None)
    assert codes(found) == [FindingCode.entity_missing]
    assert found[0].severity is Severity.problem
    assert found[0].entity == "light.example_ceiling"
    assert found[0].grant == "light_example_ceiling"


def test_existing_entity_has_no_finding() -> None:
    assert run(grant("light.example_ceiling"), snap("light.example_ceiling", "on")) == ()


def test_unavailable_entity_is_a_notice() -> None:
    found = run(grant("light.example_ceiling"), snap("light.example_ceiling", "unavailable"))
    assert codes(found) == [FindingCode.entity_unavailable]
    assert found[0].severity is Severity.notice


# ---- sources and activities -----------------------------------------------------------------------------------------


def tv(sources: list[str]) -> EntityGrant:
    """Build a media player grant with sources.

    Args:
        sources: The allowed sources.

    Returns:
        The grant.
    """
    return grant("media_player.example_tv", parts=["power", "source"], sources=sources)


def test_source_not_offered() -> None:
    state = snap("media_player.example_tv", "on", source_list=["HDMI 1", "HDMI 2"])
    found = run(tv(["HDMI 1", "HDMI 3"]), state)
    assert codes(found) == [FindingCode.source_not_offered]
    assert "HDMI 3" in found[0].message and "HDMI 1'" not in found[0].message


def test_sources_all_offered() -> None:
    state = snap("media_player.example_tv", "on", source_list=["HDMI 1", "HDMI 2"])
    assert run(tv(["HDMI 2"]), state) == ()


def test_missing_source_list_is_a_notice() -> None:
    found = run(tv(["HDMI 1"]), snap("media_player.example_tv", "off"))
    assert codes(found) == [FindingCode.list_not_reported]
    assert found[0].severity is Severity.notice


def remote(activities: list[str]) -> EntityGrant:
    """Build a remote grant with activities.

    Args:
        activities: The allowed activities.

    Returns:
        The grant.
    """
    return grant("remote.example_hub", activities=activities)


def test_activity_not_offered() -> None:
    state = snap("remote.example_hub", "on", activity_list=["Watch TV", "Music"])
    found = run(remote(["Watch TV", "Gaming"]), state)
    assert codes(found) == [FindingCode.activity_not_offered]
    assert "Gaming" in found[0].message


def test_activities_all_offered() -> None:
    state = snap("remote.example_hub", "on", activity_list=["Watch TV", "Music"])
    assert run(remote(["Music"]), state) == ()


def test_remote_without_activity_list_cannot_be_verified() -> None:
    found = run(remote(["Music"]), snap("remote.example_hub", "on"))
    assert codes(found) == [FindingCode.list_not_reported]
    assert found[0].severity is Severity.notice


# ---- choices --------------------------------------------------------------------------------------------------------


def test_select_option_not_offered_and_offered() -> None:
    g = grant("select.example_mode", options=["eco", "boost"])
    assert codes(run(g, snap("select.example_mode", "eco", options=["eco", "comfort"]))) == [
        FindingCode.option_not_offered
    ]
    assert run(g, snap("select.example_mode", "eco", options=["eco", "boost"])) == ()


def test_climate_fan_and_preset_modes() -> None:
    g = grant(
        "climate.example_room",
        actions=["set_fan_mode", "set_preset_mode"],
        fan_modes=["low", "turbo"],
        preset_modes=["eco", "away"],
    )
    bad = snap("climate.example_room", "heat", fan_modes=["low", "high"], preset_modes=["eco", "comfort"])
    assert codes(run(g, bad)) == [FindingCode.fan_mode_not_offered, FindingCode.preset_mode_not_offered]
    good = snap("climate.example_room", "heat", fan_modes=["low", "turbo"], preset_modes=["eco", "away"])
    assert run(g, good) == ()


def test_empty_choice_list_is_a_problem_when_available_and_a_notice_when_unavailable() -> None:
    g = grant("select.example_mode", options=["eco"])
    available = run(g, snap("select.example_mode", "eco"))
    assert codes(available) == [FindingCode.option_not_offered]
    unavailable = run(g, snap("select.example_mode", "unavailable"))
    assert codes(unavailable) == [FindingCode.entity_unavailable, FindingCode.list_not_reported]


# ---- limits ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("entity", "key", "attributes", "bounds", "expected"),
    [
        ("number.example_level", "value", {"min": 0, "max": 100}, [10, 50], None),
        ("number.example_level", "value", {"min": 0, "max": 100}, [50, 150], FindingCode.limit_exceeds_entity),
        ("number.example_level", "value", {"min": 0, "max": 100}, [-5, 50], FindingCode.limit_exceeds_entity),
        ("number.example_level", "value", {"min": 0, "max": 100}, [200, 300], FindingCode.limit_disjoint),
        ("number.example_level", "value", {"min": 0}, [-1, 5], FindingCode.limit_exceeds_entity),
        ("number.example_level", "value", {}, [-1, 5], None),
        ("climate.example_room", "temperature", {"min_temp": 16, "max_temp": 28}, [18, 23], None),
        (
            "climate.example_room",
            "temperature",
            {"min_temp": 16, "max_temp": 28},
            [10, 23],
            FindingCode.limit_exceeds_entity,
        ),
        ("climate.example_room", "temperature", {"min_temp": 16, "max_temp": 28}, [30, 35], FindingCode.limit_disjoint),
        (
            "light.example_ceiling",
            "color_temp_kelvin",
            {"min_color_temp_kelvin": 2000, "max_color_temp_kelvin": 6500},
            [2500, 4000],
            None,
        ),
        (
            "light.example_ceiling",
            "color_temp_kelvin",
            {"min_color_temp_kelvin": 2000, "max_color_temp_kelvin": 6500},
            [1500, 4000],
            FindingCode.limit_exceeds_entity,
        ),
        (
            "light.example_ceiling",
            "color_temp_kelvin",
            {"min_color_temp_kelvin": 2000, "max_color_temp_kelvin": 6500},
            [7000, 9000],
            FindingCode.limit_disjoint,
        ),
    ],
)
def test_limits_against_entity_range(
    entity: str, key: str, attributes: dict[str, RawJson], bounds: list[int], expected: FindingCode | None
) -> None:
    action = {"value": "set_value", "temperature": "set_temperature", "color_temp_kelvin": "color_temp"}[key]
    g = grant(entity, actions=[action], limits={key: bounds})
    state_name = "on" if entity.startswith("light") else "20"
    found = run(g, snap(entity, state_name, **attributes))
    assert codes(found) == ([] if expected is None else [expected])
    if expected is not None:
        assert found[0].severity is Severity.problem


# ---- unsupported actions --------------------------------------------------------------------------------------------


def test_cover_position_needs_the_feature_bit() -> None:
    g = grant("cover.example_blind", actions=["set_position", "set_tilt_position"])
    found = run(g, snap("cover.example_blind", "open", supported_features=15))
    assert codes(found) == [FindingCode.action_unsupported]
    assert "set_tilt_position" in found[0].message
    assert run(g, snap("cover.example_blind", "open", supported_features=4 | 128 | 15)) == ()


def test_cover_without_reported_features_is_not_judged() -> None:
    g = grant("cover.example_blind", actions=["set_position"])
    assert run(g, snap("cover.example_blind", "open")) == ()


def test_light_color_modes_against_actions() -> None:
    g = grant("light.example_ceiling", actions=["brightness", "color", "color_temp"])
    onoff = run(g, snap("light.example_ceiling", "on", supported_color_modes=["onoff"]))
    assert codes(onoff) == [FindingCode.action_unsupported] * 3
    ct = run(g, snap("light.example_ceiling", "on", supported_color_modes=["color_temp"]))
    assert len(ct) == 1 and "colour mode" in ct[0].message
    full = run(g, snap("light.example_ceiling", "on", supported_color_modes=["color_temp", "xy"]))
    assert full == ()


def test_light_without_color_mode_data_is_not_judged() -> None:
    g = grant("light.example_ceiling", actions=["color"])
    assert run(g, snap("light.example_ceiling", "on")) == ()


def test_unavailable_entity_gets_no_action_judgement() -> None:
    g = grant("cover.example_blind", actions=["set_position"])
    found = run(g, snap("cover.example_blind", "unavailable", supported_features=0))
    assert codes(found) == [FindingCode.entity_unavailable]


# ---- guarded entities (US-017) --------------------------------------------------------------------------------------


def test_guarded_lock_with_actions_is_pointed_out() -> None:
    g = grant("lock.example_door", actions=["lock"])
    found = run(g, snap("lock.example_door", "locked"), GuardReason.lock_domain)
    assert codes(found) == [FindingCode.guarded_controllable]
    assert "lock_domain" in found[0].message and "actions lock" in found[0].message
    assert found[0].severity is Severity.notice


def test_label_on_switch_with_list_names_only_the_listed_actions() -> None:
    g = grant("switch.example_relay", actions=["turn_on"])
    found = run(g, snap("switch.example_relay", "off"), GuardReason.label_on_device)
    assert codes(found) == [FindingCode.guarded_controllable]
    assert "label_on_device" in found[0].message and "actions turn_on" in found[0].message
    assert "turn_off" not in found[0].message


def test_guarded_without_actions_list_is_display_only() -> None:
    g = grant("switch.example_relay")
    found = run(g, snap("switch.example_relay", "off"), GuardReason.label_on_entity)
    assert codes(found) == [FindingCode.guarded_display_only]
    assert "label_on_entity" in found[0].message and "display-only" in found[0].message


def test_gate_cover_without_list_is_display_only() -> None:
    found = run(grant("cover.example_gate"), snap("cover.example_gate", "closed"), GuardReason.cover_device_class)
    assert codes(found) == [FindingCode.guarded_display_only]


def test_guarded_read_mode_and_unguarded_control_have_no_guard_finding() -> None:
    read = grant("lock.example_door", Mode.read)
    assert run(read, snap("lock.example_door", "locked"), GuardReason.lock_domain) == ()
    assert run(grant("switch.example_relay"), snap("switch.example_relay", "off"), None) == ()


def test_guarded_media_player_with_controllable_parts_is_pointed_out() -> None:
    g = grant("media_player.example_tv", parts=["power"])
    found = run(g, snap("media_player.example_tv", "on"), GuardReason.label_on_entity)
    assert codes(found) == [FindingCode.guarded_controllable]
    assert "parts power" in found[0].message


def test_guarded_remote_is_pointed_out() -> None:
    g = grant("remote.example_hub", activities=["Music"])
    found = run(g, snap("remote.example_hub", "on", activity_list=["Music"]), GuardReason.label_on_device)
    assert codes(found) == [FindingCode.guarded_controllable]
    assert "1 activities" in found[0].message


# ---- blocks ---------------------------------------------------------------------------------------------------------


def test_default_action_dropped_by_a_global_block_is_a_notice() -> None:
    found = run(grant("light.example_ceiling"), snap("light.example_ceiling", "on"), None, BLOCKING)
    assert codes(found) == [FindingCode.blocked_action_dropped]
    assert "turn_off" in found[0].message and "turn_on" not in found[0].message


def test_no_dropped_finding_without_block_or_for_guarded_default() -> None:
    assert run(grant("light.example_ceiling"), snap("light.example_ceiling", "on")) == ()
    guarded = run(
        grant("switch.example_relay"), snap("switch.example_relay", "on"), GuardReason.label_on_entity, BLOCKING
    )
    assert codes(guarded) == [FindingCode.guarded_display_only]


# ---- whole configuration, ordering, exit code, output ---------------------------------------------------------------


def config(*satellites: tuple[str, tuple[Grant, ...]]) -> BridgeConfig:
    """Build a configuration without files.

    Args:
        *satellites: Pairs of satellite name and grants.

    Returns:
        The configuration.
    """
    return BridgeConfig(
        global_config=GlobalConfig(),
        satellites=tuple(
            SatelliteConfig(
                path=Path(f"{name}.yaml"),
                satellite=name,
                broker=Broker(host="broker.example.com", port=1883),
                grants=grants,
            )
            for name, grants in satellites
        ),
    )


def test_check_config_sorts_and_skips_free_buttons() -> None:
    cfg = config(
        ("zeta", (grant("light.example_b"), button())),
        ("alpha", (grant("light.example_z"), grant("light.example_a", actions=["turn_on"]))),
    )
    found = check_config(cfg, {"light.example_a": snap("light.example_a", "unavailable")}, {})
    assert [(f.satellite, f.entity, f.code) for f in found] == [
        ("alpha", "light.example_a", FindingCode.entity_unavailable),
        ("alpha", "light.example_z", FindingCode.entity_missing),
        ("zeta", "light.example_b", FindingCode.entity_missing),
    ]


def test_exit_code_mapping() -> None:
    problem = run(grant("light.example_ceiling"), None)
    notice = run(grant("light.example_ceiling"), snap("light.example_ceiling", "unavailable"))
    assert exit_code((), False) == 0 and exit_code((), True) == 0
    assert exit_code(notice, False) == 0
    assert exit_code(notice, True) == 1
    assert exit_code(problem, False) == 1
    assert exit_code(problem + notice, False) == 1


def test_report_is_grouped_and_has_a_summary() -> None:
    cfg = config(("beta", (grant("light.example_x"),)), ("alpha", (grant("light.example_y"),)), ("clean", ()))
    found = check_config(cfg, {"light.example_y": snap("light.example_y", "unavailable")}, {})
    text = render_report(found, ["beta", "alpha", "clean"])
    lines = text.splitlines()
    assert lines[0] == "satellite alpha: 0 problems, 1 notice"
    assert lines[1].startswith("  notice  entity_unavailable")
    assert lines[2] == "satellite beta: 1 problem, 0 notices"
    assert "problem entity_missing" in lines[3]
    assert lines[4] == "satellite clean: ok"
    assert lines[-1] == "summary: 1 problem, 1 notice in 3 satellites"


def test_json_report() -> None:
    cfg = config(("alpha", (grant("light.example_x"),)))
    document = json.loads(render_json(check_config(cfg, {}, {}), ["alpha"]))
    assert document["summary"] == {"problems": 1, "notices": 0}
    assert document["findings"][0]["code"] == "entity_missing"
    assert document["satellites"] == ["alpha"]


def test_untrusted_strings_are_escaped_in_messages() -> None:
    g = grant("select.example_mode", options=["bad\nline"])
    found = run(g, snap("select.example_mode", "eco", options=["eco"]))
    assert "\n" not in found[0].message and "\\x0a" in found[0].message
