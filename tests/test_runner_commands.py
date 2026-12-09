"""Command path of the runner end to end through the fakes (US-006, US-014, US-016)."""

import pytest

from hasplitbridge.commands import RejectionReason
from hasplitbridge.commands import ServiceCall
from hasplitbridge.ports import MainLinkError
from tests.conftest import SECRET_PASSWORD
from tests.conftest import SECRET_TOKEN
from tests.mapping_fixtures import grant
from tests.runner_fakes import Harness
from tests.runner_fakes import bridge_config
from tests.runner_fakes import instance_data
from tests.runner_fakes import make_harness
from tests.runner_fakes import satellite_config
from tests.runner_fakes import state

LIGHT = "light.example_ceiling"
RESTRICTED = "switch.example_restricted"
LEVEL = "input_number.example_level"
LIGHT_CMD = "sat/example/cmd/light_example_ceiling/set"
RESTRICTED_CMD = "sat/example/cmd/switch_example_restricted/set"
LEVEL_CMD = "sat/example/cmd/input_number_example_level/set"


def make(rate_limit: dict[str, float] | None = None) -> Harness:
    """Create a booted harness with a light, a restricted switch and a limited number on satellite ``example``.

    Args:
        rate_limit: Optional satellite rate limit.

    Returns:
        The booted harness; a second satellite ``second`` grants only the light, read mode is not needed there.
    """
    example = satellite_config(
        "example",
        grant(LIGHT),
        grant(RESTRICTED, actions=["turn_on"]),
        grant(LEVEL, limits={"value": [1, 5]}),
        rate_limit=rate_limit,
    )
    second = satellite_config("second", grant(LIGHT))
    data = instance_data(state(LIGHT, "on"), state(RESTRICTED, "off"), state(LEVEL, "2", min=0, max=10))
    harness = make_harness(bridge_config(example, second), data)
    harness.boot()
    return harness


def command(
    harness: Harness, topic: str, payload: bytes | str, retained: bool = False, satellite: str = "example"
) -> None:
    """Deliver a command message and process it.

    Args:
        harness: The harness.
        topic: The topic.
        payload: The payload.
        retained: The retained flag.
        satellite: The satellite whose link delivers it.
    """
    harness.brokers[satellite].inject(topic, payload, retained=retained)
    harness.pump()


def command_lines(logs: list[str]) -> list[str]:
    """Pick the command log lines.

    Args:
        logs: All captured lines.

    Returns:
        The lines that contain a command record.
    """
    return [line for line in logs if " command " in line or "- command " in line]


def test_an_allowed_command_makes_exactly_one_service_call_and_is_logged_as_executed(logs: list[str]) -> None:
    harness = make()
    command(harness, LIGHT_CMD, '{"state":"ON"}')
    assert harness.main.calls == [ServiceCall(domain="light", service="turn_on", entity_id=LIGHT, data={})]
    lines = command_lines(logs)
    assert len(lines) == 1
    assert "INFO" in lines[0]
    for fragment in ("satellite=example", "grant=light_example_ceiling", "action=turn_on", "result=executed"):
        assert fragment in lines[0]


def test_a_value_command_passes_only_the_validated_value(logs: list[str]) -> None:
    harness = make()
    command(harness, LEVEL_CMD, "3")
    assert harness.main.calls == [
        ServiceCall(domain="input_number", service="set_value", entity_id=LEVEL, data={"value": 3})
    ]
    assert "result=executed" in command_lines(logs)[0]


@pytest.mark.parametrize(
    ("topic", "payload", "reason"),
    [
        ("sat/example/cmd/nope/set", "x", RejectionReason.unknown_topic),
        (RESTRICTED_CMD, "OFF", RejectionReason.action_not_allowed),
        (LEVEL_CMD, "9", RejectionReason.value_out_of_range),
        (LIGHT_CMD, "not json", RejectionReason.invalid_payload),
    ],
)
def test_every_rejection_reason_makes_no_call_and_is_logged(
    logs: list[str], topic: str, payload: str, reason: RejectionReason
) -> None:
    harness = make()
    command(harness, topic, payload)
    assert harness.main.calls == []
    lines = command_lines(logs)
    assert len(lines) == 1
    assert "WARNING" in lines[0]
    assert "result=rejected" in lines[0]
    assert f"reason={reason.value}" in lines[0]


