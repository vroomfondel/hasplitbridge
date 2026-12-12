"""Return path for presence: validation of reported positions and the runner path through the fakes."""

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from hasplitbridge.acl import render_acl
from hasplitbridge.commands import ServiceCall
from hasplitbridge.grants import GlobalConfig
from hasplitbridge.grants import GrantFileError
from hasplitbridge.grants import PresenceConfig
from hasplitbridge.grants import load_config_dir
from hasplitbridge.ports import MainLinkError
from hasplitbridge.presence import MAX_PRESENCE_PAYLOAD_BYTES
from hasplitbridge.presence import PresenceAccepted
from hasplitbridge.presence import PresenceReason
from hasplitbridge.presence import PresenceRejection
from hasplitbridge.presence import decide_presence
from hasplitbridge.topics import TopicRoot
from tests.mapping_fixtures import grant
from tests.runner_fakes import Harness
from tests.runner_fakes import bridge_config
from tests.runner_fakes import instance_data
from tests.runner_fakes import make_harness
from tests.runner_fakes import satellite_config
from tests.runner_fakes import state

LIGHT = "light.example_ceiling"
ROOT = TopicRoot("sat", "example")
TOPIC = "sat/example/presence/phone"
MAIN_TOPIC = "hasplitbridge/presence/example/phone"
POSITION = '{"latitude": 1.5, "longitude": -2.25, "gps_accuracy": 12}'
PRESENCE = {"trackers": [{"id": "phone"}]}
WITH = satellite_config("example", grant(LIGHT), presence=PRESENCE)
WITHOUT = satellite_config("example", grant(LIGHT))


def decide(payload: bytes | str, topic: str = TOPIC, retained: bool = False) -> PresenceAccepted | PresenceRejection:
    """Decide a message for the example satellite with a presence block.

    Args:
        payload: The payload.
        topic: The topic.
        retained: The retained flag.

    Returns:
        The decision.
    """
    raw = payload.encode() if isinstance(payload, str) else payload
    return decide_presence(WITH, ROOT, GlobalConfig(), topic, raw, retained)


def reason(payload: bytes | str, topic: str = TOPIC, retained: bool = False) -> PresenceReason:
    """Decide a message that must be rejected.

    Args:
        payload: The payload.
        topic: The topic.
        retained: The retained flag.

    Returns:
        The rejection reason.
    """
    decision = decide(payload, topic, retained)
    assert isinstance(decision, PresenceRejection)
    return decision.reason


def test_a_position_becomes_one_retained_publish_on_the_derived_main_topic() -> None:
    decision = decide(POSITION)
    assert isinstance(decision, PresenceAccepted)
    assert decision.tracker_id == "phone"
    assert decision.call.domain == "mqtt" and decision.call.service == "publish" and decision.call.entity_id is None
    assert decision.call.data["topic"] == MAIN_TOPIC
    assert decision.call.data["retain"] is True
    payload = decision.call.data["payload"]
    assert isinstance(payload, str)
    assert json.loads(payload) == {"latitude": 1.5, "longitude": -2.25, "gps_accuracy": 12.0}


def test_all_optional_fields_are_forwarded_as_numbers() -> None:
    decision = decide(
        '{"latitude":0,"longitude":0,"gps_accuracy":5,"altitude":-3.5,"vertical_accuracy":2,"course":360,"speed":0}'
    )
    assert isinstance(decision, PresenceAccepted)
    payload = decision.call.data["payload"]
    assert isinstance(payload, str)
    assert set(json.loads(payload)) == {
        "latitude",
        "longitude",
        "gps_accuracy",
        "altitude",
        "vertical_accuracy",
        "course",
        "speed",
    }


def test_the_main_topic_prefix_comes_from_the_global_configuration() -> None:
    config = GlobalConfig(presence_topic_prefix="example/where")
    decision = decide_presence(WITH, ROOT, config, TOPIC, POSITION.encode(), False)
    assert isinstance(decision, PresenceAccepted)
    assert decision.call.data["topic"] == "example/where/example/phone"


