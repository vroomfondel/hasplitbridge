"""Command line interface of the bridge.

All five commands are implemented; ``run`` only loads the settings and the configuration and hands over to
:mod:`hasplitbridge.service`. Expected errors (invalid configuration, unreadable main instance) go to stderr with
exit code 1.
"""

from collections.abc import Mapping
from pathlib import Path
from typing import Annotated
from typing import NoReturn

import typer
from pydantic import ValidationError

from hasplitbridge.acl import DEFAULT_BRIDGE_USER
from hasplitbridge.check import check_config
from hasplitbridge.check import exit_code
from hasplitbridge.check import render_json
from hasplitbridge.check import render_report
from hasplitbridge.grants import BridgeConfig
from hasplitbridge.grants import EntityGrant
from hasplitbridge.grants import GlobalConfig
from hasplitbridge.grants import GrantFileError
from hasplitbridge.grants import load_config_dir
from hasplitbridge.ha_link import read_main_instance
from hasplitbridge.instance_view import MainInstanceError
from hasplitbridge.instance_view import MainInstanceView
from hasplitbridge.instance_view import view_from_data
from hasplitbridge.ports import MainLinkError
from hasplitbridge.service import run_service
from hasplitbridge.settings import BrokerCredentials
from hasplitbridge.settings import HaCredentials
from hasplitbridge.settings import Settings
from hasplitbridge.settings import SettingsError
from hasplitbridge.suggest import AreaLookupError
from hasplitbridge.suggest import has_unknown
from hasplitbridge.suggest import render_suggestions
from hasplitbridge.suggest import resolve_area
from hasplitbridge.suggest import suggest as suggest_entities
from hasplitbridge.textgen import InputError
from hasplitbridge.textgen import acl_output
from hasplitbridge.textgen import load_for_suggest
from hasplitbridge.textgen import parse_satellite_users
from hasplitbridge.textgen import satellite_yaml_output
from hasplitbridge.textgen import validate_plans

app = typer.Typer(
    name="hasplitbridge",
    help="Deny-by-default bridge that exposes granted Home Assistant entities to MQTT-only satellite instances.",
    no_args_is_help=True,
    add_completion=False,
)
"""The typer application behind the ``hasplitbridge`` console command."""

ConfigDirOption = Annotated[
    Path,
    typer.Option(
        "--config",
        help="Directory containing the grant files.",
        exists=True,
        file_okay=False,
        dir_okay=True,
        readable=True,
        resolve_path=True,
    ),
]
"""Required ``--config`` option: an existing directory holding the grant files."""


@app.command(help="Run the bridge: mirror granted entities to the satellite and translate its commands.")
def run(config: ConfigDirOption) -> None:
    """Run the bridge service until SIGINT or SIGTERM.

    Loads the configuration directory and the settings (an invalid file or a missing credential prevents the start
    and names the file or the variable), then hands over to :func:`hasplitbridge.service.run_service`.

    Args:
        config: Directory containing the grant files.
    """
    bridge = _load_config(config)
    try:
        settings = Settings()
    except ValidationError as exc:
        _fail("invalid settings: " + ", ".join(".".join(str(part) for part in error["loc"]) for error in exc.errors()))
    problems: list[str] = []
    ha: HaCredentials | None = None
    brokers: Mapping[str, BrokerCredentials] | None = None
    try:
        ha = settings.ha_credentials()
    except SettingsError as exc:
        problems.append(str(exc))
    try:
        brokers = settings.broker_credentials(tuple(sat.satellite for sat in bridge.satellites))
    except SettingsError as exc:
        problems.append(str(exc))
    if ha is None or brokers is None:
        _fail("; ".join(problems))
    run_service(bridge, settings, ha, brokers)


GENERAL_ERROR_EXIT_CODE: int = 1
"""Exit code of an expected error (invalid configuration, bad option, unreachable instance) or a failed check."""


