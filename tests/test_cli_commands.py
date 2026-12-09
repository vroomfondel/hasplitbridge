"""Tests of the commands ``acl``, ``satellite-yaml``, ``check`` and ``suggest`` through the CLI (US-010/011/013/015)."""

import json
import os
import socket
from pathlib import Path

import pytest
from typer.testing import CliRunner

from hasplitbridge import cli
from hasplitbridge.cli import app
from hasplitbridge.grants import GlobalConfig
from hasplitbridge.grants import load_config_dir
from hasplitbridge.grants import load_satellite
from hasplitbridge.hamodel import TemperatureUnit
from hasplitbridge.instance_view import MainInstanceError
from hasplitbridge.instance_view import MainInstanceView
from hasplitbridge.mapping import build_plan
from hasplitbridge.mapping_types import PlanContext
from hasplitbridge.policy import GuardReason
from hasplitbridge.ports import MainLinkError
from hasplitbridge.registry import MainInstanceData
from hasplitbridge.registry import Registries
from hasplitbridge.satellite_yaml import render_package
from hasplitbridge.settings import Settings
from hasplitbridge.textgen import InputError
from hasplitbridge.textgen import acl_output
from hasplitbridge.textgen import offline_plan
from hasplitbridge.textgen import satellite_yaml_output
from tests.mapping_fixtures import snap

DATA = Path(__file__).parent / "data"
CONFIG = DATA / "cli" / "config"
"""Two example satellites: ``example`` (light, media player) and ``second_example`` (a sensor)."""

runner = CliRunner()

SATELLITE_HEAD = "satellite: example\nbroker: {host: broker.example.com}\ngrants:\n"
"""A satellite file up to the grants."""

SECRET = "sentinel-secret-value-1234"
"""A value that must never appear in any output."""


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch) -> None:
    """Remove environment variables of the bridge and forbid network connections.

    Args:
        monkeypatch: The pytest monkeypatch fixture.
    """
    for name in list(os.environ):
        if name.upper().startswith(("HASPLITBRIDGE", "HA_", "HASS", "HOMEASSISTANT", "MQTT", "SUPERVISOR")):
            monkeypatch.delenv(name)

    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("network access in a test")

    monkeypatch.setattr(socket.socket, "connect", refuse)


class Loader:
    """A fake of the main-instance loader hook that records its calls.

    Attributes:
        view: What the fake returns.
        calls: The global configurations it was called with.
    """

    def __init__(self, view: MainInstanceView) -> None:
        """Create the fake.

        Args:
            view: What to return.
        """
        self.view = view
        self.calls: list[GlobalConfig] = []

    def __call__(self, global_config: GlobalConfig) -> MainInstanceView:
        """Record the call and return the view.

        Args:
            global_config: The global configuration passed by the command.

        Returns:
            The prepared view.
        """
        self.calls.append(global_config)
        return self.view


def install(monkeypatch: pytest.MonkeyPatch, view: MainInstanceView) -> Loader:
    """Replace the loader hook of the CLI.

    Args:
        monkeypatch: The pytest monkeypatch fixture.
        view: What the fake returns.

    Returns:
        The fake.
    """
    loader = Loader(view)
    monkeypatch.setattr(cli, "_load_main_instance", loader)
    return loader