@pytest.mark.parametrize(
    "payload",
    [
        "",
        "home",
        '"home"',
        "[1, 2]",
        "{",
        b"\xff\xfe",
        '{"latitude": 1}',
        '{"longitude": 1}',
        '{"latitude": "1", "longitude": 2}',
        '{"latitude": true, "longitude": 2}',
        '{"latitude": null, "longitude": 2}',
        '{"latitude": [1], "longitude": 2}',
        '{"latitude": NaN, "longitude": 2}',
        '{"latitude": Infinity, "longitude": 2}',
        '{"latitude": 1, "latitude": 2, "longitude": 2}',
        '{"latitude": 1, "longitude": 2, "state": "home"}',
        '{"latitude": 1, "longitude": 2, "in_zones": ["zone.home"]}',
        '{"latitude": 1, "longitude": 2, "topic": "example"}',
        '{"latitude": 1, "longitude": 2, "source_type": "router"}',
        "[" * 400,
        '{"latitude": 1, "longitude": 2}' + " " * MAX_PRESENCE_PAYLOAD_BYTES,
    ],
)
def test_anything_but_the_fixed_numeric_fields_is_an_invalid_payload(payload: bytes | str) -> None:
    assert reason(payload) is PresenceReason.invalid_payload


@pytest.mark.parametrize(
    "payload",
    [
        '{"latitude": 90.01, "longitude": 0}',
        '{"latitude": -91, "longitude": 0}',
        '{"latitude": 0, "longitude": 180.5}',
        '{"latitude": 0, "longitude": -181}',
        '{"latitude": 0, "longitude": 0, "gps_accuracy": -1}',
        '{"latitude": 0, "longitude": 0, "course": 361}',
        '{"latitude": 0, "longitude": 0, "speed": -0.1}',
        '{"latitude": 0, "longitude": 0, "altitude": 1e9}',
        '{"latitude": 1e400, "longitude": 0}',
        '{"latitude": ' + "9" * 400 + ', "longitude": 0}',
    ],
)
def test_a_value_outside_its_range_is_rejected_not_clamped(payload: str) -> None:
    assert reason(payload) in {PresenceReason.value_out_of_range, PresenceReason.invalid_payload}


@pytest.mark.parametrize(
    "topic",
    [
        "sat/example/presence/other",
        "sat/example/presence/phone/extra",
        "sat/example/presence/",
        "sat/example/presence/Phone",
        "sat/second/presence/phone",
        "sat/example/presence/+",
    ],
)
def test_only_a_configured_tracker_is_accepted(topic: str) -> None:
    assert reason(POSITION, topic) is PresenceReason.unknown_tracker


def test_a_retained_position_is_stale_and_not_forwarded() -> None:
    assert reason(POSITION, retained=True) is PresenceReason.retained


def test_a_satellite_without_a_presence_block_may_report_nothing() -> None:
    decision = decide_presence(WITHOUT, ROOT, GlobalConfig(), TOPIC, POSITION.encode(), False)
    assert isinstance(decision, PresenceRejection)
    assert decision.reason is PresenceReason.not_enabled


def test_a_rejection_never_repeats_a_value_of_the_message() -> None:
    decision = decide('{"latitude": 12.345678, "longitude": 987}')
    assert isinstance(decision, PresenceRejection)
    assert "12.345678" not in decision.detail and "987" not in decision.detail