def _fail(message: str) -> NoReturn:
    """Print an error to stderr and exit without a traceback.

    Args:
        message: The message; it never contains credentials.

    Raises:
        typer.Exit: Always, with exit code 1.
    """
    typer.echo(f"error: {message}", err=True)
    raise typer.Exit(code=GENERAL_ERROR_EXIT_CODE)


def _load_config(directory: Path) -> BridgeConfig:
    """Load the configuration directory, turning an invalid configuration into a clean error exit.

    Args:
        directory: The configuration directory.

    Returns:
        The validated configuration; collisions between the satellite entities of one satellite are rejected too.
    """
    try:
        loaded = load_config_dir(directory)
        validate_plans(loaded)
    except GrantFileError as exc:
        _fail(str(exc))
    return loaded


def _load_main_instance(global_config: GlobalConfig) -> MainInstanceView:
    """Read the main instance read-only: states, guard classification and areas.

    This is the single hook ``check`` and ``suggest`` use for the main instance; tests replace it. It connects, reads
    and closes; it never calls a service.

    Args:
        global_config: The global configuration (``guarded_label`` is needed for the guard classification).

    Returns:
        The read-only view.

    Raises:
        MainInstanceError: If the settings are invalid or incomplete, or the main instance cannot be read. The message
            names variables, never values.
    """
    try:
        settings = Settings()
    except ValidationError as exc:
        names = ", ".join(".".join(str(part) for part in error["loc"]) for error in exc.errors())
        raise MainInstanceError(f"invalid settings: {names}") from None
    try:
        data = read_main_instance(settings)
    except SettingsError as exc:
        raise MainInstanceError(str(exc)) from None
    except MainLinkError as exc:
        raise MainInstanceError(str(exc)) from None
    return view_from_data(data, global_config.guarded_label)


def _read_main_instance(global_config: GlobalConfig) -> MainInstanceView:
    """Call the loader hook and turn its expected errors into a clean error exit.

    Args:
        global_config: The global configuration.

    Returns:
        The read-only view.
    """
    try:
        return _load_main_instance(global_config)
    except MainInstanceError as exc:
        _fail(f"main instance: {exc}")


@app.command(
    help=(
        "Check the grants against the main instance (read-only, no service is called). Findings are 'problem' "
        "(always exit code 1) or 'notice' (reported, exit code 0 unless --strict). Problems: entity_missing, "
        "source_not_offered, activity_not_offered, option_not_offered, fan_mode_not_offered, preset_mode_not_offered, "
        "limit_exceeds_entity, limit_disjoint, action_unsupported, guarded_label_unknown. Notices: entity_unavailable, "
        "list_not_reported, guarded_controllable, guarded_display_only, blocked_action_dropped, "
        "block_matches_nothing, free_button_service_domain, free_button_target_unresolved, cover_class_unknown, "
        "cover_position_reaches_end."
    )
)
def check(
    config: ConfigDirOption,
    strict: Annotated[bool, typer.Option("--strict", help="Exit with code 1 on notices as well.")] = False,
    as_json: Annotated[bool, typer.Option("--json", help="Print machine-readable JSON instead of text.")] = False,
) -> None:
    """Check the grants against the main instance.

    Args:
        config: Directory containing the grant files.
        strict: Whether notices fail the check as well.
        as_json: Whether to print JSON.

    Raises:
        typer.Exit: With code 1 if the check fails or an expected error occurs.
    """
    loaded = _load_config(config)
    view = _read_main_instance(loaded.global_config)
    findings = check_config(
        loaded,
        view.snapshots,
        view.guards,
        guarded_label_known=view.guarded_label_known,
        device_classes=view.device_classes,
    )
    names = [satellite.satellite for satellite in loaded.satellites]
    typer.echo(render_json(findings, names) if as_json else render_report(findings, names), nl=False)
    code = exit_code(findings, strict)
    if code:
        raise typer.Exit(code=code)


