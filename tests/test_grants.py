"""Tests for loading and validating grant files (US-002)."""

import shutil
from pathlib import Path
from types import MappingProxyType

import pytest
from pydantic import ValidationError

from hasplitbridge.grants import ACTION_SERVICES
from hasplitbridge.grants import DEFAULT_ACTIONS
from hasplitbridge.grants import DOMAIN_ACTIONS
from hasplitbridge.grants import Action
from hasplitbridge.grants import BridgeConfig
from hasplitbridge.grants import Broker
from hasplitbridge.grants import ButtonGrant
from hasplitbridge.grants import Domain
from hasplitbridge.grants import EntityGrant
from hasplitbridge.grants import GlobalConfig
from hasplitbridge.grants import GrantFileError
from hasplitbridge.grants import LimitKey
from hasplitbridge.grants import MediaPart
from hasplitbridge.grants import Mode
from hasplitbridge.grants import load_config_dir
from hasplitbridge.grants import load_global
from hasplitbridge.grants import load_satellite

DATA = Path(__file__).parent / "data"
"""Directory with fixture files."""

HEADER = "satellite: example\nbroker: {host: broker.example.com}\n"
"""A valid satellite file without grants."""

type ErrorCase = tuple[str, str, str]
"""Whole satellite file, expected entry fragment, expected reason fragment."""


def with_grants(grants: str) -> str:
    """Build a satellite file around grant lines.

    Args:
        grants: Indented YAML lines of the grants.

    Returns:
        The file content.
    """
    return f"{HEADER}grants:\n{grants}"


def grant_error(tmp_path: Path, content: str) -> GrantFileError:
    """Load a satellite file that must be invalid.

    Args:
        tmp_path: Temporary directory.
        content: File content.

    Returns:
        The raised error.

    Raises:
        AssertionError: If loading succeeds.
    """
    path = tmp_path / "example.yaml"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(GrantFileError) as caught:
        load_satellite(path)
    assert caught.value.path == path
    assert str(path) in str(caught.value)
    return caught.value


def load_one_grant(tmp_path: Path, grant: str) -> EntityGrant:
    """Load a file with one entity grant.

    Args:
        tmp_path: Temporary directory.
        grant: Indented YAML lines of the grant.

    Returns:
        The grant.
    """
    path = tmp_path / "example.yaml"
    path.write_text(with_grants(grant), encoding="utf-8")
    grant_obj = load_satellite(path).grants[0]
    assert isinstance(grant_obj, EntityGrant)
    return grant_obj


