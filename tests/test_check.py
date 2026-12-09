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
    registry_classes: frozenset[str] = frozenset(),
) -> tuple[Finding, ...]:
    """Check one grant.

    Args:
        entity_grant: The grant.
        snapshot: The entity state.
        guard: The guard classification.
        global_config: The global configuration.
        registry_classes: Device classes of the entity registry entry.

    Returns:
        The findings.
    """
    return check_grant("example", entity_grant, global_config or GlobalConfig(), snapshot, guard, registry_classes)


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
        FindingCode.block_matches_nothing,
        FindingCode.free_button_service_domain,
        FindingCode.free_button_target_unresolved,
        FindingCode.cover_class_unknown,
        FindingCode.cover_position_reaches_end,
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
    found = run(g, snap("cover.example_blind", "open", supported_features=15, device_class="blind"))
    assert codes(found) == [FindingCode.action_unsupported]
    assert "set_tilt_position" in found[0].message
    assert run(g, snap("cover.example_blind", "open", supported_features=4 | 128 | 15, device_class="blind")) == ()


def test_cover_without_reported_features_is_not_judged() -> None:
    g = grant("cover.example_blind", actions=["set_position"])
    assert run(g, snap("cover.example_blind", "open", device_class="blind")) == ()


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


# ---- whole-configuration findings and free buttons (G1, G3, G6) ------------------------------------------------------


def config_with(global_config: GlobalConfig, *satellites: tuple[str, tuple[Grant, ...]]) -> BridgeConfig:
    """Build a configuration with a given global part.

    Args:
        global_config: The global configuration.
        *satellites: Pairs of satellite name and grants.

    Returns:
        The configuration.
    """
    return config(*satellites).model_copy(update={"global_config": global_config})


def test_unknown_guarded_label_is_a_problem_once_per_configuration() -> None:
    cfg = config_with(
        GlobalConfig(guarded_label="gate opner"),
        ("alpha", (grant("light.example_a"),)),
        ("beta", (grant("light.example_b"),)),
    )
    snapshots = {"light.example_a": snap("light.example_a", "on"), "light.example_b": snap("light.example_b", "on")}
    found = check_config(cfg, snapshots, {}, guarded_label_known=False)
    assert [(f.satellite, f.code, f.severity) for f in found] == [
        ("(global)", FindingCode.guarded_label_unknown, Severity.problem)
    ]
    assert found[0].entity == "gate opner" and exit_code(found, False) == 1
    assert check_config(cfg, snapshots, {}, guarded_label_known=True) == ()
    assert check_config(config_with(GlobalConfig(), ("alpha", ())), {}, {}, guarded_label_known=False) == ()


def test_global_findings_appear_in_the_report() -> None:
    cfg = config_with(GlobalConfig(guarded_label="gate opner"), ("alpha", ()))
    text = render_report(check_config(cfg, {}, {}, guarded_label_known=False), ["alpha"])
    lines = text.splitlines()
    assert lines[0] == "global configuration: 1 problem, 0 notices"
    assert "guarded_label_unknown" in lines[1] and "gate opner" in lines[1]
    assert lines[2] == "satellite alpha: ok"


def test_blocks_that_match_nothing_are_notices() -> None:
    blocks = GlobalConfig(
        blocked_domains=frozenset({"lihgt", "media_player", "rest_command"}),
        blocked_services=frozenset({"light.turn_of", "light.turn_on", "cover.close_cover", "other.service"}),
    )
    cfg = config_with(
        blocks,
        ("alpha", (grant("light.example_a"), grant("media_player.example_tv", parts=["power"]), button())),
    )
    found = [f for f in check_config(cfg, {}, {}) if f.code is FindingCode.block_matches_nothing]
    assert [(f.entity, f.severity) for f in found] == [
        ("lihgt", Severity.notice),
        ("cover.close_cover", Severity.notice),
        ("light.turn_of", Severity.notice),
        ("other.service", Severity.notice),
    ]
    assert all(f.satellite == "(global)" and "informational" in f.message for f in found)


def test_blocks_matching_a_free_button_service_or_default_action_are_fine() -> None:
    blocks = GlobalConfig(blocked_domains=frozenset({"rest_command"}), blocked_services=frozenset({"light.turn_off"}))
    cfg = config_with(blocks, ("alpha", (grant("light.example_a"), button())))
    assert [f for f in check_config(cfg, {}, {}) if f.code is FindingCode.block_matches_nothing] == []


def test_free_button_on_a_guarded_entity_is_reported() -> None:
    snaps = {"lock.example_door": snap("lock.example_door", "locked")}
    guards: dict[str, GuardReason | None] = {"lock.example_door": GuardReason.lock_domain}
    cfg = config(("alpha", (button(service="homeassistant.toggle", data={"entity_id": "lock.example_door"}),)))
    found = check_config(cfg, snaps, guards)
    assert [(f.code, f.entity, f.grant) for f in found] == [
        (FindingCode.guarded_controllable, "lock.example_door", "button_example_rest_action")
    ]
    assert "lock_domain" in found[0].message


