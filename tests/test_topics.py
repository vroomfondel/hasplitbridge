"""Tests for the topic schema."""

import pytest

from hasplitbridge.topics import MAX_TOPIC_LENGTH
from hasplitbridge.topics import PAYLOAD_OFFLINE
from hasplitbridge.topics import PAYLOAD_ONLINE
from hasplitbridge.topics import CommandTopic
from hasplitbridge.topics import Component
from hasplitbridge.topics import DiscoveryTopic
from hasplitbridge.topics import StateTopic
from hasplitbridge.topics import TopicRoot

ROOT = TopicRoot("sat", "example")
"""Root used by most tests."""

BAD_SEGMENTS: list[str] = ["", "A", "a b", "a+b", "a#", "a\x00b", "a$b", "a/b", "a\n", "ä", "a-b"]
"""Values that are invalid as grant id or channel."""


def test_payload_constants() -> None:
    """Payload constants are the documented strings.

    Raises:
        AssertionError: If a constant differs.
    """
    assert PAYLOAD_ONLINE == "online"
    assert PAYLOAD_OFFLINE == "offline"


def test_builders() -> None:
    """Every builder returns the documented topic.

    Raises:
        AssertionError: If a topic differs.
    """
    assert ROOT.root == "sat/example"
    assert ROOT.discovery_prefix == "sat/example/discovery"
    assert ROOT.discovery_config(Component.LIGHT, "Light_1-a") == "sat/example/discovery/light/Light_1-a/config"
    assert ROOT.state("g_1", "power") == "sat/example/state/g_1/power"
    assert ROOT.command("g_1", "power") == "sat/example/cmd/g_1/power"
    assert ROOT.bridge_status == "sat/example/bridge/status"
    assert ROOT.satellite_status == "sat/example/status"
    assert ROOT.presence("phone") == "sat/example/presence/phone"
    assert ROOT.filter_presence == "sat/example/presence/#"
    assert ROOT.filter_commands == "sat/example/cmd/#"
    assert ROOT.filter_satellite_status == "sat/example/status"
    assert ROOT.filter_discovery == "sat/example/discovery/#"
    assert ROOT.filter_state == "sat/example/state/#"


def test_multi_segment_prefix() -> None:
    """A prefix with several segments is accepted.

    Raises:
        AssertionError: If the root or a topic differs.
    """
    root = TopicRoot("home/a-b/sat", "second_example")
    assert root.command("g", "c") == "home/a-b/sat/second_example/cmd/g/c"
    assert root.parse_command("home/a-b/sat/second_example/cmd/g/c") == CommandTopic("g", "c")
    assert ROOT.parse_command("home/a-b/sat/second_example/cmd/g/c") is None


@pytest.mark.parametrize(
    "prefix", ["", "/sat", "sat/", "sat//x", "Sat", "sa t", "sat+", "#", "sat\x00", "$sat", "sat\n", "s.t"]
)
def test_invalid_prefix(prefix: str) -> None:
    """Invalid prefixes are refused.

    Args:
        prefix: An invalid prefix.

    Raises:
        AssertionError: If no ValueError is raised.
    """
    with pytest.raises(ValueError):
        TopicRoot(prefix, "example")


@pytest.mark.parametrize("name", ["", "Example", "a-b", "a b", "a/b", "a+", "#", "a\x00", "$a", "a\n", "a/"])
def test_invalid_name(name: str) -> None:
    """Invalid satellite names are refused.

    Args:
        name: An invalid name.

    Raises:
        AssertionError: If no ValueError is raised.
    """
    with pytest.raises(ValueError):
        TopicRoot("sat", name)


def test_root_too_long() -> None:
    """An over-long root is refused.

    Raises:
        AssertionError: If no ValueError is raised.
    """
    with pytest.raises(ValueError):
        TopicRoot("sat", "a" * MAX_TOPIC_LENGTH)


@pytest.mark.parametrize("bad", BAD_SEGMENTS)
def test_builders_reject_bad_segments(bad: str) -> None:
    """Builders refuse invalid grant ids, channels and object ids.

    Args:
        bad: An invalid segment.

    Raises:
        AssertionError: If no ValueError is raised.
    """
    with pytest.raises(ValueError):
        ROOT.command(bad, "c")
    with pytest.raises(ValueError):
        ROOT.command("g", bad)
    with pytest.raises(ValueError):
        ROOT.state(bad, "c")
    with pytest.raises(ValueError):
        ROOT.state("g", bad)
    if bad not in ("a-b", "A"):
        with pytest.raises(ValueError):
            ROOT.discovery_config(Component.SWITCH, bad)


def test_round_trips() -> None:
    """Parsers invert the builders for every component.

    Raises:
        AssertionError: If a round trip fails.
    """
    assert ROOT.parse_command(ROOT.command("g_1", "set_2")) == CommandTopic("g_1", "set_2")
    assert ROOT.parse_state(ROOT.state("g_1", "set_2")) == StateTopic("g_1", "set_2")
    for component in Component:
        topic = ROOT.discovery_config(component, "Obj-1_x")
        assert ROOT.parse_discovery_config(topic) == DiscoveryTopic(component, "Obj-1_x")