GRANT_ERRORS: list[ErrorCase] = [
    # unknown keys
    (
        with_grants("  - entity: light.example_ceiling\n    bogus: 1\n"),
        "grants[0] (light.example_ceiling)",
        "bogus: unknown key",
    ),
    (HEADER + "grants: []\nbogus: 1\n", "top level", "unknown key 'bogus'"),
    (
        "satellite: example\nbroker: {host: broker.example.com, username: x}\ngrants: []\n",
        "broker",
        "username: unknown key",
    ),
    ("satellite: example\nbroker: {host: broker.example.com, token: x}\ngrants: []\n", "broker", "token: unknown key"),
    (
        HEADER + "grants: []\nrate_limit: {count: 1, seconds: 1, burst: 3}\n",
        "rate_limit",
        "burst: unknown key",
    ),
    (
        with_grants("  - entity: light.example_ceiling\n    rate_limit: {count: 1, seconds: 1, burst: 3}\n"),
        "grants[0] (light.example_ceiling)",
        "rate_limit.burst: unknown key",
    ),
    (
        with_grants(
            "  - entity: remote.example_hub\n    mode: control\n    buttons:\n      a: {command: X, bogus: 1}\n"
        ),
        "grants[0] (remote.example_hub)",
        "bogus: unknown key",
    ),
    # entity versus button
    (
        with_grants("  - entity: light.example_ceiling\n    button: example\n"),
        "grants[0] (light.example_ceiling)",
        "either 'entity' or 'button', not both",
    ),
    (with_grants("  - name: Example\n"), "grants[0]", "either 'entity' or 'button'"),
    (with_grants("  - just a string\n"), "grants[0]", "must be a mapping"),
    # entity id and domain
    (with_grants("  - entity: Light.Example\n"), "grants[0] (Light.Example)", "entity"),
    (with_grants("  - entity: light\n"), "grants[0] (light)", "entity"),
    (with_grants("  - entity: vacuum.example\n"), "grants[0] (vacuum.example)", "unsupported domain 'vacuum'"),
    # duplicates
    (
        with_grants("  - entity: light.example_ceiling\n  - entity: light.example_ceiling\n"),
        "grants[1] (light.example_ceiling)",
        "duplicate entity, first used by grants[0]",
    ),
    (
        with_grants(
            "  - button: example\n    name: A\n    service: rest_command.a\n"
            "  - button: example\n    name: B\n    service: rest_command.b\n"
        ),
        "grants[1] (button example)",
        "duplicate button key, first used by grants[0]",
    ),
    (
        with_grants("  - entity: button.example_x\n  - button: example_x\n    name: A\n    service: rest_command.a\n"),
        "grants[1] (button example_x)",
        "identifier 'button_example_x' collides with grants[0] (button.example_x)",
    ),
    # actions
    (
        with_grants("  - entity: light.example_ceiling\n    mode: control\n    actions: [explode]\n"),
        "grants[0]",
        "actions.0",
    ),
    (
        with_grants("  - entity: light.example_ceiling\n    mode: control\n    actions: [open]\n"),
        "grants[0] (light.example_ceiling)",
        "action 'open' does not belong to domain 'light'",
    ),
    (
        with_grants(
            "  - entity: media_player.example_tv\n    mode: control\n    actions: [turn_on]\n    parts: [power]\n"
        ),
        "grants[0]",
        "action 'turn_on' does not belong to domain 'media_player'",
    ),
    (
        with_grants("  - entity: light.example_ceiling\n    actions: [turn_on]\n"),
        "grants[0] (light.example_ceiling)",
        "'actions' contradicts mode 'read'",
    ),
    (
        with_grants("  - entity: light.example_ceiling\n    mode: control\n    actions: [turn_on, turn_on]\n"),
        "grants[0]",
        "duplicate entries",
    ),
    (
        with_grants("  - entity: sensor.example_temperature\n    mode: control\n"),
        "grants[0] (sensor.example_temperature)",
        "display only",
    ),
    (
        with_grants("  - entity: binary_sensor.example_door\n    mode: control\n"),
        "grants[0] (binary_sensor.example_door)",
        "display only",
    ),
    (with_grants("  - entity: light.example_ceiling\n    mode: admin\n"), "grants[0]", "mode"),
    # keys that do not belong to the domain
    (
        with_grants("  - entity: light.example_ceiling\n    mode: control\n    parts: [power]\n"),
        "grants[0]",
        "key 'parts' is not valid for domain 'light'",
    ),
    (
        with_grants("  - entity: remote.example_hub\n    mode: control\n    sources: [HDMI 1]\n"),
        "grants[0]",
        "key 'sources' is not valid for domain 'remote'",
    ),
    (
        with_grants("  - entity: light.example_ceiling\n    mode: control\n    data: {a: 1}\n"),
        "grants[0]",
        "key 'data' is not valid for domain 'light'",
    ),
    (
        with_grants("  - entity: light.example_ceiling\n    mode: control\n    options: [a]\n"),
        "grants[0]",
        "key 'options' is not valid for domain 'light'",
    ),
    (
        with_grants("  - entity: cover.example_blind\n    mode: control\n    activities: [a]\n"),
        "grants[0]",
        "key 'activities' is not valid for domain 'cover'",
    ),
    (
        with_grants("  - entity: cover.example_blind\n    mode: control\n    limits:\n      temperature: [1, 2]\n"),
        "grants[0]",
        "limit 'temperature' is not valid for domain 'cover'",
    ),
    (
        with_grants("  - entity: switch.example_plug\n    mode: control\n    limits:\n      value: [1, 2]\n"),
        "grants[0]",
        "limit 'value' is not valid for domain 'switch'",
    ),
    # limits
    (
        with_grants("  - entity: climate.example_room\n    mode: control\n    limits:\n      temperature: [18]\n"),
        "grants[0]",
        "exactly two numbers",
    ),
    (
        with_grants("  - entity: climate.example_room\n    mode: control\n    limits:\n      temperature: [1, 2, 3]\n"),
        "grants[0]",
        "exactly two numbers",
    ),
    (
        with_grants("  - entity: climate.example_room\n    mode: control\n    limits:\n      temperature: 18\n"),
        "grants[0]",
        "exactly two numbers",
    ),
    (
        with_grants("  - entity: climate.example_room\n    mode: control\n    limits:\n      temperature: [23, 18]\n"),
        "grants[0]",
        "exceeds high",
    ),
    (
        with_grants(
            "  - entity: climate.example_room\n    mode: control\n    limits:\n      temperature: [18, .inf]\n"
        ),
        "grants[0]",
        "finite",
    ),
    (
        with_grants(
            "  - entity: climate.example_room\n    mode: control\n    limits:\n      temperature: [.nan, 20]\n"
        ),
        "grants[0]",
        "finite",
    ),
    (
        with_grants("  - entity: climate.example_room\n    mode: control\n    limits:\n      temperature: [a, b]\n"),
        "grants[0]",
        "limits.0.bounds.low",
    ),
    (
        with_grants(
            "  - entity: climate.example_room\n    mode: control\n    limits:\n      temperature: [true, 20]\n"
        ),
        "grants[0]",
        "limits.0.bounds.low",
    ),
    (
        with_grants(
            "  - entity: light.example_ceiling\n    mode: control\n    actions: [brightness]\n"
            "    limits:\n      brightness: [0, 300]\n"
        ),
        "grants[0]",
        "limit 'brightness' must lie within [0.0, 255.0]",
    ),
    (
        with_grants(
            "  - entity: light.example_ceiling\n    mode: control\n    actions: [brightness]\n"
            "    limits:\n      brightness: [0, 100.5]\n"
        ),
        "grants[0]",
        "limit 'brightness' must consist of integers",
    ),
    (
        with_grants(
            "  - entity: light.example_ceiling\n    mode: control\n    actions: [color_temp]\n"
            "    limits:\n      color_temp_kelvin: [500, 4000]\n"
        ),
        "grants[0]",
        "limit 'color_temp_kelvin' must lie within",
    ),
    (
        with_grants(
            "  - entity: cover.example_blind\n    mode: control\n    actions: [set_position]\n"
            "    limits:\n      position: [-1, 50]\n"
        ),
        "grants[0]",
        "limit 'position' must lie within",
    ),
    (
        with_grants("  - entity: light.example_ceiling\n    mode: control\n    limits:\n      brightness: [0, 100]\n"),
        "grants[0]",
        "limit 'brightness' needs action 'brightness', which is not allowed",
    ),
    (
        with_grants(
            "  - entity: climate.example_room\n    mode: control\n    actions: []\n"
            "    limits:\n      temperature: [1, 2]\n"
        ),
        "grants[0]",
        "needs action 'set_temperature'",
    ),
    (
        with_grants("  - entity: climate.example_room\n    limits:\n      temperature: [1, 2]\n"),
        "grants[0]",
        "'limits' requires mode 'control'",
    ),
    (
        with_grants(
            "  - entity: fan.example_fan\n    mode: control\n    actions: [set_percentage]\n"
            "    limits:\n      percentage: [0, 101]\n"
        ),
        "grants[0]",
        "limit 'percentage' must lie within",
    ),
    # empty strings, empty and duplicate lists, allow-lists without their action
    (with_grants('  - entity: light.example_ceiling\n    name: ""\n'), "grants[0]", "name"),
    (with_grants('  - entity: light.example_ceiling\n    device: "  "\n'), "grants[0]", "device"),
    (
        with_grants("  - entity: select.example_mode\n    mode: control\n    options: []\n"),
        "grants[0]",
        "options",
    ),
    (
        with_grants("  - entity: select.example_mode\n    mode: control\n    options: [a, a]\n"),
        "grants[0]",
        "duplicate entries",
    ),
    (
        with_grants('  - entity: select.example_mode\n    mode: control\n    options: [""]\n'),
        "grants[0]",
        "options.0",
    ),
    (
        with_grants("  - entity: select.example_mode\n    mode: control\n    actions: []\n    options: [a]\n"),
        "grants[0]",
        "'options' needs action 'select_option'",
    ),
    (
        with_grants("  - entity: climate.example_room\n    mode: control\n    fan_modes: [auto]\n"),
        "grants[0]",
        "'fan_modes' needs action 'set_fan_mode'",
    ),
    (
        with_grants("  - entity: climate.example_room\n    mode: control\n    preset_modes: [eco]\n"),
        "grants[0]",
        "'preset_modes' needs action 'set_preset_mode'",
    ),
    (
        with_grants("  - entity: remote.example_hub\n    mode: control\n    activities: [a, a]\n"),
        "grants[0]",
        "duplicate entries",
    ),
    (
        with_grants("  - entity: remote.example_hub\n    mode: control\n    buttons:\n      Up: {command: X}\n"),
        "grants[0]",
        "buttons.0.key",
    ),
    (
        with_grants('  - entity: remote.example_hub\n    mode: control\n    buttons:\n      up: {command: ""}\n'),
        "grants[0]",
        "buttons.0.command",
    ),
    (
        with_grants("  - entity: remote.example_hub\n    activities: [a]\n"),
        "grants[0]",
        "require mode 'control'",
    ),
    (
        with_grants("  - entity: script.example_run\n    data: {a: 1}\n"),
        "grants[0]",
        "'data' requires mode 'control'",
    ),
    # media player
    (
        with_grants("  - entity: media_player.example_tv\n    mode: control\n    parts: [teleport]\n"),
        "grants[0]",
        "parts.0",
    ),
    (
        with_grants("  - entity: media_player.example_tv\n    mode: control\n"),
        "grants[0]",
        "requires non-empty 'parts'",
    ),
    (
        with_grants("  - entity: media_player.example_tv\n    mode: control\n    parts: []\n"),
        "grants[0]",
        "parts",
    ),
    (
        with_grants("  - entity: media_player.example_tv\n    mode: control\n    parts: [source]\n"),
        "grants[0]",
        "part 'source' requires 'sources'",
    ),
    (
        with_grants(
            "  - entity: media_player.example_tv\n    mode: control\n    parts: [power]\n    sources: [HDMI 1]\n"
        ),
        "grants[0]",
        "'sources' requires the part 'source'",
    ),
    (
        with_grants(
            "  - entity: media_player.example_tv\n    mode: control\n    parts: [source]\n    sources: [a, a]\n"
        ),
        "grants[0]",
        "duplicate entries",
    ),
    (
        with_grants("  - entity: media_player.example_tv\n    mode: control\n    parts: [source]\n    sources: []\n"),
        "grants[0]",
        "sources",
    ),
    (
        with_grants("  - entity: media_player.example_tv\n    parts: [power]\n"),
        "grants[0]",
        "mode 'read' allows only the parts 'title' and 'state', not 'power'",
    ),
    (
        with_grants(
            "  - entity: media_player.example_tv\n    mode: control\n    parts: [power]\n"
            "    limits:\n      volume_level: [0, 1]\n"
        ),
        "grants[0]",
        "limit 'volume_level' needs part 'volume'",
    ),
    (
        with_grants(
            "  - entity: media_player.example_tv\n    mode: control\n    parts: [volume]\n"
            "    limits:\n      volume_level: [0, 1.5]\n"
        ),
        "grants[0]",
        "limit 'volume_level' must lie within",
    ),
    # free button
    (
        with_grants("  - button: example\n    name: A\n    service: nodot\n"),
        "grants[0] (button example)",
        "service",
    ),
    (
        with_grants("  - button: example\n    name: A\n    service: Rest.Command\n"),
        "grants[0] (button example)",
        "service",
    ),
    (
        with_grants("  - button: example\n    service: rest_command.a\n"),
        "grants[0] (button example)",
        "name: Field required",
    ),
    (with_grants("  - button: example\n    name: A\n"), "grants[0] (button example)", "service: Field required"),
    (with_grants("  - button: Bad-Key\n    name: A\n    service: rest_command.a\n"), "grants[0]", "button"),
    (
        with_grants("  - button: example\n    name: A\n    service: rest_command.a\n    mode: control\n"),
        "grants[0] (button example)",
        "mode: unknown key",
    ),
    (
        with_grants("  - button: example\n    name: A\n    service: rest_command.a\n    actions: [press]\n"),
        "grants[0] (button example)",
        "actions: unknown key",
    ),
    (
        with_grants("  - button: example\n    name: A\n    service: rest_command.a\n    limits: {}\n"),
        "grants[0] (button example)",
        "limits: unknown key",
    ),
    (
        with_grants("  - button: example\n    name: A\n    service: rest_command.a\n    data: [1, 2]\n"),
        "grants[0] (button example)",
        "data",
    ),
    (
        with_grants("  - button: example\n    name: A\n    service: rest_command.a\n    data: {x: .inf}\n"),
        "grants[0] (button example)",
        "non-finite",
    ),
    # file level
    (HEADER.replace("satellite: example\n", ""), "top level", "missing required key 'satellite'"),
    ("satellite: example\ngrants: []\n", "top level", "missing required key 'broker'"),
    ("satellite: example\nbroker: {host: broker.example.com}\n", "top level", "missing required key 'grants'"),
    ("satellite: Example-1\nbroker: {host: broker.example.com}\ngrants: []\n", "satellite", "[a-z0-9_]+"),
    ("satellite: example\nbroker: {host: ''}\ngrants: []\n", "broker", "host"),
    ("satellite: example\nbroker: {host: broker.example.com, port: 0}\ngrants: []\n", "broker", "port"),
    ("satellite: example\nbroker: {host: broker.example.com, port: 65536}\ngrants: []\n", "broker", "port"),
    ("satellite: example\nbroker: {port: 1883}\ngrants: []\n", "broker", "host: Field required"),
    ("satellite: example\nbroker: {host: broker.example.com, tls: maybe}\ngrants: []\n", "broker", "tls"),
    ("satellite: example\nbroker: broker.example.com\ngrants: []\n", "broker", "valid dictionary"),
    (HEADER + "grants: {}\n", "grants", "must be a list"),
    (HEADER + "grants: []\nrate_limit: {count: 0, seconds: 60}\n", "rate_limit", "count"),
    (HEADER + "grants: []\nrate_limit: {count: 1, seconds: 0}\n", "rate_limit", "seconds"),
    (HEADER + "grants: []\nrate_limit: {count: 1.5, seconds: 60}\n", "rate_limit", "count"),
    (HEADER + "grants: []\nrate_limit: {count: 1, seconds: .inf}\n", "rate_limit", "seconds"),
    ("- a\n- b\n", "top level", "must contain a mapping"),
    ("", "top level", "must contain a mapping"),
    ("satellite: [unclosed\n", "file", "invalid YAML"),
    (HEADER + "grants: []\nsatellite: other\n", "file", "duplicate key 'satellite'"),
    (
        with_grants("  - entity: light.example_ceiling\n    mode: read\n    mode: control\n"),
        "file",
        "duplicate key 'mode'",
    ),
    (HEADER + "grants: !!python/object/apply:os.system ['true']\n", "file", "explicit tag"),
]
"""Every way a satellite file can be invalid: (content, entry fragment, reason fragment)."""


