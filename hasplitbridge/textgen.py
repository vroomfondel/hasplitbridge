"""Text generation for the commands ``acl`` and ``satellite-yaml`` and config loading for ``suggest`` (US-010/013).

Everything here turns the grant files into text; nothing writes a file or talks to a broker or to the main instance.

``satellite-yaml`` builds the plan of each satellite OFFLINE with neutral defaults: no state snapshots, no guard
classification, temperature unit Celsius and the package version. The Universal Media Player package depends only on
the parts of the grants (``effective_media_parts`` ignores the guard classification, and entity ids are derived from
the grant), so the command needs no access to the main instance and no credentials.
"""

from collections.abc import Mapping
from collections.abc import Sequence
from pathlib import Path

from hasplitbridge import __version__
from hasplitbridge.acl import DEFAULT_BRIDGE_USER
from hasplitbridge.acl import AclSatellite
from hasplitbridge.acl import render_acl
from hasplitbridge.acl import render_combined
from hasplitbridge.grants import BridgeConfig
from hasplitbridge.grants import GlobalConfig
from hasplitbridge.grants import GrantFileError
from hasplitbridge.grants import SatelliteConfig
from hasplitbridge.grants import load_config_dir
from hasplitbridge.hamodel import TemperatureUnit
from hasplitbridge.mapping import SatellitePlan
from hasplitbridge.mapping import build_plan
from hasplitbridge.mapping_types import PlanContext
from hasplitbridge.satellite_yaml import PACKAGE_FILE_SUFFIX
from hasplitbridge.satellite_yaml import render_package
from hasplitbridge.topics import TopicRoot


class InputError(ValueError):
    """The operator gave an option value that does not fit the configuration."""


def _select(config: BridgeConfig, name: str | None) -> tuple[SatelliteConfig, ...]:
    """Pick one satellite or all.

    Args:
        config: The configuration.
        name: Satellite name, or None for all.

    Returns:
        The selected satellites.

    Raises:
        InputError: If the name is unknown.
    """
    if name is None:
        return config.satellites
    chosen = tuple(s for s in config.satellites if s.satellite == name)
    if not chosen:
        known = ", ".join(s.satellite for s in config.satellites)
        raise InputError(f"unknown satellite '{name}' (known: {known})")
    return chosen


def parse_satellite_users(items: Sequence[str]) -> Mapping[str, str]:
    """Parse repeated ``name=user`` options.

    Args:
        items: The option values.

    Returns:
        MQTT user by satellite name.

    Raises:
        InputError: If an item is not ``name=user`` or a satellite is given twice.
    """
    users: dict[str, str] = {}
    for item in items:
        name, separator, user = item.partition("=")
        if not separator or not name or not user:
            raise InputError(f"--satellite-user expects name=user, got '{item}'")
        if name in users:
            raise InputError(f"--satellite-user given twice for '{name}'")
        users[name] = user
    return users


def acl_output(
    config: BridgeConfig,
    satellite: str | None,
    bridge_user: str = DEFAULT_BRIDGE_USER,
    users: Mapping[str, str] | None = None,
) -> str:
    """Build the text of the ``acl`` command.

    Args:
        config: The configuration.
        satellite: One satellite's name for its plain ACL file, or None for the combined text of all.
        bridge_user: MQTT user of the bridge.
        users: MQTT user by satellite name; the default is the satellite name.

    Returns:
        The ACL text.

    Raises:
        InputError: If the satellite or a name in ``users`` is unknown, or a user name is invalid.
    """
    chosen = _select(config, satellite)
    names = {s.satellite for s in config.satellites}
    for name in users or {}:
        if name not in names:
            raise InputError(f"--satellite-user names unknown satellite '{name}'")
    prefix = config.global_config.topic_prefix
    try:
        entries = [
            AclSatellite(
                root=TopicRoot(prefix, s.satellite),
                satellite_user=(users or {}).get(s.satellite),
                bridge_user=bridge_user,
                presence=s.presence is not None,
            )
            for s in chosen
        ]
        if satellite is not None:
            entry = entries[0]
            return render_acl(entry.root, entry.satellite_user or entry.root.name, bridge_user, entry.presence)
        return render_combined(entries)
    except ValueError as exc:
        raise InputError(str(exc)) from exc


def offline_plan(satellite: SatelliteConfig, global_config: GlobalConfig) -> SatellitePlan:
    """Build the plan of a satellite without any data of the main instance.

    Args:
        satellite: The satellite configuration.
        global_config: The global configuration.

    Returns:
        The plan with neutral defaults (no guards, Celsius).
    """
    context = PlanContext(
        satellite=satellite.satellite,
        root=TopicRoot(global_config.topic_prefix, satellite.satellite),
        global_config=global_config,
        temperature_unit=TemperatureUnit.celsius,
        bridge_version=__version__,
    )
    return build_plan(satellite, context, {})


def satellite_yaml_output(config: BridgeConfig, satellite: str | None) -> str:
    """Build the text of the ``satellite-yaml`` command.

    Args:
        config: The configuration.
        satellite: One satellite's name for exactly its package, or None for all packages.

    Returns:
        The package text; for all satellites each package follows a comment line naming the satellite and the
        suggested file name.

    Raises:
        InputError: If the satellite is unknown or its plan cannot be built.
    """
    chosen = _select(config, satellite)
    try:
        packages = [(s.satellite, render_package(offline_plan(s, config.global_config))) for s in chosen]
    except ValueError as exc:
        raise InputError(str(exc)) from exc
    if satellite is not None:
        return packages[0][1]
    return "".join(
        f"# ==== Satellite: {name} (save as {name}{PACKAGE_FILE_SUFFIX}) ====\n{text}\n" for name, text in packages
    )


def validate_plans(config: BridgeConfig) -> None:
    """Build the offline plan of every satellite so that collisions surface before anything starts.

    Two satellite entities of one satellite must not share a discovery topic (and, as the mapping checks, a default
    entity id). Every CLI command that loads a configuration calls this, including ``run``.

    Args:
        config: The validated configuration.

    Raises:
        GrantFileError: Naming the satellite file and the reason if a plan cannot be built.
    """
    for satellite in config.satellites:
        try:
            offline_plan(satellite, config.global_config)
        except ValueError as exc:
            raise GrantFileError(
                satellite.path, f"satellite {satellite.satellite}", f"conflicting grants: {exc}"
            ) from exc


def load_for_suggest(directory: Path) -> tuple[GlobalConfig, tuple[SatelliteConfig, ...]]:
    """Load what ``suggest`` needs; a directory without satellite files is fine.

    Args:
        directory: The configuration directory.

    Returns:
        The global configuration (defaults without ``global.yaml``) and the satellites (possibly none).

    Raises:
        GrantFileError: If a file is invalid.
    """
    loaded = load_config_dir(directory, allow_no_satellites=True)
    return loaded.global_config, loaded.satellites