@app.command(
    help=(
        "Print the Mosquitto ACL for the broker of every satellite (or of one with --satellite, as a plain file "
        "text). Writes nothing and contacts no broker."
    )
)
def acl(
    config: ConfigDirOption,
    satellite: Annotated[
        str | None, typer.Option("--satellite", help="Print only the ACL file of this satellite.")
    ] = None,
    bridge_user: Annotated[
        str, typer.Option("--bridge-user", help="MQTT user of the bridge on every broker.")
    ] = DEFAULT_BRIDGE_USER,
    satellite_user: Annotated[
        list[str] | None,
        typer.Option("--satellite-user", help="name=user: MQTT user of a satellite (default: its name). Repeatable."),
    ] = None,
) -> None:
    """Print the broker ACL derived from the grant files.

    Args:
        config: Directory containing the grant files.
        satellite: Print only this satellite's ACL file.
        bridge_user: MQTT user of the bridge.
        satellite_user: ``name=user`` pairs.
    """
    loaded = _load_config(config)
    try:
        text = acl_output(loaded, satellite, bridge_user, parse_satellite_users(satellite_user or []))
    except InputError as exc:
        _fail(str(exc))
    typer.echo(text, nl=False)


@app.command(
    help=(
        "Print ready-to-paste grant entries in mode read for the given entities and/or all entities of an area. "
        "Changes no file; only reads the main instance. Exit code 1 if an entity does not exist."
    )
)
def suggest(
    config: ConfigDirOption,
    entity_ids: Annotated[list[str] | None, typer.Argument(help="Entity ids to suggest grants for.")] = None,
    area: Annotated[str | None, typer.Option("--area", help="Suggest grants for all entities of this area.")] = None,
    satellite: Annotated[
        str | None, typer.Option("--satellite", help="Skip entities already granted in this satellite.")
    ] = None,
) -> None:
    """Suggest grant file entries.

    Args:
        config: Directory containing the grant files.
        entity_ids: Entity ids to suggest grants for.
        area: Area (name or id) whose entities should be suggested.
        satellite: Satellite whose existing grants are skipped.

    Raises:
        typer.Exit: With code 1 if an entity is unknown or an expected error occurs.
    """
    if not entity_ids and area is None:
        _fail("give at least one entity id or --area")
    try:
        global_config, satellites = load_for_suggest(config)
    except GrantFileError as exc:
        _fail(str(exc))
    granted: set[str] = set()
    if satellite is not None:
        chosen = [s for s in satellites if s.satellite == satellite]
        if not chosen:
            _fail(f"unknown satellite '{satellite}'")
        granted = {g.entity for g in chosen[0].grants if isinstance(g, EntityGrant)}
    view = _read_main_instance(global_config)
    area_ids: tuple[str, ...] = ()
    if area is not None:
        try:
            area_ids = resolve_area(area, view.entity_areas, view.area_names)
        except AreaLookupError as exc:
            _fail(str(exc))
    suggestions = suggest_entities(entity_ids or [], area_ids, view.snapshots, granted)
    typer.echo(render_suggestions(suggestions, global_config, satellite), nl=False)
    if has_unknown(suggestions):
        raise typer.Exit(code=GENERAL_ERROR_EXIT_CODE)


@app.command(
    name="satellite-yaml",
    help=(
        "Print the Universal Media Player package for each satellite (or for one with --satellite, redirectable "
        "into a file). Needs neither the main instance nor credentials."
    ),
)
def satellite_yaml(
    config: ConfigDirOption,
    satellite: Annotated[
        str | None, typer.Option("--satellite", help="Print only the package of this satellite.")
    ] = None,
) -> None:
    """Print the satellite Home Assistant configuration derived from the grant files.

    Args:
        config: Directory containing the grant files.
        satellite: Print only this satellite's package.
    """
    loaded = _load_config(config)
    try:
        text = satellite_yaml_output(loaded, satellite)
    except InputError as exc:
        _fail(str(exc))
    typer.echo(text, nl=False)