@pytest.mark.parametrize(("content", "entry", "reason"), GRANT_ERRORS)
def test_invalid_satellite_file(tmp_path: Path, content: str, entry: str, reason: str) -> None:
    """An invalid satellite file aborts loading with file, entry and reason.

    Args:
        tmp_path: Temporary directory.
        content: The file content.
        entry: Expected fragment of the entry locator.
        reason: Expected fragment of the reason.

    Raises:
        AssertionError: If the error does not name file, entry and reason.
    """
    error = grant_error(tmp_path, content)
    assert entry in error.entry, str(error)
    assert reason in error.reason, str(error)
    assert error.entry in str(error)
    assert error.reason in str(error)


def test_missing_file_is_a_grant_error(tmp_path: Path) -> None:
    """A file that cannot be read gives a GrantFileError naming it.

    Args:
        tmp_path: Temporary directory.

    Raises:
        AssertionError: If the error is wrong.
    """
    with pytest.raises(GrantFileError) as caught:
        load_satellite(tmp_path / "missing.yaml")
    assert "missing.yaml" in str(caught.value)
    assert "cannot read" in caught.value.reason


def test_example_file_loads_into_typed_objects() -> None:
    """The full example from the requirements loads into the expected typed objects.

    Raises:
        AssertionError: If any value differs.
    """
    config = load_satellite(DATA / "example_satellite.yaml")
    assert config.satellite == "example"
    assert config.broker == Broker(host="broker.example.com", port=8883, tls=True)
    assert config.rate_limit is not None
    assert (config.rate_limit.count, config.rate_limit.seconds) == (60, 60)
    light, climate, sensor, media, remote, script, button = config.grants
    assert isinstance(light, EntityGrant)
    assert (light.domain, light.mode, light.actions) == (Domain.light, Mode.control, None)
    assert isinstance(climate, EntityGrant)
    assert climate.actions == (Action.set_temperature,)
    assert climate.limits[0].key is LimitKey.temperature
    assert (climate.limits[0].bounds.low, climate.limits[0].bounds.high) == (18, 23)
    assert climate.rate_limit is not None
    assert climate.rate_limit.count == 10
    assert isinstance(sensor, EntityGrant)
    assert (sensor.domain, sensor.mode) == (Domain.sensor, Mode.read)
    assert isinstance(media, EntityGrant)
    assert media.parts == (MediaPart.power, MediaPart.playback, MediaPart.volume, MediaPart.source, MediaPart.title)
    assert media.sources == ("HDMI 1", "HDMI 2")
    assert media.limits[0].key is LimitKey.volume_level
    assert media.limits[0].bounds.high == 0.6
    assert isinstance(remote, EntityGrant)
    assert remote.activities == ("Watch TV", "Music")
    assert remote.buttons is not None
    assert (remote.buttons[0].key, remote.buttons[0].command, remote.buttons[0].device) == (
        "volume_up",
        "VOLUME_UP",
        None,
    )
    assert isinstance(script, EntityGrant)
    assert dict(script.data) == {}
    assert isinstance(button, ButtonGrant)
    assert (button.button, button.name, button.service) == ("example_rest_action", "Example", "rest_command.example")
    assert dict(button.data) == {"level": 2}
    assert [grant.grant_id for grant in config.grants] == [
        "light_example_ceiling",
        "climate_example_room",
        "sensor_example_temperature",
        "media_player_example_tv",
        "remote_example_hub",
        "script_example_good_night",
        "button_example_rest_action",
    ]


