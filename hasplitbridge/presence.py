"""Return path for presence: validate a position reported by a satellite and build the call that forwards it.

A satellite publishes the position of a tracker (typically the phone of its user) as a JSON object to
``<root>/presence/<tracker_id>``. The bridge accepts only trackers named in the satellite file, only the fixed numeric
fields of :data:`FIELDS` and only values inside their ranges, then re-serialises the object itself and has the main
instance publish it (``mqtt.publish``, retained) on ``<presence_topic_prefix>/<satellite>/<tracker_id>``. An MQTT
``device_tracker`` of the main instance reads that topic as its ``json_attributes_topic``.

The satellite never sends a state such as ``home`` or a zone: the main instance derives the zones from the
coordinates with its own zone definitions. No text of the satellite reaches the main instance, only numbers.

Trust: a satellite reports whatever it wants, so a position can be forged. It must never be a condition for anything
the bridge allows. The module is pure: no I/O, and nothing here logs a coordinate.
"""

import json
import math
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType

from hasplitbridge.commands import ServiceCall
from hasplitbridge.grants import GlobalConfig
from hasplitbridge.grants import SatelliteConfig
from hasplitbridge.grants import presence_main_topic
from hasplitbridge.topics import TopicRoot

MAX_PRESENCE_PAYLOAD_BYTES: int = 512
"""Largest accepted presence payload in bytes; a complete position needs far less."""

PRESENCE_QOS: int = 1
"""QoS the main instance publishes the position with."""


@dataclass(frozen=True)
class FieldSpec:
    """Range of one numeric field of a position.

    Attributes:
        minimum: Smallest accepted value (inclusive).
        maximum: Largest accepted value (inclusive).
        required: Whether a position without this field is rejected.
    """

    minimum: float
    maximum: float
    required: bool = False


FIELDS: Mapping[str, FieldSpec] = MappingProxyType(
    {
        "latitude": FieldSpec(-90.0, 90.0, required=True),
        "longitude": FieldSpec(-180.0, 180.0, required=True),
        "gps_accuracy": FieldSpec(0.0, 1_000_000.0),
        "altitude": FieldSpec(-1_000.0, 100_000.0),
        "vertical_accuracy": FieldSpec(0.0, 1_000_000.0),
        "course": FieldSpec(0.0, 360.0),
        "speed": FieldSpec(0.0, 1_000.0),
    }
)
"""The complete set of accepted fields (names as the Home Assistant companion app reports them) and their ranges."""


class PresenceReason(StrEnum):
    """Why a presence message was discarded; the complete, fixed set."""

    not_enabled = "not_enabled"
    unknown_tracker = "unknown_tracker"
    retained = "retained"
    invalid_payload = "invalid_payload"
    value_out_of_range = "value_out_of_range"
    rate_limited = "rate_limited"


@dataclass(frozen=True)
class PresenceRejection:
    """A discarded presence message.

    Attributes:
        tracker_id: The tracker id of the topic, None if the topic names none.
        reason: The reason from the fixed set.
        detail: Short fixed description; never contains a value of the message.
    """

    tracker_id: str | None
    reason: PresenceReason
    detail: str


@dataclass(frozen=True)
class PresenceAccepted:
    """A validated position that may be forwarded (after the rate limit).

    Attributes:
        tracker_id: The configured tracker.
        call: The fully determined ``mqtt.publish`` call on the main instance.
    """

    tracker_id: str
    call: ServiceCall


type PresenceDecision = PresenceAccepted | PresenceRejection
"""Outcome of deciding one presence message."""


class _DuplicateKeyError(ValueError):
    """A JSON object names a key twice."""