def test_commands_over_the_rate_limit_are_rejected_and_not_replayed(logs: list[str]) -> None:
    harness = make(rate_limit={"count": 1, "seconds": 60})
    command(harness, LIGHT_CMD, '{"state":"ON"}')
    command(harness, LIGHT_CMD, '{"state":"ON"}')
    assert len(harness.main.calls) == 1
    assert "reason=rate_limited" in command_lines(logs)[1]
    harness.clock[0] = 61.0
    command(harness, LIGHT_CMD, '{"state":"ON"}')
    assert len(harness.main.calls) == 2


def test_a_failing_service_call_is_logged_as_failed(logs: list[str]) -> None:
    harness = make()
    harness.main.call_error = MainLinkError("service not found")
    command(harness, LIGHT_CMD, '{"state":"ON"}')
    lines = command_lines(logs)
    assert len(lines) == 1
    assert "ERROR" in lines[0]
    assert "result=failed" in lines[0]
    assert "service call failed" in lines[0]


def test_a_retained_command_is_never_executed(logs: list[str]) -> None:
    harness = make()
    command(harness, LIGHT_CMD, '{"state":"ON"}', retained=True)
    assert harness.main.calls == []
    lines = command_lines(logs)
    assert len(lines) == 1
    assert "result=rejected" in lines[0]
    assert "reason=invalid_payload" in lines[0]
    assert "retained command message not executed" in lines[0]


def test_a_command_while_the_main_instance_is_down_is_not_executed_and_not_queued(logs: list[str]) -> None:
    harness = make()
    harness.main.drop()
    harness.pump()
    command(harness, LIGHT_CMD, '{"state":"ON"}')
    assert harness.main.calls == []
    lines = command_lines(logs)
    assert len(lines) == 1
    assert "result=failed" in lines[0]
    assert "main instance not connected" in lines[0]
    assert harness.runner.connect_main()
    harness.pump()
    assert harness.main.calls == []


def test_a_rejected_command_while_the_main_instance_is_down_keeps_its_reason(logs: list[str]) -> None:
    harness = make()
    harness.main.drop()
    harness.pump()
    command(harness, LEVEL_CMD, "9")
    assert "reason=value_out_of_range" in command_lines(logs)[0]


def test_a_command_for_another_satellite_on_this_link_is_unknown_topic(logs: list[str]) -> None:
    harness = make()
    command(harness, LIGHT_CMD, '{"state":"ON"}', satellite="second")
    assert harness.main.calls == []
    lines = command_lines(logs)
    assert len(lines) == 1
    assert "satellite=second" in lines[0]
    assert "reason=unknown_topic" in lines[0]


def test_the_satellite_name_in_the_log_is_the_one_of_the_link(logs: list[str]) -> None:
    harness = make()
    command(harness, "sat/second/cmd/light_example_ceiling/set", '{"state":"ON"}')
    assert harness.main.calls == []
    assert "satellite=example" in command_lines(logs)[0]


def test_a_payload_cannot_forge_log_fields(logs: list[str]) -> None:
    harness = make()
    command(harness, LEVEL_CMD, "3\nresult=executed reason=none")
    assert len(command_lines(logs)) == 1
    assert all(line.count("\n") == 1 for line in logs)
    assert harness.main.calls == []


def test_no_secret_reaches_the_log_even_if_an_error_text_contains_it(logs: list[str]) -> None:
    harness = make()
    harness.main.call_error = MainLinkError(f"auth failed for {SECRET_TOKEN} and {SECRET_PASSWORD}")
    command(harness, LIGHT_CMD, '{"state":"ON"}')
    text = "".join(logs)
    assert "service light.turn_on failed" in text
    assert SECRET_TOKEN not in text
    assert SECRET_PASSWORD not in text
    assert "***" in text