def test_global_example_loads() -> None:
    """The global example loads into the expected object.

    Raises:
        AssertionError: If any value differs.
    """
    config = load_global(DATA / "example_global.yaml")
    assert config == GlobalConfig(
        topic_prefix="sat",
        guarded_label="example_guarded",
        blocked_domains=frozenset({"example_domain"}),
        blocked_services=frozenset({"example_domain.example_service"}),
    )


def test_default_mode_is_read(tmp_path: Path) -> None:
    """An entry without mode is read (FR-3).

    Args:
        tmp_path: Temporary directory.

    Raises:
        AssertionError: If the mode is not read.
    """
    assert load_one_grant(tmp_path, "  - entity: light.example_ceiling\n").mode is Mode.read


@pytest.mark.parametrize(
    ("broker", "port"),
    [
        ("{host: broker.example.com}", 1883),
        ("{host: broker.example.com, tls: false}", 1883),
        ("{host: broker.example.com, tls: true}", 8883),
        ("{host: broker.example.com, tls: true, port: 9000}", 9000),
        ("{host: broker.example.com, port: 65535}", 65535),
    ],
)
def test_broker_port_defaults(tmp_path: Path, broker: str, port: int) -> None:
    """The broker port defaults to 1883, or 8883 with TLS.

    Args:
        tmp_path: Temporary directory.
        broker: The broker YAML.
        port: Expected port.

    Raises:
        AssertionError: If the port differs.
    """
    path = tmp_path / "example.yaml"
    path.write_text(f"satellite: example\nbroker: {broker}\ngrants: []\n", encoding="utf-8")
    assert load_satellite(path).broker.port == port


def test_empty_actions_in_control_mode_is_allowed(tmp_path: Path) -> None:
    """An empty action list in control mode is allowed and means nothing is allowed.

    Args:
        tmp_path: Temporary directory.

    Raises:
        AssertionError: If the grant is wrong.
    """
    grant = load_one_grant(tmp_path, "  - entity: light.example_ceiling\n    mode: control\n    actions: []\n")
    assert grant.actions == ()
    assert grant.allowed_actions == frozenset()