def _common_bad_topics(kind: str, tail: str) -> dict[str, str]:
    """Build rejected topics shared by all parsers.

    Args:
        kind: The first segment below the root (``cmd``, ``state``, ``discovery``).
        tail: A valid remainder after the kind segment.

    Returns:
        Mapping of case name to rejected topic.
    """
    good = f"sat/example/{kind}/{tail}"
    return {
        "other_satellite": f"sat/other/{kind}/{tail}",
        "different_prefix": f"foo/example/{kind}/{tail}",
        "longer_prefix": f"x/sat/example/{kind}/{tail}",
        "string_prefix_of_root": f"sat/example2/{kind}/{tail}",
        "no_root": f"{kind}/{tail}",
        "missing_segment": good.rsplit("/", 1)[0],
        "extra_segment": good + "/extra",
        "empty_segment": good.replace("/", "//", 3).replace("//", "/", 2),
        "trailing_slash": good + "/",
        "leading_slash": "/" + good,
        "wildcard_plus": good.replace(tail.split("/")[0], "+", 1),
        "wildcard_hash": good.rsplit("/", 1)[0] + "/#",
        "upper_case_root": good.replace("example", "Example"),
        "space": good + " x",
        "nul": good + "\x00",
        "newline": good + "\n",
        "dollar": good.replace(tail.split("/")[0], "$x", 1),
        "wrong_kind": good.replace(f"/{kind}/", "/other/", 1),
        "too_long": good + "a" * MAX_TOPIC_LENGTH,
        "empty": "",
        "root_only": "sat/example",
        "root_slash": "sat/example/",
    }


@pytest.mark.parametrize("case", sorted(_common_bad_topics("cmd", "g/c")))
def test_parse_command_rejects(case: str) -> None:
    """The command parser rejects malformed topics.

    Args:
        case: Name of the rejection case.

    Raises:
        AssertionError: If a topic is accepted.
    """
    assert ROOT.parse_command(_common_bad_topics("cmd", "g/c")[case]) is None


@pytest.mark.parametrize("case", sorted(_common_bad_topics("state", "g/c")))
def test_parse_state_rejects(case: str) -> None:
    """The state parser rejects malformed topics.

    Args:
        case: Name of the rejection case.

    Raises:
        AssertionError: If a topic is accepted.
    """
    assert ROOT.parse_state(_common_bad_topics("state", "g/c")[case]) is None


@pytest.mark.parametrize("case", sorted(_common_bad_topics("discovery", "light/obj/config")))
def test_parse_discovery_rejects(case: str) -> None:
    """The discovery parser rejects malformed topics.

    Args:
        case: Name of the rejection case.

    Raises:
        AssertionError: If a topic is accepted.
    """
    assert ROOT.parse_discovery_config(_common_bad_topics("discovery", "light/obj/config")[case]) is None


def test_parsers_do_not_cross_accept() -> None:
    """A topic of one kind is never accepted by another parser.

    Raises:
        AssertionError: If a parser accepts a foreign topic.
    """
    assert ROOT.parse_command(ROOT.state("g", "c")) is None
    assert ROOT.parse_state(ROOT.command("g", "c")) is None
    assert ROOT.parse_command(ROOT.bridge_status) is None
    assert ROOT.parse_command(ROOT.satellite_status) is None
    assert ROOT.parse_command("sat/example/presence/g/c") is None
    assert ROOT.parse_discovery_config(ROOT.command("g", "c")) is None


@pytest.mark.parametrize("bad_id", [b for b in BAD_SEGMENTS if "/" not in b and b])
def test_parse_rejects_bad_characters(bad_id: str) -> None:
    """Parsers reject characters outside the allowed sets in each segment.

    Args:
        bad_id: An invalid segment without slash.

    Raises:
        AssertionError: If a topic is accepted.
    """
    if bad_id != "a-b":
        assert ROOT.parse_command(f"sat/example/cmd/{bad_id}/c") is None
        assert ROOT.parse_command(f"sat/example/cmd/g/{bad_id}") is None
        assert ROOT.parse_state(f"sat/example/state/{bad_id}/c") is None
        if bad_id != "A":
            assert ROOT.parse_discovery_config(f"sat/example/discovery/light/{bad_id}/config") is None
    else:
        assert ROOT.parse_command("sat/example/cmd/a-b/c") is None
        assert ROOT.parse_state("sat/example/state/g/a-b") is None


def test_discovery_unknown_component_and_config_suffix() -> None:
    """Unknown components and a wrong last segment are rejected.

    Raises:
        AssertionError: If a topic is accepted.
    """
    assert ROOT.parse_discovery_config("sat/example/discovery/media_player/x/config") is None
    assert ROOT.parse_discovery_config("sat/example/discovery/Light/x/config") is None
    assert ROOT.parse_discovery_config("sat/example/discovery/light/x/state") is None
    assert ROOT.parse_discovery_config("sat/example/discovery/light/x/config") is not None


def test_max_length_boundary() -> None:
    """A topic exactly at the cap is parsed, one character more is not.

    Raises:
        AssertionError: If the boundary is wrong.
    """
    head = "sat/example/cmd/"
    channel = "c" * (MAX_TOPIC_LENGTH - len(head) - 2)
    assert ROOT.parse_command(f"{head}g/{channel}") == CommandTopic("g", channel)
    assert ROOT.parse_command(f"{head}g/{channel}c") is None
