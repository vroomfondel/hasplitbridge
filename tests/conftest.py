"""Shared fixtures: a clean environment and captured log output."""

import os
from collections.abc import Iterator

import pytest

from hasplitbridge.logsetup import configure_logging
from hasplitbridge.logsetup import reset_logging

SECRET_TOKEN = "example-token"
"""The invented main-instance token used by the tests."""

SECRET_PASSWORD = "example-password"
"""The invented broker password used by the tests."""


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Remove every variable of the bridge and of the developer's Home Assistant tooling from the environment.

    Args:
        monkeypatch: The pytest monkeypatch fixture.
    """
    for name in list(os.environ):
        if name.startswith(("HASPLITBRIDGE_", "HASS_")):
            monkeypatch.delenv(name)


@pytest.fixture
def logs() -> Iterator[list[str]]:
    """Capture all log output (debug level, secrets registered) as a list of lines.

    Yields:
        The list the sink appends to; after the test no line may contain a secret.
    """
    lines: list[str] = []
    configure_logging("DEBUG", False, [SECRET_TOKEN, SECRET_PASSWORD], lines.append)
    yield lines
    reset_logging()
    text = "".join(lines)
    assert SECRET_TOKEN not in text
    assert SECRET_PASSWORD not in text