def test_remote_without_lists_is_allowed(tmp_path: Path) -> None:
    """A remote in control mode with neither activities nor buttons is allowed.

    Args:
        tmp_path: Temporary directory.

    Raises:
        AssertionError: If the grant is wrong.
    """
    grant = load_one_grant(tmp_path, "  - entity: remote.example_hub\n    mode: control\n")
    assert grant.activities is None
    assert grant.buttons is None


def test_media_player_read_mode_with_display_parts(tmp_path: Path) -> None:
    """A media player in read mode may list the parts title and state.

    Args:
        tmp_path: Temporary directory.

    Raises:
        AssertionError: If the grant is wrong.
    """
    grant = load_one_grant(tmp_path, "  - entity: media_player.example_tv\n    parts: [title, state]\n")
    assert grant.parts == (MediaPart.title, MediaPart.state)


def test_common_keys_and_nested_data(tmp_path: Path) -> None:
    """Name, device and nested JSON-like data are loaded and deeply immutable.

    Args:
        tmp_path: Temporary directory.

    Raises:
        AssertionError: If any value or immutability check fails.
    """
    grant = load_one_grant(
        tmp_path,
        "  - entity: script.example_run\n    mode: control\n    name: Run\n    device: Example device\n"
        "    data: {a: [1, {b: null}], c: true}\n",
    )
    assert (grant.name, grant.device) == ("Run", "Example device")
    assert isinstance(grant.data, MappingProxyType)
    inner = grant.data["a"]
    assert isinstance(inner, tuple)
    assert isinstance(inner[1], MappingProxyType)
    assert grant.data["c"] is True


def test_models_are_immutable(tmp_path: Path) -> None:
    """Assigning to a field of a loaded model raises.

    Args:
        tmp_path: Temporary directory.

    Raises:
        AssertionError: If assignment succeeds.
    """
    config = load_satellite(DATA / "example_satellite.yaml")
    grant = load_one_grant(tmp_path, "  - entity: light.example_ceiling\n")
    with pytest.raises(ValidationError):
        grant.mode = Mode.control
    with pytest.raises(ValidationError):
        config.satellite = "other"
    with pytest.raises(ValidationError):
        config.broker.port = 1
    with pytest.raises(ValidationError):
        GlobalConfig().topic_prefix = "x"


def test_tables_are_consistent() -> None:
    """Every default action is allowable and has a service; every allowable action has a service.

    Raises:
        AssertionError: If a table is inconsistent.
    """
    for domain, defaults in DEFAULT_ACTIONS.items():
        assert defaults <= DOMAIN_ACTIONS[domain]
    for domain, allowed in DOMAIN_ACTIONS.items():
        assert allowed == frozenset(ACTION_SERVICES[domain])
        for action in allowed:
            assert ACTION_SERVICES[domain][action].count(".") == 1
    assert DEFAULT_ACTIONS[Domain.lock] == frozenset()
    assert ACTION_SERVICES[Domain.cover][Action.open] == "cover.open_cover"
    assert ACTION_SERVICES[Domain.scene][Action.activate] == "scene.turn_on"
    assert ACTION_SERVICES[Domain.script][Action.start] == "script.turn_on"


# ------------------------------------------------------------------------------------------------------------------
# Global file and directory
# ------------------------------------------------------------------------------------------------------------------

GLOBAL_ERRORS: list[tuple[str, str]] = [
    ("rate_limit: {count: 600, seconds: 60}\n", "rate_limit: unknown key"),
    ("bogus: 1\n", "bogus: unknown key"),
    ("topic_prefix: sat/#\n", "topic_prefix"),
    ("topic_prefix: sat/+\n", "topic_prefix"),
    ("topic_prefix: ''\n", "topic_prefix"),
    ("topic_prefix: /sat\n", "topic_prefix"),
    ("topic_prefix: Sat\n", "topic_prefix"),
    ("guarded_label: ''\n", "guarded_label"),
    ("blocked_domains: [a, a]\n", "duplicate entries"),
    ("blocked_domains: ['a.b']\n", "blocked_domains"),
    ("blocked_services: [nodot]\n", "blocked_services"),
    ("blocked_services: [a.b, a.b]\n", "duplicate entries"),
    ("- a\n", "must contain a mapping"),
]
"""Invalid global files with the expected reason fragment."""


@pytest.mark.parametrize(("content", "reason"), GLOBAL_ERRORS)
def test_invalid_global_file(tmp_path: Path, content: str, reason: str) -> None:
    """An invalid global file aborts loading with file, entry and reason.

    Args:
        tmp_path: Temporary directory.
        content: The file content.
        reason: Expected reason fragment.

    Raises:
        AssertionError: If the error is wrong.
    """
    path = tmp_path / "global.yaml"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(GrantFileError) as caught:
        load_global(path)
    assert str(path) in str(caught.value)
    assert reason in caught.value.reason
    assert caught.value.entry in {"global", "top level"}


def test_global_defaults() -> None:
    """The global defaults are the prefix sat and no blocks.

    Raises:
        AssertionError: If a default differs.
    """
    config = GlobalConfig()
    assert config.topic_prefix == "sat"
    assert config.guarded_label is None
    assert config.blocked_domains == frozenset()
    assert config.blocked_services == frozenset()


def test_directory_loads_sorted_with_global(tmp_path: Path) -> None:
    """A directory loads global.yaml and all satellite files sorted by name, without recursion.

    Args:
        tmp_path: Temporary directory.

    Raises:
        AssertionError: If the result is wrong.
    """
    shutil.copy(DATA / "example_global.yaml", tmp_path / "global.yaml")
    (tmp_path / "b.yml").write_text(HEADER.replace("example", "second") + "grants: []\n", encoding="utf-8")
    shutil.copy(DATA / "example_satellite.yaml", tmp_path / "a.yaml")
    nested = tmp_path / "nested"
    nested.mkdir()
    (nested / "c.yaml").write_text("not even yaml: [", encoding="utf-8")
    config = load_config_dir(tmp_path)
    assert isinstance(config, BridgeConfig)
    assert [satellite.satellite for satellite in config.satellites] == ["example", "second"]
    assert config.global_config.guarded_label == "example_guarded"
    assert config.global_path == tmp_path / "global.yaml"


