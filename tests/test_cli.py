"""Tests for the command line interface."""

import pytest
from typer.testing import CliRunner

from hasplitbridge.cli import app

COMMANDS: list[str] = ["run", "check", "acl", "suggest", "satellite-yaml"]
"""All commands of the CLI."""

runner = CliRunner()
"""Shared CLI test runner."""


def test_app_help() -> None:
    """The top-level help lists every command.

    Raises:
        AssertionError: If the help fails or misses a command.
    """
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    for command in COMMANDS:
        assert command in result.output


@pytest.mark.parametrize("command", COMMANDS)
def test_command_help(command: str) -> None:
    """Each command has a working help text that mentions ``--config``.

    Args:
        command: Command under test.

    Raises:
        AssertionError: If the help fails or does not mention ``--config``.
    """
    result = runner.invoke(app, [command, "--help"])
    assert result.exit_code == 0
    assert "--config" in result.output


@pytest.mark.parametrize("command", COMMANDS)
def test_command_requires_config(command: str) -> None:
    """Each command rejects a missing ``--config`` option.

    Args:
        command: Command under test.

    Raises:
        AssertionError: If the command does not fail with a usage error.
    """
    result = runner.invoke(app, [command])
    assert result.exit_code == 2
    assert "--config" in result.output
