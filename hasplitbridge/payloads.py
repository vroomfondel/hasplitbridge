"""Strict decoding of the raw bytes of a satellite message (pure: no I/O).

A satellite is untrusted and may publish arbitrary bytes. Every function here either returns a value of a fixed type
or raises :class:`PayloadError`; nothing is repaired, trimmed, clamped or case-folded. Payload formats:

* Plain-text payloads (tokens such as ``ON``, option strings, plain numbers) are compared exactly. Surrounding
  whitespace, other case, a trailing newline or a sign other than ``-`` make the payload invalid.
* Plain numbers are ASCII decimals (``-?(0|[1-9][0-9]*)`` plus an optional ``.[0-9]+`` for decimals). Exponents,
  ``NaN``, ``Infinity``, a leading ``+`` or ``.5`` are invalid. A decimal ``21.0`` is not an integer.
* JSON payloads are one object with unique keys. Numbers are JSON numbers: a string is never accepted where a number
  is expected, a number never where a string is expected, and ``true`` is not a number.
"""

import json
import math
import re
from collections.abc import Mapping
from typing import NoReturn

from hasplitbridge.grants import JsonValue

MAX_PAYLOAD_BYTES = 4096
"""Largest accepted payload in bytes; anything larger is invalid without being decoded."""

MAX_TEXT_LENGTH = 255
"""Longest accepted plain-text value (an option, a mode) in characters."""

_MAX_INT_CHARS = 20
_MAX_DECIMAL_CHARS = 32
_INT = re.compile(r"-?(?:0|[1-9][0-9]*)")
_DECIMAL = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?")


class PayloadError(ValueError):
    """A payload is not valid for the channel it was received on.

    Attributes:
        detail: Short fixed description without any payload content.
    """

    def __init__(self, detail: str) -> None:
        """Create the error.

        Args:
            detail: Short fixed description without any payload content.
        """
        super().__init__(detail)
        self.detail = detail


def decode_text(payload: bytes) -> str:
    """Decode a payload as UTF-8 text.

    Args:
        payload: The raw bytes.

    Returns:
        The text.

    Raises:
        PayloadError: If the payload is over-long, not valid UTF-8 or contains a NUL character.
    """
    if len(payload) > MAX_PAYLOAD_BYTES:
        raise PayloadError("payload too large")
    try:
        text = payload.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise PayloadError("payload is not valid UTF-8") from exc
    if "\x00" in text:
        raise PayloadError("payload contains NUL")
    return text


def parse_token(text: str, tokens: frozenset[str]) -> str:
    """Accept exactly one of the given tokens.

    Args:
        text: The decoded payload.
        tokens: The accepted tokens.

    Returns:
        The token.

    Raises:
        PayloadError: If the text is not exactly one of the tokens.
    """
    if text not in tokens:
        raise PayloadError("payload is not an accepted token")
    return text


def parse_int(text: str) -> int:
    """Parse a plain ASCII integer.

    Args:
        text: The decoded payload.

    Returns:
        The integer.

    Raises:
        PayloadError: If the text is not a plain integer.
    """
    if len(text) > _MAX_INT_CHARS or _INT.fullmatch(text) is None:
        raise PayloadError("payload is not a plain integer")
    return int(text)


def parse_decimal(text: str) -> float:
    """Parse a plain ASCII decimal number.

    Args:
        text: The decoded payload.

    Returns:
        The finite number.

    Raises:
        PayloadError: If the text is not a plain finite decimal.
    """
    if len(text) > _MAX_DECIMAL_CHARS or _DECIMAL.fullmatch(text) is None:
        raise PayloadError("payload is not a plain decimal number")
    value = float(text)
    if not math.isfinite(value):
        raise PayloadError("payload is not a finite number")
    return value


def parse_string(text: str) -> str:
    """Accept a printable string of 1 to :data:`MAX_TEXT_LENGTH` characters, unchanged.

    Args:
        text: The decoded payload.

    Returns:
        The same string.

    Raises:
        PayloadError: If the string is empty, too long or contains control or other non-printable characters.
    """
    if not text or len(text) > MAX_TEXT_LENGTH or not text.isprintable():
        raise PayloadError("payload is not a printable string")
    return text


def is_valid_string(text: str) -> bool:
    """Tell whether :func:`parse_string` would accept a string; the one predicate for sendable and advertised choices.

    Args:
        text: Any string, for example an option of the main instance or an entry of a grant list.

    Returns:
        True if the string is printable and 1 to :data:`MAX_TEXT_LENGTH` characters long.
    """
    try:
        parse_string(text)
    except PayloadError:
        return False
    return True


def _unique_pairs(pairs: list[tuple[str, JsonValue]]) -> Mapping[str, JsonValue]:
    """Build a JSON object and reject duplicate keys.

    Args:
        pairs: The key/value pairs in document order.

    Returns:
        The object.

    Raises:
        ValueError: If a key occurs twice.
    """
    result: dict[str, JsonValue] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _reject_constant(name: str) -> NoReturn:
    """Reject the non-standard constants ``NaN``, ``Infinity`` and ``-Infinity``.

    Args:
        name: The constant as written in the document.

    Raises:
        ValueError: Always.
    """
    raise ValueError(f"constant {name} is not allowed")


def _parse_float(text: str) -> float:
    """Parse a JSON number with fraction or exponent and reject overflow to infinity.

    Args:
        text: The number as written.

    Returns:
        The finite float.

    Raises:
        ValueError: If the value is not finite.
    """
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("number is not finite")
    return value


def parse_json_object(text: str) -> Mapping[str, JsonValue]:
    """Parse a JSON document that must be one object with unique keys and finite numbers.

    Args:
        text: The decoded payload.

    Returns:
        The object; arrays are lists inside it.

    Raises:
        PayloadError: If the text is not valid JSON, not an object, has duplicate keys, contains ``NaN`` or
            ``Infinity``, a number that overflows, or is nested too deeply.
    """
    try:
        value: object = json.loads(
            text, object_pairs_hook=_unique_pairs, parse_constant=_reject_constant, parse_float=_parse_float
        )
    except (ValueError, RecursionError) as exc:
        raise PayloadError("payload is not a valid JSON document") from exc
    if not isinstance(value, Mapping):
        raise PayloadError("payload is not a JSON object")
    return {str(key): item for key, item in value.items()}


def json_int(value: JsonValue) -> int:
    """Require a JSON integer (not a boolean, not a float, not a string).

    Args:
        value: A parsed JSON value.

    Returns:
        The integer.

    Raises:
        PayloadError: If the value is not an integer.
    """
    if type(value) is not int:
        raise PayloadError("value is not a JSON integer")
    return value