def test_directory_without_global_uses_defaults(tmp_path: Path) -> None:
    """Without global.yaml the defaults apply.

    Args:
        tmp_path: Temporary directory.

    Raises:
        AssertionError: If the result is wrong.
    """
    shutil.copy(DATA / "example_satellite.yaml", tmp_path / "a.yaml")
    config = load_config_dir(tmp_path)
    assert config.global_config == GlobalConfig()
    assert config.global_path is None


def test_directory_without_satellite_file(tmp_path: Path) -> None:
    """A directory without satellite file is an error.

    Args:
        tmp_path: Temporary directory.

    Raises:
        AssertionError: If the error is wrong.
    """
    (tmp_path / "global.yaml").write_text("topic_prefix: sat\n", encoding="utf-8")
    with pytest.raises(GrantFileError) as caught:
        load_config_dir(tmp_path)
    assert "no satellite file" in caught.value.reason
    assert str(tmp_path) in str(caught.value)


def test_not_a_directory(tmp_path: Path) -> None:
    """A path that is not a directory is an error.

    Args:
        tmp_path: Temporary directory.

    Raises:
        AssertionError: If the error is wrong.
    """
    with pytest.raises(GrantFileError) as caught:
        load_config_dir(tmp_path / "missing")
    assert "not a directory" in caught.value.reason


def test_duplicate_satellite_names(tmp_path: Path) -> None:
    """Two files with the same satellite name are an error naming both files.

    Args:
        tmp_path: Temporary directory.

    Raises:
        AssertionError: If the error is wrong.
    """
    (tmp_path / "a.yaml").write_text(HEADER + "grants: []\n", encoding="utf-8")
    (tmp_path / "b.yaml").write_text(HEADER + "grants: []\n", encoding="utf-8")
    with pytest.raises(GrantFileError) as caught:
        load_config_dir(tmp_path)
    assert caught.value.path == tmp_path / "b.yaml"
    assert caught.value.entry == "satellite"
    assert "duplicate satellite name 'example'" in caught.value.reason
    assert str(tmp_path / "a.yaml") in caught.value.reason


def test_error_in_one_satellite_file_aborts_the_directory(tmp_path: Path) -> None:
    """A faulty file prevents loading the directory (FR-17).

    Args:
        tmp_path: Temporary directory.

    Raises:
        AssertionError: If loading does not fail.
    """
    shutil.copy(DATA / "example_satellite.yaml", tmp_path / "a.yaml")
    (tmp_path / "b.yaml").write_text("satellite: other\n", encoding="utf-8")
    with pytest.raises(GrantFileError) as caught:
        load_config_dir(tmp_path)
    assert caught.value.path == tmp_path / "b.yaml"


# ------------------------------------------------------------------------------------------------------------------
# Global blocks (FR-12)
# ------------------------------------------------------------------------------------------------------------------

GLOBAL_BLOCKS = (
    "blocked_domains: [example_domain, fan]\n"
    "blocked_services: [example_domain.example_service, light.turn_off, media_player.volume_set, remote.send_command]\n"
)
"""A global file that blocks a domain, a domain used by grants and several services."""

BLOCK_CASES: list[tuple[str, str, str]] = [
    (
        "  - entity: light.example_ceiling\n    mode: control\n    actions: [turn_off]\n",
        "grants[0] (light.example_ceiling)",
        "action 'turn_off' needs the blocked service 'light.turn_off'",
    ),
    (
        "  - entity: media_player.example_tv\n    mode: control\n    parts: [volume]\n",
        "grants[0] (media_player.example_tv)",
        "part 'volume' needs the blocked service 'media_player.volume_set'",
    ),
    (
        "  - entity: remote.example_hub\n    mode: control\n    buttons:\n      up: {command: UP}\n",
        "grants[0] (remote.example_hub)",
        "buttons needs the blocked service 'remote.send_command'",
    ),
    (
        "  - button: example\n    name: A\n    service: example_domain.example_service\n",
        "grants[0] (button example)",
        "free button service 'example_domain.example_service' is blocked",
    ),
    (
        "  - button: example\n    name: A\n    service: example_domain.other_service\n",
        "grants[0] (button example)",
        "free button service 'example_domain.other_service' is blocked",
    ),
    (
        "  - entity: fan.example_fan\n    mode: control\n",
        "grants[0] (fan.example_fan)",
        "domain 'fan' is blocked, mode 'control' is not possible",
    ),
    (
        "  - entity: fan.example_fan\n    mode: control\n    actions: [turn_on]\n",
        "grants[0] (fan.example_fan)",
        "domain 'fan' is blocked",
    ),
]
"""Grants that try to lift a global block: (grant lines, entry fragment, reason fragment)."""


@pytest.mark.parametrize(("grant", "entry", "reason"), BLOCK_CASES)
def test_global_blocks_cannot_be_lifted(tmp_path: Path, grant: str, entry: str, reason: str) -> None:
    """No grant file can lift a global block; the error names both files.

    Args:
        tmp_path: Temporary directory.
        grant: Grant lines that attempt to lift a block.
        entry: Expected entry fragment.
        reason: Expected reason fragment.

    Raises:
        AssertionError: If the error is wrong.
    """
    (tmp_path / "global.yaml").write_text(GLOBAL_BLOCKS, encoding="utf-8")
    (tmp_path / "example.yaml").write_text(with_grants(grant), encoding="utf-8")
    with pytest.raises(GrantFileError) as caught:
        load_config_dir(tmp_path)
    assert caught.value.path == tmp_path / "example.yaml"
    assert entry in caught.value.entry
    assert reason in caught.value.reason
    assert str(tmp_path / "global.yaml") in caught.value.reason


def test_blocked_entities_stay_possible_in_read_mode(tmp_path: Path) -> None:
    """A blocked domain can still be read, and blocked default actions are not an error.

    Args:
        tmp_path: Temporary directory.

    Raises:
        AssertionError: If loading fails.
    """
    (tmp_path / "global.yaml").write_text(GLOBAL_BLOCKS, encoding="utf-8")
    grants = (
        "  - entity: fan.example_fan\n"
        "  - entity: light.example_ceiling\n    mode: control\n"
        "  - entity: media_player.example_tv\n    parts: [title]\n"
    )
    (tmp_path / "example.yaml").write_text(with_grants(grants), encoding="utf-8")
    assert len(load_config_dir(tmp_path).satellites[0].grants) == 3