@pytest.mark.parametrize(
    "data",
    [
        {"entity_id": ["light.example_a", "lock.example_door"]},
        {"entity_id": "light.example_a, LOCK.example_door"},
        {"target": {"entity_id": "lock.example_door"}},
        {"target": {"entity_id": ["lock.example_door"]}, "level": 3},
    ],
)
def test_free_button_target_forms_are_resolved(data: dict[str, RawJson]) -> None:
    snaps = {e: snap(e, "on") for e in ("light.example_a", "lock.example_door")}
    guards: dict[str, GuardReason | None] = {"lock.example_door": GuardReason.lock_domain, "light.example_a": None}
    cfg = config(("alpha", (button(service="homeassistant.toggle", data=data),)))
    found = check_config(cfg, snaps, guards)
    assert [f.entity for f in found] == ["lock.example_door"]


def test_free_button_guarded_by_label_on_an_unsupported_domain_is_found() -> None:
    cfg = config(("alpha", (button(data={"entity_id": "valve.example_main"}),)))
    snaps = {"valve.example_main": snap("valve.example_main", "closed")}
    found = check_config(cfg, snaps, {"valve.example_main": GuardReason.label_on_entity})
    assert [f.code for f in found] == [FindingCode.guarded_controllable]


def test_free_button_with_a_missing_entity_is_a_problem() -> None:
    cfg = config(("alpha", (button(data={"entity_id": "switch.example_gone"}),)))
    found = check_config(cfg, {}, {})
    assert [(f.code, f.severity, f.entity) for f in found] == [
        (FindingCode.entity_missing, Severity.problem, "switch.example_gone")
    ]


@pytest.mark.parametrize("service", ["lock.unlock", "cover.open_cover"])
def test_free_button_with_a_lock_or_cover_service_is_a_notice(service: str) -> None:
    found = check_config(config(("alpha", (button(service=service, data={}),))), {}, {})
    assert [(f.code, f.severity, f.entity) for f in found] == [
        (FindingCode.free_button_service_domain, Severity.notice, service)
    ]


@pytest.mark.parametrize(
    "data",
    [
        {"area_id": "example_area"},
        {"device_id": "abc"},
        {"label_id": "example_label"},
        {"target": {"floor_id": "example_floor"}},
        {"entity_id": "all"},
        {"entity_id": "{{ states.lock }}"},
    ],
)
def test_free_button_targets_that_cannot_be_resolved_are_notices(data: dict[str, RawJson]) -> None:
    found = check_config(config(("alpha", (button(service="homeassistant.turn_off", data=data),))), {}, {})
    assert [(f.code, f.severity) for f in found] == [(FindingCode.free_button_target_unresolved, Severity.notice)]


def test_free_button_without_targets_has_no_finding() -> None:
    assert check_config(config(("alpha", (button(),))), {}, {}) == ()


# ---- covers (G10 and the position notice) -----------------------------------------------------------------------


def test_controllable_cover_without_any_device_class_is_a_notice() -> None:
    g = grant("cover.example_blind")
    found = run(g, snap("cover.example_blind", "open"))
    assert codes(found) == [FindingCode.cover_class_unknown]
    assert found[0].severity is Severity.notice
    assert run(g, snap("cover.example_blind", "open"), registry_classes=frozenset({"blind"})) == ()
    assert run(g, snap("cover.example_blind", "open", device_class="blind")) == ()
    assert run(grant("cover.example_blind", Mode.read), snap("cover.example_blind", "open")) == ()
    assert codes(run(g, snap("cover.example_blind", "unavailable"))) == [FindingCode.entity_unavailable]


def test_registry_device_class_reaches_check_through_the_configuration() -> None:
    cfg = config(("alpha", (grant("cover.example_blind"),)))
    snaps = {"cover.example_blind": snap("cover.example_blind", "open")}
    assert [f.code for f in check_config(cfg, snaps, {})] == [FindingCode.cover_class_unknown]
    assert check_config(cfg, snaps, {}, device_classes={"cover.example_blind": frozenset({"blind"})}) == ()


def gate_snap(**attributes: RawJson) -> EntitySnapshot:
    """Build the state of an example gate.

    Args:
        **attributes: Further attributes.

    Returns:
        The snapshot.
    """
    return snap("cover.example_gate", "closed", device_class="gate", supported_features=15, **attributes)


def test_set_position_on_a_guarded_cover_without_close_and_open_is_a_notice() -> None:
    g = grant("cover.example_gate", actions=["set_position"])
    found = run(g, gate_snap(), GuardReason.cover_device_class)
    reach = [f for f in found if f.code is FindingCode.cover_position_reaches_end]
    assert len(reach) == 1 and reach[0].severity is Severity.notice
    assert "closed (0) and open (100)" in reach[0].message


def test_position_notice_depends_on_limits_and_on_granted_open_close() -> None:
    guard = GuardReason.cover_device_class

    def reaching(**fields: RawJson) -> list[str]:
        found = run(grant("cover.example_gate", **fields), gate_snap(), guard)
        return [f.message for f in found if f.code is FindingCode.cover_position_reaches_end]

    assert reaching(actions=["set_position"], limits={"position": [10, 90]}) == []
    assert "closed (0)" in reaching(actions=["set_position"], limits={"position": [0, 90]})[0]
    assert "open (100)" in reaching(actions=["set_position"], limits={"position": [10, 100]})[0]
    assert reaching(actions=["set_position", "close", "open"]) == []
    assert "open (100)" in reaching(actions=["set_position", "close"])[0]
    assert reaching(actions=["open", "close"]) == []
    assert reaching(actions=["set_tilt_position"])[0].startswith("guarded entity")
    # not a guarded cover: no notice
    assert [
        f
        for f in run(grant("cover.example_gate", actions=["set_position"]), gate_snap(), None)
        if f.code is FindingCode.cover_position_reaches_end
    ] == []
