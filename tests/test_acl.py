"""Tests for the Mosquitto ACL generator."""

from pathlib import Path

import pytest

from hasplitbridge.acl import AclSatellite
from hasplitbridge.acl import render_acl
from hasplitbridge.acl import render_combined
from hasplitbridge.topics import TopicRoot

DATA = Path(__file__).parent / "data" / "acl"
"""Directory with the expected files."""

EXAMPLE = TopicRoot("sat", "example")
SECOND = TopicRoot("sat", "second_example")


def _expected(name: str) -> bytes:
    """Read an expected file.

    Args:
        name: File name below the data directory.

    Returns:
        The file content.
    """
    return (DATA / name).read_bytes()


def _users(text: str) -> dict[str, list[tuple[str, str]]]:
    """Parse ACL text into the topic lines per user.

    Args:
        text: ACL text.

    Returns:
        Mapping of user to a list of ``(access, topic)``.
    """
    users: dict[str, list[tuple[str, str]]] = {}
    current: list[tuple[str, str]] = []
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        words = line.split(" ")
        if words[0] == "user":
            current = users.setdefault(words[1], [])
        else:
            assert words[0] == "topic" and len(words) == 3
            current.append((words[1], words[2]))
    return users


@pytest.mark.parametrize("root", [EXAMPLE, SECOND], ids=lambda r: r.name)
def test_matches_expected_file(root: TopicRoot) -> None:
    """The output equals the stored file byte for byte.

    Args:
        root: Topic root of an example satellite.

    Raises:
        AssertionError: If the bytes differ.
    """
    assert render_acl(root, root.name, "bridge").encode() == _expected(f"{root.name}.acl")


def test_combined_matches_expected_file() -> None:
    """The combined output with default users equals the stored file.

    Raises:
        AssertionError: If the bytes differ.
    """
    text = render_combined([AclSatellite(EXAMPLE), AclSatellite(SECOND)])
    assert text.encode() == _expected("combined.acl")


def test_combined_empty_and_custom_users() -> None:
    """An empty list yields only the header; custom users are used.

    Raises:
        AssertionError: If the output is wrong.
    """
    assert render_combined([]).count("\n") == 1
    text = render_combined([AclSatellite(EXAMPLE, "sat_user", "mqtt_bridge")])
    assert set(_users(text)) == {"sat_user", "mqtt_bridge"}


def test_satellite_user_has_no_extra_access() -> None:
    """The satellite user writes only commands and status and reads only below its root.

    Raises:
        AssertionError: If an access is too broad.
    """
    for root in (EXAMPLE, SECOND, TopicRoot("home/x/sat", "example")):
        users = _users(render_acl(root, "satuser", "bridge"))
        lines = users["satuser"]
        assert sorted(lines) == sorted(
            [
                ("read", f"{root.root}/discovery/#"),
                ("read", f"{root.root}/state/#"),
                ("read", f"{root.root}/bridge/status"),
                ("write", f"{root.root}/cmd/#"),
                ("write", f"{root.root}/status"),
            ]
        )
        for access, topic in lines:
            assert topic.startswith(root.root + "/")
            if access != "read":
                assert access == "write"
                assert topic in (f"{root.root}/cmd/#", f"{root.root}/status")
        assert users["bridge"] == [("readwrite", f"{root.root}/#")]


def test_custom_multi_segment_prefix() -> None:
    """A multi-segment prefix is used in every topic line.

    Raises:
        AssertionError: If a line lacks the prefix.
    """
    root = TopicRoot("home/a/sat", "example")
    text = render_acl(root, "example", "bridge")
    topics = [line.split(" ")[2] for line in text.splitlines() if line.startswith("topic ")]
    assert len(topics) == 6
    assert all(t.startswith("home/a/sat/example/") or t == "home/a/sat/example/#" for t in topics)


def test_output_is_stable() -> None:
    """Repeated calls return the same text, ending with one newline.

    Raises:
        AssertionError: If the text varies.
    """
    first = render_acl(EXAMPLE, "example", "bridge")
    assert first == render_acl(EXAMPLE, "example", "bridge")
    assert first.endswith("\n") and not first.endswith("\n\n")


@pytest.mark.parametrize("bad", ["", " ", "a b", "a\tb", "a\nb", "a\x00b", "a\x1fb", "a\x7f", "a#", "#", "a+", "a\r"])
def test_invalid_user_names(bad: str) -> None:
    """Invalid user names are refused for both users.

    Args:
        bad: An invalid user name.

    Raises:
        AssertionError: If no ValueError is raised.
    """
    with pytest.raises(ValueError):
        render_acl(EXAMPLE, bad, "bridge")
    with pytest.raises(ValueError):
        render_acl(EXAMPLE, "example", bad)
    with pytest.raises(ValueError):
        render_combined([AclSatellite(EXAMPLE, bad)])


def test_equal_users_refused() -> None:
    """Satellite and bridge user must differ, also with defaults.

    Raises:
        AssertionError: If no ValueError is raised.
    """
    with pytest.raises(ValueError):
        render_acl(EXAMPLE, "same", "same")
    with pytest.raises(ValueError):
        render_combined([AclSatellite(TopicRoot("sat", "bridge"))])