# ---- configuration directory (G2) -----------------------------------------------------------------------------------

SATELLITE_TEXT = HEADER + "grants: []\n"
"""A valid satellite file."""


def config_dir_error(directory: Path) -> GrantFileError:
    """Load a directory that must be rejected.

    Args:
        directory: The configuration directory.

    Returns:
        The raised error.

    Raises:
        AssertionError: If loading succeeds.
    """
    with pytest.raises(GrantFileError) as caught:
        load_config_dir(directory)
    return caught.value


def test_global_file_that_is_a_directory_is_an_error(tmp_path: Path) -> None:
    (tmp_path / "a.yaml").write_text(SATELLITE_TEXT, encoding="utf-8")
    (tmp_path / "global.yaml").mkdir()
    error = config_dir_error(tmp_path)
    assert error.path == tmp_path / "global.yaml" and "not a regular file" in error.reason


def test_dangling_global_symlink_is_an_error(tmp_path: Path) -> None:
    (tmp_path / "a.yaml").write_text(SATELLITE_TEXT, encoding="utf-8")
    (tmp_path / "global.yaml").symlink_to(tmp_path / "missing.yaml")
    error = config_dir_error(tmp_path)
    assert error.path == tmp_path / "global.yaml" and "cannot read file" in error.reason


@pytest.mark.parametrize("name", ["Global.yaml", "GLOBAL.YAML", "global.YAML", "global.yml", "Global.yml"])
def test_misnamed_global_file_is_rejected(tmp_path: Path, name: str) -> None:
    (tmp_path / "a.yaml").write_text(SATELLITE_TEXT, encoding="utf-8")
    (tmp_path / name).write_text("blocked_domains: [light]\n", encoding="utf-8")
    error = config_dir_error(tmp_path)
    assert error.path == tmp_path / name and "misnamed global file" in error.reason


@pytest.mark.parametrize("name", ["b.YAML", "b.Yml", "b.yml"])
def test_satellite_suffix_is_case_insensitive(tmp_path: Path, name: str) -> None:
    (tmp_path / name).write_text(SATELLITE_TEXT, encoding="utf-8")
    assert [s.satellite for s in load_config_dir(tmp_path).satellites] == ["example"]


@pytest.mark.parametrize("name", ["b.yaml.bak", "b.yaml~", "notes.txt", "b"])
def test_foreign_file_is_rejected_not_skipped(tmp_path: Path, name: str) -> None:
    (tmp_path / "a.yaml").write_text(SATELLITE_TEXT, encoding="utf-8")
    (tmp_path / name).write_text(SATELLITE_TEXT, encoding="utf-8")
    error = config_dir_error(tmp_path)
    assert error.path == tmp_path / name and "not a configuration file" in error.reason


def test_dangling_satellite_symlink_and_yaml_directory_are_errors(tmp_path: Path) -> None:
    (tmp_path / "a.yaml").write_text(SATELLITE_TEXT, encoding="utf-8")
    (tmp_path / "b.yaml").symlink_to(tmp_path / "missing.yaml")
    assert config_dir_error(tmp_path).path == tmp_path / "b.yaml"
    (tmp_path / "b.yaml").unlink()
    (tmp_path / "c.yaml").mkdir()
    assert config_dir_error(tmp_path).path == tmp_path / "c.yaml"


def test_hidden_entries_and_plain_subdirectories_are_ignored(tmp_path: Path) -> None:
    (tmp_path / "a.yaml").write_text(SATELLITE_TEXT, encoding="utf-8")
    (tmp_path / ".hidden.yaml").write_text("not: [valid", encoding="utf-8")
    (tmp_path / ".gitkeep").write_text("", encoding="utf-8")
    (tmp_path / "nested").mkdir()
    (tmp_path / "nested" / "c.yaml").write_text("not even yaml: [", encoding="utf-8")
    assert [s.satellite for s in load_config_dir(tmp_path).satellites] == ["example"]


def test_mounted_configmap_layout_loads(tmp_path: Path) -> None:
    """A ConfigMap mount: visible names are links into ``..data``, which links to a timestamp directory."""
    stamp = tmp_path / "..2026_01_01_00_00_00.123456"
    stamp.mkdir()
    (stamp / "a.yaml").write_text(SATELLITE_TEXT, encoding="utf-8")
    (stamp / "global.yaml").write_text("guarded_label: example_guarded\n", encoding="utf-8")
    (tmp_path / "..data").symlink_to(stamp.name)
    (tmp_path / "a.yaml").symlink_to("..data/a.yaml")
    (tmp_path / "global.yaml").symlink_to("..data/global.yaml")
    config = load_config_dir(tmp_path)
    assert [s.satellite for s in config.satellites] == ["example"]
    assert config.global_config.guarded_label == "example_guarded"


def test_directory_without_satellites_is_allowed_only_on_request(tmp_path: Path) -> None:
    (tmp_path / "global.yaml").write_text("guarded_label: example_guarded\n", encoding="utf-8")
    assert config_dir_error(tmp_path).entry == "directory"
    assert load_config_dir(tmp_path, allow_no_satellites=True).satellites == ()


# ---- file content (G4, G8, G9) --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        (
            with_grants("  - &a {entity: light.example_ceiling}\n"),
            "anchors and aliases are not supported",
        ),
        (
            with_grants(
                "  - entity: light.example_ceiling\n    mode: &m control\n  - entity: light.example_o\n    mode: *m\n"
            ),
            "anchors and aliases are not supported",
        ),
        (HEADER + "grants: &a [*a]\n", "anchors and aliases are not supported"),
        (
            HEADER + "x: &a [*a, *a]\ngrants: []\n",
            "anchors and aliases are not supported",
        ),
        (
            with_grants("  - entity: light.example_ceiling\n    <<: {mode: read}\n    mode: control\n"),
            "merge keys",
        ),
        (
            with_grants(
                "  - button: example\n    name: A\n    service: rest_command.a\n    data: {<<: {x: 1}, x: 2}\n"
            ),
            "merge keys",
        ),
        (with_grants("  - !!set {light.example_ceiling}\n"), "explicit tag"),
        (HEADER + "grants: " + "[" * 100 + "]" * 100 + "\n", "nested deeper"),
        (HEADER + "grants: " + "[" * 800 + "]" * 800 + "\n", "nested"),
    ],
)
def test_yaml_features_that_hide_content_are_rejected(tmp_path: Path, content: str, reason: str) -> None:
    error = grant_error(tmp_path, content)
    assert reason in error.reason, str(error)


