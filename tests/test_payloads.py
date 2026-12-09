"""Tests of the strict payload decoding."""

import pytest

from hasplitbridge.payloads import MAX_PAYLOAD_BYTES
from hasplitbridge.payloads import PayloadError
from hasplitbridge.payloads import decode_text
from hasplitbridge.payloads import json_int
from hasplitbridge.payloads import parse_decimal
from hasplitbridge.payloads import parse_int
from hasplitbridge.payloads import parse_json_object
from hasplitbridge.payloads import parse_string
from hasplitbridge.payloads import parse_token


def test_decode_text_limits() -> None:
    assert decode_text("ä".encode()) == "ä"
    assert decode_text(b"x" * MAX_PAYLOAD_BYTES) == "x" * MAX_PAYLOAD_BYTES
    for payload in (b"x" * (MAX_PAYLOAD_BYTES + 1), b"\xff", b"a\x00b", b"\xc0\x80"):
        with pytest.raises(PayloadError):
            decode_text(payload)


def test_error_detail_never_contains_the_payload() -> None:
    with pytest.raises(PayloadError) as info:
        parse_int("secret-payload")
    assert "secret" not in info.value.detail


@pytest.mark.parametrize("text", ["0", "-0", "7", "-12", "9" * 20])
def test_parse_int_accepts(text: str) -> None:
    assert parse_int(text) == int(text)


@pytest.mark.parametrize(
    "text", ["", "+1", "01", "1.0", "1e1", " 1", "1 ", "1\n", "٣", "9" * 21, "--1", "0x1", "1_0", "NaN"]
)
def test_parse_int_rejects(text: str) -> None:
    with pytest.raises(PayloadError):
        parse_int(text)


@pytest.mark.parametrize("text", ["0", "-1", "21.5", "-0.25", "100"])
def test_parse_decimal_accepts(text: str) -> None:
    assert parse_decimal(text) == float(text)


@pytest.mark.parametrize(
    "text", ["", "1e3", "1E3", ".5", "5.", "+1", "1,5", "NaN", "inf", "Infinity", "1" * 40, "1.2.3", " 1"]
)
def test_parse_decimal_rejects(text: str) -> None:
    with pytest.raises(PayloadError):
        parse_decimal(text)


def test_parse_token_is_exact() -> None:
    assert parse_token("ON", frozenset({"ON", "OFF"})) == "ON"
    for text in ("on", "ON ", "ОN", ""):
        with pytest.raises(PayloadError):
            parse_token(text, frozenset({"ON", "OFF"}))


def test_parse_string() -> None:
    assert parse_string("Grüße 1") == "Grüße 1"
    for text in ("", "a\nb", "a\tb", "\x7f", "a" * 256, "\ud800", "a b"):
        with pytest.raises(PayloadError):
            parse_string(text)


def test_parse_json_object() -> None:
    assert dict(parse_json_object(' {"a": 1, "b": {"c": [1, 2.5]}} ')) == {"a": 1, "b": {"c": [1, 2.5]}}
    for text in (
        "[]",
        "1",
        "null",
        '"x"',
        "{",
        '{"a":1,"a":2}',
        '{"a":NaN}',
        '{"a":Infinity}',
        '{"a":1e999}',
        "{'a':1}",
        "[" * 3000,
    ):
        with pytest.raises(PayloadError):
            parse_json_object(text)


def test_json_int_rejects_everything_but_an_integer() -> None:
    assert json_int(5) == 5
    for value in (True, 5.0, "5", None, (5,), {"a": 5}):
        with pytest.raises(PayloadError):
            json_int(value)