def forbid_loader(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make any use of the main instance fail the test.

    Args:
        monkeypatch: The pytest monkeypatch fixture.
    """

    def fail(global_config: GlobalConfig) -> MainInstanceView:
        raise AssertionError("the main instance must not be read")

    monkeypatch.setattr(cli, "_load_main_instance", fail)


def write(directory: Path, name: str, text: str) -> Path:
    """Write a configuration file.

    Args:
        directory: Target directory.
        name: File name.
        text: Content.

    Returns:
        The path.
    """
    path = directory / name
    path.write_text(text, encoding="utf-8")
    return path


def satellite_file(*entities: str) -> str:
    """Build the text of a satellite file granting entities in mode read.

    Args:
        *entities: Entity ids.

    Returns:
        The file text.
    """
    return SATELLITE_HEAD + "".join(f"  - entity: {entity}\n" for entity in entities)


def listing(directory: Path) -> dict[str, bytes]:
    """Snapshot the files of a directory.

    Args:
        directory: The directory.

    Returns:
        Content by relative path.
    """
    return {str(p.relative_to(directory)): p.read_bytes() for p in sorted(directory.rglob("*")) if p.is_file()}


def expected_acl(name: str) -> str:
    """Read an expected ACL file.

    Args:
        name: File name below ``tests/data/acl``.

    Returns:
        The text.
    """
    return (DATA / "acl" / name).read_text(encoding="utf-8")


# ---- acl (US-010) ---------------------------------------------------------------------------------------------------


def test_acl_for_two_satellites_matches_the_expected_file(monkeypatch: pytest.MonkeyPatch) -> None:
    forbid_loader(monkeypatch)
    before = listing(CONFIG)
    result = runner.invoke(app, ["acl", "--config", str(CONFIG)])
    assert result.exit_code == 0
    assert result.stdout == expected_acl("combined.acl")
    assert listing(CONFIG) == before


@pytest.mark.parametrize("name", ["example", "second_example"])
def test_acl_of_one_satellite_is_the_plain_file(name: str) -> None:
    result = runner.invoke(app, ["acl", "--config", str(CONFIG), "--satellite", name])
    assert result.exit_code == 0
    assert result.stdout == expected_acl(f"{name}.acl")


def test_acl_users_and_topic_prefix(tmp_path: Path) -> None:
    write(tmp_path, "global.yaml", "topic_prefix: home/sat\n")
    write(tmp_path, "example.yaml", "satellite: example\nbroker: {host: broker.example.com}\ngrants: []\n")
    result = runner.invoke(
        app,
        ["acl", "--config", str(tmp_path), "--bridge-user", "bridge_x", "--satellite-user", "example=alice"],
    )
    assert result.exit_code == 0
    assert "user alice\n" in result.stdout and "user bridge_x\n" in result.stdout
    assert "topic readwrite home/sat/example/#" in result.stdout
    assert "topic write home/sat/example/cmd/#" in result.stdout


@pytest.mark.parametrize(
    "args",
    [
        ["--satellite", "nope"],
        ["--satellite-user", "nope=alice"],
        ["--satellite-user", "broken"],
        ["--satellite-user", "example=a", "--satellite-user", "example=b"],
        ["--bridge-user", "bad user"],
        ["--bridge-user", "example"],
    ],
)
def test_acl_input_errors_are_clean(args: list[str]) -> None:
    result = runner.invoke(app, ["acl", "--config", str(CONFIG), *args])
    assert result.exit_code == 1
    assert result.stdout == "" and result.stderr.startswith("error: ")
    assert "Traceback" not in result.stderr


def test_acl_invalid_configuration_reports_file_entry_and_reason(tmp_path: Path) -> None:
    write(
        tmp_path,
        "example.yaml",
        satellite_file("foo.bar"),
    )
    result = runner.invoke(app, ["acl", "--config", str(tmp_path)])
    assert result.exit_code == 1 and result.stdout == ""
    assert "example.yaml" in result.stderr and "grants[0] (foo.bar)" in result.stderr
    assert "unsupported domain" in result.stderr and "Traceback" not in result.stderr


# ---- satellite-yaml (US-013) ----------------------------------------------------------------------------------------


def test_satellite_yaml_of_one_satellite_matches_the_expected_file(monkeypatch: pytest.MonkeyPatch) -> None:
    forbid_loader(monkeypatch)
    monkeypatch.setenv("HASPLITBRIDGE_TOKEN", SECRET)
    result = runner.invoke(app, ["satellite-yaml", "--config", str(CONFIG), "--satellite", "example"])
    assert result.exit_code == 0
    assert result.stdout == (DATA / "satellite_yaml" / "example_tv.yaml").read_text(encoding="utf-8")
    assert SECRET not in result.stdout + result.stderr


def test_satellite_yaml_of_all_is_separated_by_comment_lines() -> None:
    result = runner.invoke(app, ["satellite-yaml", "--config", str(CONFIG)])
    assert result.exit_code == 0
    first = (DATA / "satellite_yaml" / "example_tv.yaml").read_text(encoding="utf-8")
    second = (DATA / "cli" / "second_example_media_players.yaml").read_text(encoding="utf-8")
    assert result.stdout == (
        f"# ==== Satellite: example (save as example_media_players.yaml) ====\n{first}\n"
        f"# ==== Satellite: second_example (save as second_example_media_players.yaml) ====\n{second}\n"
    )


def test_satellite_yaml_unknown_satellite() -> None:
    result = runner.invoke(app, ["satellite-yaml", "--config", str(CONFIG), "--satellite", "nope"])
    assert result.exit_code == 1 and "unknown satellite 'nope'" in result.stderr


def test_satellite_yaml_does_not_depend_on_the_offline_defaults() -> None:
    config = load_config_dir(CONFIG)
    satellite = config.satellites[0]
    baseline = render_package(offline_plan(satellite, config.global_config))
    for unit in TemperatureUnit:
        for guard in (None, GuardReason.label_on_entity, GuardReason.lock_domain):
            guards = {"media_player.example_tv": guard, "light.example_ceiling": guard}
            plan = offline_plan(satellite, config.global_config)
            context = PlanContext(
                satellite=plan.satellite,
                root=plan.root,
                global_config=config.global_config,
                temperature_unit=unit,
                bridge_version="9.9.9",
            )
            assert render_package(build_plan(satellite, context, guards)) == baseline


def test_satellite_yaml_has_no_credentials_or_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("HASPLITBRIDGE_TOKEN", "HA_TOKEN", "MQTT_PASSWORD", "HASPLITBRIDGE_BROKER_PASSWORD"):
        monkeypatch.setenv(name, SECRET)
    result = runner.invoke(app, ["satellite-yaml", "--config", str(CONFIG)])
    assert result.exit_code == 0
    assert SECRET not in result.stdout + result.stderr
    assert "broker.example.com" not in result.stdout


def test_satellite_yaml_invalid_configuration(tmp_path: Path) -> None:
    write(tmp_path, "example.yaml", "satellite: Example\nbroker: {host: broker.example.com}\ngrants: []\n")
    result = runner.invoke(app, ["satellite-yaml", "--config", str(tmp_path)])
    assert result.exit_code == 1 and "example.yaml" in result.stderr


# ---- check (US-011, US-017) -----------------------------------------------------------------------------------------

CHECK_SATELLITE = """\
satellite: example
broker: {host: broker.example.com}
grants:
  - entity: light.example_ceiling
    mode: control
  - entity: lock.example_door
    mode: control
    actions: [lock]
  - entity: switch.example_relay
    mode: control
"""


def view(
    snapshots: list[tuple[str, str]],
    guards: dict[str, GuardReason | None] | None = None,
    **extra: dict[str, str | None],
) -> MainInstanceView:
    """Build a main-instance view.

    Args:
        snapshots: Pairs of entity id and state.
        guards: Guard classification.
        **extra: ``entity_areas`` and ``area_names``.

    Returns:
        The view.
    """
    return MainInstanceView(
        snapshots={entity: snap(entity, state, friendly_name=entity.upper()) for entity, state in snapshots},
        guards=guards or {},
        entity_areas=extra.get("entity_areas", {}),
        area_names={k: v for k, v in extra.get("area_names", {}).items() if v is not None},
    )


CLEAN = [("light.example_ceiling", "on"), ("lock.example_door", "locked"), ("switch.example_relay", "off")]


def check_dir(tmp_path: Path) -> Path:
    """Write the satellite for the check tests.

    Args:
        tmp_path: Target directory.

    Returns:
        The directory.
    """
    write(tmp_path, "example.yaml", CHECK_SATELLITE)
    return tmp_path


def test_check_notices_exit_zero_and_strict_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    directory = check_dir(tmp_path)
    loader = install(monkeypatch, view(CLEAN, {"lock.example_door": GuardReason.lock_domain}))
    result = runner.invoke(app, ["check", "--config", str(directory)])
    assert result.exit_code == 0
    assert "guarded_controllable" in result.stdout and "lock_domain" in result.stdout
    assert result.stdout.splitlines()[-1] == "summary: 0 problems, 1 notice in 1 satellite"
    assert len(loader.calls) == 1 and loader.calls[0].guarded_label is None
    strict = runner.invoke(app, ["check", "--config", str(directory), "--strict"])
    assert strict.exit_code == 1 and strict.stdout == result.stdout


def test_check_problem_exits_non_zero(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    directory = check_dir(tmp_path)
    install(monkeypatch, view([("lock.example_door", "locked")], {"lock.example_door": GuardReason.lock_domain}))
    result = runner.invoke(app, ["check", "--config", str(directory)])
    assert result.exit_code == 1
    assert "problem entity_missing" in result.stdout and "light.example_ceiling" in result.stdout


def test_check_clean_configuration_exits_zero(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    directory = check_dir(tmp_path)
    write(
        directory,
        "example.yaml",
        satellite_file("light.example_ceiling"),
    )
    install(monkeypatch, view(CLEAN))
    result = runner.invoke(app, ["check", "--config", str(directory), "--strict"])
    assert result.exit_code == 0
    assert result.stdout == "satellite example: ok\nsummary: 0 problems, 0 notices in 1 satellite\n"


def test_check_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    directory = check_dir(tmp_path)
    install(monkeypatch, view([("lock.example_door", "locked")], {"lock.example_door": GuardReason.lock_domain}))
    result = runner.invoke(app, ["check", "--config", str(directory), "--json"])
    assert result.exit_code == 1
    document = json.loads(result.stdout)
    assert document["summary"]["problems"] == 2
    assert {f["code"] for f in document["findings"]} == {"entity_missing", "guarded_controllable"}


def test_check_only_reads_and_writes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    directory = check_dir(tmp_path)
    before = listing(directory)
    loader = install(monkeypatch, view(CLEAN))
    runner.invoke(app, ["check", "--config", str(directory)])
    assert len(loader.calls) == 1
    assert listing(directory) == before


def test_check_surfaces_a_grant_file_error_cleanly(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write(
        tmp_path,
        "example.yaml",
        satellite_file("foo.bar"),
    )
    loader = install(monkeypatch, view([]))
    result = runner.invoke(app, ["check", "--config", str(tmp_path)])
    assert result.exit_code == 1 and result.stdout == ""
    assert "example.yaml" in result.stderr and "grants[0] (foo.bar)" in result.stderr
    assert "unsupported domain 'foo'" in result.stderr and "Traceback" not in result.stderr
    assert loader.calls == []


def test_check_main_instance_error_is_clean(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    directory = check_dir(tmp_path)

    def unreachable(global_config: GlobalConfig) -> MainInstanceView:
        raise MainInstanceError("cannot connect to the main instance")

    monkeypatch.setattr(cli, "_load_main_instance", unreachable)
    result = runner.invoke(app, ["check", "--config", str(directory)])
    assert result.exit_code == 1
    assert result.stderr == "error: main instance: cannot connect to the main instance\n"


# ---- suggest (US-015) -----------------------------------------------------------------------------------------------

SUGGEST_VIEW = view(
    [
        ("light.example_ceiling", "on"),
        ("sensor.example_temperature", "21"),
        ("automation.example_rule", "on"),
    ],
    entity_areas={
        "light.example_ceiling": "area_1",
        "sensor.example_temperature": "area_1",
        "automation.example_rule": "area_1",
        "light.example_disabled": "area_1",
    },
    area_names={"area_1": "Example Room"},
)


def test_suggest_entities_round_trip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write(tmp_path, "global.yaml", "topic_prefix: sat\n")
    loader = install(monkeypatch, SUGGEST_VIEW)
    before = listing(tmp_path)
    result = runner.invoke(
        app, ["suggest", "--config", str(tmp_path), "sensor.example_temperature", "light.example_ceiling"]
    )
    assert result.exit_code == 0
    assert result.stdout.index("light.example_ceiling") < result.stdout.index("sensor.example_temperature")
    assert listing(tmp_path) == before and len(loader.calls) == 1
    target = write(tmp_path, "example.yaml", SATELLITE_HEAD + result.stdout)
    assert [g.grant_id for g in load_satellite(target).grants] == [
        "light_example_ceiling",
        "sensor_example_temperature",
    ]


def test_suggest_area_by_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    install(monkeypatch, SUGGEST_VIEW)
    result = runner.invoke(app, ["suggest", "--config", str(tmp_path), "--area", "example room"])
    assert result.exit_code == 0
    assert "- entity: light.example_ceiling  # LIGHT.EXAMPLE_CEILING" in result.stdout
    assert "# skipped automation.example_rule: unsupported domain 'automation'" in result.stdout
    assert "# skipped light.example_disabled: no such entity or no state" in result.stdout


def test_suggest_unknown_entity_exits_non_zero_but_prints(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    install(monkeypatch, SUGGEST_VIEW)
    result = runner.invoke(
        app, ["suggest", "--config", str(tmp_path), "light.example_ceiling", "light.example_missing"]
    )
    assert result.exit_code == 1
    assert "# UNKNOWN light.example_missing" in result.stdout and "- entity: light.example_ceiling" in result.stdout


def test_suggest_skips_what_the_satellite_already_has(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write(
        tmp_path,
        "example.yaml",
        satellite_file("light.example_ceiling"),
    )
    install(monkeypatch, SUGGEST_VIEW)
    args = ["suggest", "--config", str(tmp_path), "light.example_ceiling", "sensor.example_temperature"]
    result = runner.invoke(app, [*args, "--satellite", "example"])
    assert result.exit_code == 0
    assert "# skipped light.example_ceiling: already granted in satellite 'example'" in result.stdout
    assert "- entity: sensor.example_temperature" in result.stdout
    unknown = runner.invoke(app, [*args, "--satellite", "nope"])
    assert unknown.exit_code == 1 and "unknown satellite 'nope'" in unknown.stderr


def test_suggest_works_with_only_a_global_file_or_an_empty_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install(monkeypatch, SUGGEST_VIEW)
    empty = runner.invoke(app, ["suggest", "--config", str(tmp_path), "light.example_ceiling"])
    assert empty.exit_code == 0 and "- entity: light.example_ceiling" in empty.stdout
    only_global = runner.invoke(
        app, ["suggest", "--config", str(DATA / "cli" / "empty_global"), "light.example_ceiling"]
    )
    assert only_global.exit_code == 0 and "- entity: light.example_ceiling" in only_global.stdout


def test_suggest_errors_are_clean(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    loader = install(monkeypatch, SUGGEST_VIEW)
    nothing = runner.invoke(app, ["suggest", "--config", str(tmp_path)])
    assert nothing.exit_code == 1 and "at least one entity id or --area" in nothing.stderr
    area = runner.invoke(app, ["suggest", "--config", str(tmp_path), "--area", "Nowhere"])
    assert area.exit_code == 1 and "no area 'Nowhere'" in area.stderr and area.stdout == ""
    write(tmp_path, "global.yaml", "bogus: 1\n")
    broken = runner.invoke(app, ["suggest", "--config", str(tmp_path), "light.example_ceiling"])
    assert broken.exit_code == 1 and "global.yaml" in broken.stderr and "Traceback" not in broken.stderr
    assert len(loader.calls) == 1


# ---- the main-instance hook -----------------------------------------------------------------------------------------


EMPTY_SATELLITE = "satellite: example\nbroker: {host: broker.example.com}\ngrants: []\n"


@pytest.mark.parametrize("command", [["check"], ["suggest", "light.example_ceiling"]])
def test_missing_credentials_name_the_variable(command: list[str], tmp_path: Path) -> None:
    write(tmp_path, "example.yaml", EMPTY_SATELLITE)
    result = runner.invoke(app, [command[0], "--config", str(tmp_path), *command[1:]])
    assert result.exit_code == 1
    assert result.stderr.startswith("error: main instance: ")
    assert "HASPLITBRIDGE_HA_" in result.stderr
    assert "Traceback" not in result.stderr


def test_an_unreachable_main_instance_is_a_clean_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write(tmp_path, "example.yaml", EMPTY_SATELLITE)

    def unreachable(settings: Settings) -> MainInstanceData:
        raise MainLinkError("cannot connect to the main instance")

    monkeypatch.setattr(cli, "read_main_instance", unreachable)
    result = runner.invoke(app, ["check", "--config", str(tmp_path)])
    assert result.exit_code == 1
    assert result.stderr == "error: main instance: cannot connect to the main instance\n"


def test_the_hook_reads_the_main_instance_through_the_read_only_reader(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(
        tmp_path,
        "example.yaml",
        "satellite: example\nbroker: {host: broker.example.com}\ngrants:\n  - entity: light.example_ceiling\n",
    )
    calls: list[Settings] = []

    def reader(settings: Settings) -> MainInstanceData:
        calls.append(settings)
        return MainInstanceData(
            states=(snap("light.example_ceiling", "on"),),
            registries=Registries(entities=(), devices=(), areas=(), labels=()),
            temperature_unit=TemperatureUnit.celsius,
        )

    monkeypatch.setattr(cli, "read_main_instance", reader)
    result = runner.invoke(app, ["check", "--config", str(tmp_path)])
    assert result.exit_code == 0, result.stderr
    assert len(calls) == 1


# ---- findings of the configuration review (G1, G5, G5b) --------------------------------------------------------------


def test_check_reports_an_unknown_guarded_label_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write(tmp_path, "global.yaml", "guarded_label: gate opner\n")
    write(tmp_path, "example.yaml", satellite_file("light.example_ceiling"))
    write(
        tmp_path,
        "second.yaml",
        satellite_file("light.example_ceiling").replace("satellite: example", "satellite: second"),
    )
    unknown = view(CLEAN)
    install(monkeypatch, MainInstanceView(unknown.snapshots, {}, {}, {}, guarded_label_known=False))
    result = runner.invoke(app, ["check", "--config", str(tmp_path)])
    assert result.exit_code == 1
    assert result.stdout.count("guarded_label_unknown") == 1
    assert result.stdout.startswith("global configuration: 1 problem, 0 notices")
    install(monkeypatch, unknown)
    assert runner.invoke(app, ["check", "--config", str(tmp_path)]).exit_code == 0


def test_check_json_carries_global_findings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write(tmp_path, "global.yaml", "blocked_domains: [lihgt]\n")
    write(tmp_path, "example.yaml", satellite_file("light.example_ceiling"))
    install(monkeypatch, view(CLEAN))
    result = runner.invoke(app, ["check", "--config", str(tmp_path), "--json"])
    assert result.exit_code == 0
    finding = json.loads(result.stdout)["findings"][0]
    assert (finding["satellite"], finding["code"], finding["entity"]) == ("(global)", "block_matches_nothing", "lihgt")


def test_check_help_lists_the_new_finding_codes() -> None:
    result = runner.invoke(app, ["check", "--help"], terminal_width=2000)
    for code in ("guarded_label_unknown", "block_matches_nothing", "cover_class_unknown", "cover_position_reaches_end"):
        assert code in result.stdout.replace("\n", " ")


COLLIDING_REMOTES = """\
satellite: example
broker: {host: broker.example.com}
grants:
  - entity: remote.example_hub
    mode: control
    buttons:
      button_a: {command: A}
  - entity: remote.example_hub_button
    mode: control
    buttons:
      a: {command: B}
"""
"""Two remotes whose button entities get the same discovery topic."""

COLLIDING_NAMES = """\
satellite: example
broker: {host: broker.example.com}
grants:
  - entity: media_player.example_tv
    mode: control
    parts: [power]
  - entity: switch.example_tv_power
    mode: control
"""
"""A media player power part and a switch that get the same default entity id."""


@pytest.mark.parametrize("command", ["check", "acl", "satellite-yaml", "run"])
def test_colliding_discovery_topics_are_a_clean_error_in_every_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    write(tmp_path, "example.yaml", COLLIDING_REMOTES)
    forbid_loader(monkeypatch)
    result = runner.invoke(app, [command, "--config", str(tmp_path)])
    assert result.exit_code == 1
    assert "example.yaml" in result.stderr and "satellite example" in result.stderr
    assert "discovery topic" in result.stderr and "Traceback" not in result.output


def test_colliding_default_entity_ids_are_a_clean_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write(tmp_path, "example.yaml", COLLIDING_NAMES)
    forbid_loader(monkeypatch)
    result = runner.invoke(app, ["satellite-yaml", "--config", str(tmp_path)])
    assert result.exit_code == 1 and "default_entity_id" in result.stderr


def test_topic_errors_in_the_text_generators_are_input_errors() -> None:
    config = load_config_dir(CONFIG)
    broken = config.model_copy(update={"global_config": GlobalConfig.model_construct(topic_prefix="X" * 300)})
    with pytest.raises(InputError):
        acl_output(broken, None)
    with pytest.raises(InputError):
        satellite_yaml_output(broken, None)


def test_a_too_long_topic_prefix_is_a_clean_error_in_every_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(tmp_path, "global.yaml", f"topic_prefix: {'p' * 200}\n")
    write(tmp_path, "example.yaml", satellite_file("light.example_ceiling"))
    forbid_loader(monkeypatch)
    for command in ("check", "acl", "satellite-yaml", "run"):
        result = runner.invoke(app, [command, "--config", str(tmp_path)])
        assert result.exit_code == 1 and "topic root" in result.stderr and "Traceback" not in result.output, command


def test_suggest_uses_the_same_directory_rules(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write(tmp_path, "example.yaml", satellite_file("light.example_ceiling"))
    write(tmp_path, "example.yaml.bak", "x")
    forbid_loader(monkeypatch)
    result = runner.invoke(app, ["suggest", "--config", str(tmp_path), "light.example_ceiling"])
    assert result.exit_code == 1 and "not a configuration file" in result.stderr
    (tmp_path / "example.yaml.bak").unlink()
    (tmp_path / "global.yaml").mkdir()
    result = runner.invoke(app, ["suggest", "--config", str(tmp_path), "light.example_ceiling"])
    assert result.exit_code == 1 and "global.yaml" in result.stderr