def test_oversized_file_is_rejected_unparsed(tmp_path: Path) -> None:
    padding = "# " + "x" * (1024 * 1024) + "\n"
    error = grant_error(tmp_path, SATELLITE_TEXT + padding)
    assert "larger than" in error.reason


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("010", "010"),
        ("0x1f", "0x1f"),
        ("0o17", "0o17"),
        ("1:30", "1:30"),
        ("1_0", "1_0"),
        ("no", "no"),
        ("yes", "yes"),
        ("on", "on"),
        ("off", "off"),
        ("y", "y"),
        ("2020-01-01", "2020-01-01"),
        ("10", 10),
        ("-3", -3),
        ("1.5", 1.5),
        ("1e3", 1000.0),
        ("true", True),
        ("False", False),
        ("null", None),
        ("~", None),
    ],
)
def test_data_scalars_follow_the_yaml_12_core_schema(tmp_path: Path, text: str, expected: object) -> None:
    path = tmp_path / "example.yaml"
    path.write_text(
        with_grants(f"  - button: example\n    name: A\n    service: rest_command.a\n    data: {{value: {text}}}\n"),
        encoding="utf-8",
    )
    grant_obj = load_satellite(path).grants[0]
    assert isinstance(grant_obj, ButtonGrant)
    value = grant_obj.data["value"]
    assert value == expected and type(value) is type(expected)


def test_yaml_one_one_booleans_are_rejected_by_strict_fields(tmp_path: Path) -> None:
    for tls in ("yes", "on", "'true'", "1"):
        error = grant_error(
            tmp_path, f"satellite: example\nbroker: {{host: broker.example.com, tls: {tls}}}\ngrants: []\n"
        )
        assert error.entry == "broker" and "tls" in error.reason


# ---- strict types (G7) ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "content",
    [
        "satellite: 123\nbroker: {host: broker.example.com}\ngrants: []\n",
        "satellite: true\nbroker: {host: broker.example.com}\ngrants: []\n",
        "satellite: example\nbroker: {host: broker.example.com, port: '1883'}\ngrants: []\n",
        "satellite: example\nbroker: {host: 12345}\ngrants: []\n",
        "satellite: example\nbroker: {host: broker.example.com, port: true}\ngrants: []\n",
        "satellite: example\nbroker: {host: broker.example.com}\nrate_limit: {count: '5', seconds: 60}\ngrants: []\n",
        "satellite: example\nbroker: {host: broker.example.com}\nrate_limit: {count: 5.0, seconds: 60}\ngrants: []\n",
        "satellite: example\nbroker: {host: broker.example.com}\nrate_limit: {count: true, seconds: 60}\ngrants: []\n",
        with_grants("  - entity: light.example_ceiling\n    name: 123\n"),
        with_grants("  - entity: light.example_ceiling\n    name: true\n"),
        with_grants("  - entity: light.example_ceiling\n    device: 7\n"),
        with_grants("  - entity: select.example_mode\n    mode: control\n    options: [1, 2]\n"),
        with_grants("  - entity: 12\n"),
    ],
)
def test_fields_do_not_coerce_operator_input(tmp_path: Path, content: str) -> None:
    error = grant_error(tmp_path, content)
    assert error.reason


def test_tls_decides_the_default_port_only_as_a_real_boolean() -> None:
    assert Broker.model_validate({"host": "broker.example.com", "tls": True}).port == 8883
    for tls in ("true", 1, "yes"):
        with pytest.raises(ValidationError):
            Broker.model_validate({"host": "broker.example.com", "tls": tls})


# ---- topic validity (G5) --------------------------------------------------------------------------------------------


def test_long_topic_prefix_is_a_grant_file_error_naming_the_satellite_file(tmp_path: Path) -> None:
    (tmp_path / "a.yaml").write_text(SATELLITE_TEXT, encoding="utf-8")
    (tmp_path / "global.yaml").write_text(f"topic_prefix: {'p' * 200}\n", encoding="utf-8")
    error = config_dir_error(tmp_path)
    assert error.path == tmp_path / "a.yaml" and "topic root" in error.reason and "global.yaml" in error.reason


def test_long_satellite_name_is_a_grant_file_error(tmp_path: Path) -> None:
    (tmp_path / "a.yaml").write_text(SATELLITE_TEXT.replace("example", "s" * 200), encoding="utf-8")
    assert "topic root" in config_dir_error(tmp_path).reason


def test_overlong_grant_id_and_button_key_are_errors(tmp_path: Path) -> None:
    (tmp_path / "a.yaml").write_text(with_grants(f"  - entity: light.{'a' * 260}\n"), encoding="utf-8")
    error = config_dir_error(tmp_path)
    assert "longer than 255" in error.reason and "light." in error.entry
    (tmp_path / "a.yaml").write_text(
        with_grants(f"  - button: {'b' * 260}\n    name: A\n    service: rest_command.a\n"), encoding="utf-8"
    )
    assert "longer than 255" in config_dir_error(tmp_path).reason
    (tmp_path / "a.yaml").write_text(
        with_grants(
            f"  - entity: remote.example_hub\n    mode: control\n    buttons:\n      {'k' * 260}: {{command: X}}\n"
        ),
        encoding="utf-8",
    )
    assert "longer than 255" in config_dir_error(tmp_path).reason


def test_long_but_valid_identifiers_stay_within_the_topic_limit(tmp_path: Path) -> None:
    (tmp_path / "global.yaml").write_text(f"topic_prefix: {'p' * 60}\n", encoding="utf-8")
    text = SATELLITE_TEXT.replace("example", "s" * 60).replace("grants: []", f"grants:\n  - entity: light.{'a' * 249}")
    (tmp_path / "a.yaml").write_text(text, encoding="utf-8")
    assert load_config_dir(tmp_path).satellites


# ---- blocks (G3) ----------------------------------------------------------------------------------------------------


def test_blocking_a_service_a_free_button_could_call_stays_valid(tmp_path: Path) -> None:
    path = tmp_path / "global.yaml"
    path.write_text("blocked_services: [light.toggle, lihgt.turn_on]\n", encoding="utf-8")
    assert load_global(path).blocks_service("light.toggle")
