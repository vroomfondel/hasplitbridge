"""Command line interface of the bridge.

The command bodies are stubs for now: each one reports that it is not implemented yet and exits with code 2.
"""

from pathlib import Path
from typing import Annotated
from typing import NoReturn

import typer

NOT_IMPLEMENTED_EXIT_CODE: int = 2
"""Exit code returned by commands that are not implemented yet."""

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


def _not_implemented(command: str) -> NoReturn:
    """Report that a command is not implemented yet and exit.

    Args:
        command: Name of the command, used in the message.

    Raises:
        typer.Exit: Always, with exit code 2.
    """
    typer.echo(f"hasplitbridge {command}: not implemented yet", err=True)
    raise typer.Exit(code=NOT_IMPLEMENTED_EXIT_CODE)


@app.command(help="Run the bridge: mirror granted entities to the satellite and translate its commands.")
def run(config: ConfigDirOption) -> None:
    """Run the bridge service.

    Args:
        config: Directory containing the grant files.
    """
    _not_implemented("run")


@app.command(help="Validate the grant files and report problems without connecting to anything.")
def check(config: ConfigDirOption) -> None:
    """Validate the grant files.

    Args:
        config: Directory containing the grant files.
    """
    _not_implemented("check")


@app.command(help="Print the MQTT broker ACL that matches the grant files.")
def acl(config: ConfigDirOption) -> None:
    """Print the broker ACL derived from the grant files.

    Args:
        config: Directory containing the grant files.
    """
    _not_implemented("acl")


@app.command(help="Suggest grant file entries for the given entity ids or for all entities of an area.")
def suggest(
    config: ConfigDirOption,
    entity_ids: Annotated[list[str] | None, typer.Argument(help="Entity ids to suggest grants for.")] = None,
    area: Annotated[str | None, typer.Option("--area", help="Suggest grants for all entities of this area.")] = None,
) -> None:
    """Suggest grant file entries.

    Args:
        config: Directory containing the grant files.
        entity_ids: Entity ids to suggest grants for.
        area: Area whose entities should be suggested.
    """
    _not_implemented("suggest")


@app.command(name="satellite-yaml", help="Print the Home Assistant configuration for the satellite instance.")
def satellite_yaml(config: ConfigDirOption) -> None:
    """Print the satellite Home Assistant configuration derived from the grant files.

    Args:
        config: Directory containing the grant files.
    """
    _not_implemented("satellite-yaml")
