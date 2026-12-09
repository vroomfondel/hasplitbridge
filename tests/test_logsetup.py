"""Tests of the logging set-up: redaction, command lines, JSON mode."""

import json
import logging
from datetime import UTC
from datetime import datetime

from loguru import logger

from hasplitbridge.commands import CommandLogRecord
from hasplitbridge.commands import RejectionReason
from hasplitbridge.commands import Result
from hasplitbridge.logsetup import LogBudget
from hasplitbridge.logsetup import command_message
from hasplitbridge.logsetup import configure_logging
from hasplitbridge.logsetup import describe_error
from hasplitbridge.logsetup import log_command
from hasplitbridge.logsetup import redact
from hasplitbridge.logsetup import render_value
from hasplitbridge.logsetup import reset_logging
from tests.conftest import SECRET_PASSWORD
from tests.conftest import SECRET_TOKEN

RECORD = CommandLogRecord(
    time=datetime(2026, 12, 9, 12, 0, tzinfo=UTC),
    satellite="example",
    grant="light_example_ceiling",
    action="turn_on",
    value='{"state":"ON"}',
    result=Result.rejected,
    reason=RejectionReason.value_out_of_range,
    detail="value is outside the allowed range",
)


def test_redact_removes_every_registered_secret(logs: list[str]) -> None:
    assert redact(f"a {SECRET_TOKEN} b {SECRET_PASSWORD} c") == "a *** b *** c"
    assert describe_error(RuntimeError(f"bad {SECRET_TOKEN}")) == "RuntimeError: bad ***"


def test_the_patcher_redacts_messages_extras_and_exceptions(logs: list[str]) -> None:
    logger.bind(note=f"x {SECRET_TOKEN}").info(f"hello {SECRET_PASSWORD}")
    try:
        raise ValueError(f"inner {SECRET_TOKEN}")
    except ValueError:
        logger.opt(exception=True).error("failed")
    text = "".join(logs)
    assert SECRET_TOKEN not in text
    assert SECRET_PASSWORD not in text
    assert "hello ***" in text
    assert "ValueError: inner ***" in text
    assert "Traceback" not in text


def test_standard_library_records_of_the_libraries_are_redacted_and_forwarded(logs: list[str]) -> None:
    logging.getLogger("somestuff.hassstuff.client").warning("token %s rejected", SECRET_TOKEN)
    text = "".join(logs)
    assert "token *** rejected" in text
    assert SECRET_TOKEN not in text


def test_command_message_is_a_stable_key_value_line() -> None:
    assert command_message(RECORD.fields()) == (
        "command time=2026-12-09T12:00:00+00:00 satellite=example grant=light_example_ceiling action=turn_on "
        'value="{\\"state\\":\\"ON\\"}" result=rejected reason=value_out_of_range '
        'detail="value is outside the allowed range"'
    )


def test_values_are_quoted_when_needed_and_none_is_null() -> None:
    assert render_value(None) == "null"
    assert render_value("turn_on") == "turn_on"
    assert render_value("a b") == '"a b"'
    assert render_value("null") == '"null"'
    assert render_value("x\ny") == '"x\\ny"'


def test_json_mode_carries_the_fields_as_structured_extras() -> None:
    lines: list[str] = []
    configure_logging("INFO", True, [SECRET_TOKEN], lines.append)
    try:
        log_command(RECORD)
    finally:
        reset_logging()
    entry = json.loads(lines[0])
    extra = entry["record"]["extra"]
    assert extra["satellite"] == "example"
    assert extra["result"] == "rejected"
    assert extra["reason"] == "value_out_of_range"
    assert entry["record"]["level"]["name"] == "WARNING"
    assert "result=rejected" in entry["record"]["message"]


def test_the_level_filters_output() -> None:
    lines: list[str] = []
    configure_logging("WARNING", False, [], lines.append)
    try:
        logger.info("quiet")
        logger.warning("loud")
    finally:
        reset_logging()
    assert len(lines) == 1
    assert "loud" in lines[0]


def test_a_log_budget_allows_a_burst_refills_and_counts_what_it_suppressed() -> None:
    clock = [0.0]
    budget = LogBudget(2, 1.0, lambda: clock[0])
    assert [budget.allow() for _ in range(4)] == [(True, 0), (True, 0), (False, 0), (False, 0)]
    clock[0] = 1.0
    assert budget.allow() == (True, 2)
    assert budget.allow() == (False, 0)
    assert budget.take_suppressed() == 1
    assert budget.take_suppressed() == 0


def test_a_rejected_command_can_be_logged_at_debug() -> None:
    lines: list[str] = []
    configure_logging("DEBUG", False, [], lines.append)
    try:
        log_command(RECORD, rejected_level="DEBUG")
    finally:
        reset_logging()
    assert "| DEBUG " in lines[0]