@pytest.mark.parametrize(
    "block",
    [
        {},
        {"trackers": []},
        {"trackers": [{"id": "Phone"}]},
        {"trackers": [{"id": "a/b"}]},
        {"trackers": [{"id": "phone"}, {"id": "phone"}]},
        {"trackers": [{"id": "phone", "topic": "homeassistant/x"}]},
        {"trackers": [{"id": "phone"}], "rate_limit": {"count": 0, "seconds": 60.0}},
        {"trackers": [{"id": "phone"}], "extra": 1},
    ],
)
def test_an_invalid_presence_block_is_refused(block: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        PresenceConfig.model_validate(block)


SATELLITE_FILE = """\
satellite: example
broker: {host: broker.example.com}
grants:
  - entity: light.example_ceiling
    mode: read
presence:
  trackers:
    - id: phone
"""


def test_the_loader_reads_the_presence_block(tmp_path: Path) -> None:
    (tmp_path / "example.yaml").write_text(SATELLITE_FILE)
    config = load_config_dir(tmp_path)
    presence = config.satellites[0].presence
    assert presence is not None and presence.has_tracker("phone") and not presence.has_tracker("other")


@pytest.mark.parametrize("blocked", ["blocked_domains: [mqtt]", "blocked_services: [mqtt.publish]"])
def test_presence_is_refused_while_mqtt_publish_is_globally_blocked(tmp_path: Path, blocked: str) -> None:
    (tmp_path / "example.yaml").write_text(SATELLITE_FILE)
    (tmp_path / "global.yaml").write_text(blocked + "\n")
    with pytest.raises(GrantFileError, match="mqtt.publish"):
        load_config_dir(tmp_path)


def test_a_broken_presence_block_names_the_entry(tmp_path: Path) -> None:
    (tmp_path / "example.yaml").write_text(SATELLITE_FILE + "    - id: phone\n")
    with pytest.raises(GrantFileError, match="presence"):
        load_config_dir(tmp_path)


def test_the_acl_lets_the_satellite_write_presence_only_when_enabled() -> None:
    assert "presence" not in render_acl(ROOT, "example", "bridge")
    text = render_acl(ROOT, "example", "bridge", presence=True)
    assert "topic write sat/example/presence/#\n" in text.split("user bridge")[0]


def make(presence: dict[str, object] | None = None, enabled: bool = True) -> Harness:
    """Create a booted harness with satellite ``example`` (presence optional) and ``second`` (no presence).

    Args:
        presence: The presence block of ``example``; the default has the tracker ``phone``.
        enabled: Whether ``example`` has a presence block at all.

    Returns:
        The booted harness.
    """
    block = (presence or PRESENCE) if enabled else None
    example = satellite_config("example", grant(LIGHT), presence=block)
    second = satellite_config("second", grant(LIGHT))
    harness = make_harness(bridge_config(example, second), instance_data(state(LIGHT, "on")))
    harness.boot()
    return harness


def report(harness: Harness, payload: str = POSITION, topic: str = TOPIC, retained: bool = False) -> None:
    """Deliver a presence message on the link of ``example`` and process it.

    Args:
        harness: The harness.
        payload: The payload.
        topic: The topic.
        retained: The retained flag.
    """
    harness.brokers["example"].inject(topic, payload, retained=retained)
    harness.pump()


def test_the_runner_forwards_a_position_with_exactly_one_call(logs: list[str]) -> None:
    harness = make()
    report(harness)
    assert len(harness.main.calls) == 1
    call = harness.main.calls[0]
    assert isinstance(call, ServiceCall)
    assert (call.domain, call.service, call.data["topic"]) == ("mqtt", "publish", MAIN_TOPIC)
    assert not any("1.5" in line or "-2.25" in line for line in logs)


def test_the_runner_subscribes_presence_only_for_a_satellite_that_has_it() -> None:
    harness = make()
    assert "sat/example/presence/#" in harness.brokers["example"].subscriptions
    assert "sat/second/presence/#" not in harness.brokers["second"].subscriptions


def test_the_runner_rejects_and_logs_without_calling(logs: list[str]) -> None:
    harness = make()
    report(harness, '{"latitude": 99.125, "longitude": 0}')
    report(harness, POSITION, topic="sat/example/presence/other")
    report(harness, POSITION, retained=True)
    assert harness.main.calls == []
    text = "\n".join(logs)
    assert "value_out_of_range" in text and "unknown_tracker" in text and "retained" in text
    assert "99.125" not in text


def test_a_satellite_without_presence_cannot_report(logs: list[str]) -> None:
    harness = make(enabled=False)
    report(harness)
    assert harness.main.calls == []


def test_presence_is_rate_limited_per_tracker(logs: list[str]) -> None:
    harness = make({"trackers": [{"id": "phone"}, {"id": "watch"}], "rate_limit": {"count": 2, "seconds": 60.0}})
    for _ in range(4):
        report(harness)
    report(harness, topic="sat/example/presence/watch")
    assert len(harness.main.calls) == 3
    assert any("rate_limited" in line for line in logs)


def test_a_position_is_dropped_while_the_main_instance_is_down(logs: list[str]) -> None:
    harness = make()
    harness.main.drop()
    harness.pump()
    report(harness)
    assert harness.main.calls == []


def test_a_failed_publish_is_logged_and_not_retried(logs: list[str]) -> None:
    harness = make()
    harness.main.call_error = MainLinkError("example failure")
    report(harness)
    assert harness.main.calls == []
    assert any("presence phone failed" in line for line in logs)


def test_presence_never_reaches_the_command_path(logs: list[str]) -> None:
    harness = make()
    report(harness, '{"state":"ON"}', topic="sat/example/presence/light_example_ceiling")
    assert harness.main.calls == []
    assert not any(" command " in line for line in logs)