def _unique_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Build a JSON object and refuse duplicate keys.

    Args:
        pairs: The key/value pairs in document order.

    Returns:
        The object.

    Raises:
        _DuplicateKeyError: If a key occurs twice.
    """
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise _DuplicateKeyError(key)
        result[key] = value
    return result


def _refuse_constant(name: str) -> float:
    """Refuse the non-standard JSON constants ``NaN``, ``Infinity`` and ``-Infinity``.

    Args:
        name: The constant.

    Raises:
        ValueError: Always.
    """
    raise ValueError(name)


def _parse_object(payload: bytes) -> dict[str, object] | None:
    """Parse a payload as one flat JSON object.

    Args:
        payload: The raw payload.

    Returns:
        The object, or None if the payload is too long, not UTF-8, not JSON or not an object.
    """
    if len(payload) > MAX_PRESENCE_PAYLOAD_BYTES:
        return None
    try:
        parsed: object = json.loads(
            payload.decode("utf-8"), object_pairs_hook=_unique_pairs, parse_constant=_refuse_constant
        )
    except ValueError, RecursionError:
        return None
    if not isinstance(parsed, dict):
        return None
    return parsed


def _position(raw: Mapping[str, object]) -> dict[str, float] | PresenceReason:
    """Validate the fields of a position.

    Args:
        raw: The parsed JSON object.

    Returns:
        The position with every value as a float, or the reason it is refused.
    """
    if any(key not in FIELDS for key in raw):
        return PresenceReason.invalid_payload
    position: dict[str, float] = {}
    for name, spec in FIELDS.items():
        if name not in raw:
            if spec.required:
                return PresenceReason.invalid_payload
            continue
        value = raw[name]
        if isinstance(value, bool) or not isinstance(value, int | float):
            return PresenceReason.invalid_payload
        if isinstance(value, float) and not math.isfinite(value):
            return PresenceReason.invalid_payload
        if not spec.minimum <= value <= spec.maximum:
            return PresenceReason.value_out_of_range
        position[name] = float(value)
    return position


_DETAILS: Mapping[PresenceReason, str] = MappingProxyType(
    {
        PresenceReason.not_enabled: "satellite has no presence block",
        PresenceReason.unknown_tracker: "topic names no configured tracker",
        PresenceReason.retained: "retained presence message not forwarded",
        PresenceReason.invalid_payload: "payload is not a JSON object of the accepted numeric fields",
        PresenceReason.value_out_of_range: "a field is outside its range",
        PresenceReason.rate_limited: "rate limit of the tracker exceeded",
    }
)
"""Fixed description per reason."""


def rejection(tracker_id: str | None, reason: PresenceReason) -> PresenceRejection:
    """Build a rejection with the fixed description of its reason.

    Args:
        tracker_id: The tracker id of the topic, None if the topic names none.
        reason: The reason.

    Returns:
        The rejection.
    """
    return PresenceRejection(tracker_id=tracker_id, reason=reason, detail=_DETAILS[reason])


def decide_presence(
    satellite: SatelliteConfig,
    root: TopicRoot,
    global_config: GlobalConfig,
    topic: str,
    payload: bytes,
    retained: bool,
) -> PresenceDecision:
    """Decide one presence message of a satellite (before the rate limit).

    Args:
        satellite: The satellite whose broker delivered the message.
        root: Topic root of that satellite.
        global_config: The global configuration (``presence_topic_prefix``).
        topic: The received topic.
        payload: The raw payload.
        retained: Whether the broker delivered the message as retained (a stale position, never forwarded).

    Returns:
        The accepted position with its ``mqtt.publish`` call, or the rejection.
    """
    parsed = root.parse_presence(topic)
    tracker_id = None if parsed is None else parsed.tracker_id
    if satellite.presence is None:
        return rejection(tracker_id, PresenceReason.not_enabled)
    if tracker_id is None or not satellite.presence.has_tracker(tracker_id):
        return rejection(None, PresenceReason.unknown_tracker)
    if retained:
        return rejection(tracker_id, PresenceReason.retained)
    raw = _parse_object(payload)
    if raw is None:
        return rejection(tracker_id, PresenceReason.invalid_payload)
    position = _position(raw)
    if isinstance(position, PresenceReason):
        return rejection(tracker_id, position)
    call = ServiceCall(
        domain="mqtt",
        service="publish",
        entity_id=None,
        data={
            "topic": presence_main_topic(global_config, satellite.satellite, tracker_id),
            "payload": json.dumps(position, sort_keys=True, separators=(",", ":"), allow_nan=False),
            "qos": PRESENCE_QOS,
            "retain": True,
        },
    )
    return PresenceAccepted(tracker_id=tracker_id, call=call)
