"""Command decision: a satellite message becomes a fully determined service call or a rejection (pure).

This is the only thing between the untrusted bytes of a satellite and a Home Assistant service call, so the rules are
few and strict:

* The service, the target entity and every fixed service-data key come from the grant and the fixed tables of
  ``grants.py`` and this module, never from the message. The message supplies exactly one thing: the VALUE of the
  action of the channel it arrived on, validated against a fixed type (see ``payloads.py`` for the formats).
* A command outside the grant is rejected whole: never clamped, reinterpreted or partially executed. A light command
  with several fields is accepted only if EVERY field is allowed and in range.
* Rejection order when several things are wrong: ``unknown_topic``, then ``invalid_payload`` (format, type, unknown
  keys; every field of a payload is parsed and type-checked first), then ``action_not_allowed``, then
  ``value_out_of_range``.
* A value is accepted only inside a range that is bounded on both sides by something real: the grant's limit, the
  domain's absolute bounds, or what the main entity reports. A number, target temperature or colour temperature whose
  range is unknown (no grant limit, and the entity is absent, ``unavailable`` or reports no bound) is rejected as
  ``value_out_of_range`` with the detail ``range unknown`` (see ``mapping_limits.py``).
* Nothing is evaluated: no template, no ``eval``, no dynamic import, no attribute lookup by message content.
* A command for a grant whose main entity is absent or ``unavailable`` is validated as usual (against the grant and
  whatever is known; a range nobody bounds is unknown and rejected, a choice list falls back to the grant's list); a
  valid command then fails on the main instance and the runner logs it as ``failed``. There is no sixth rejection
  reason.

Rate limiting (:func:`apply_rate_limit`) runs AFTER validation, so only commands that would be executed consume budget.
"""

from collections.abc import Mapping
from datetime import datetime
from enum import StrEnum
from types import MappingProxyType

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import field_validator

from hasplitbridge.commands_media import MediaCommandError
from hasplitbridge.commands_media import media_command
from hasplitbridge.commands_remote import RemoteError
from hasplitbridge.commands_remote import remote_command
from hasplitbridge.grants import ACTION_SERVICES
from hasplitbridge.grants import Action
from hasplitbridge.grants import JsonMapping
from hasplitbridge.grants import JsonValue
from hasplitbridge.grants import LimitKey
from hasplitbridge.hamodel import EntitySnapshot
from hasplitbridge.mapping import ResolvedCommand
from hasplitbridge.mapping import SatellitePlan
from hasplitbridge.mapping_fan import FAN_DIRECTIONS
from hasplitbridge.mapping_limits import Effective
from hasplitbridge.mapping_limits import RangeGap
from hasplitbridge.mapping_limits import allowed_choices
from hasplitbridge.mapping_limits import brightness_range
from hasplitbridge.mapping_limits import format_number
from hasplitbridge.mapping_limits import kelvin_range
from hasplitbridge.mapping_limits import number_range
from hasplitbridge.mapping_limits import position_range
from hasplitbridge.mapping_limits import temperature_range
from hasplitbridge.mapping_limits import whole
from hasplitbridge.mapping_types import GrantPlan
from hasplitbridge.mapping_types import PayloadKind
from hasplitbridge.mapping_types import canonical_json
from hasplitbridge.payloads import PayloadError
from hasplitbridge.payloads import decode_text
from hasplitbridge.payloads import json_int
from hasplitbridge.payloads import parse_decimal
from hasplitbridge.payloads import parse_int
from hasplitbridge.payloads import parse_json_object
from hasplitbridge.payloads import parse_string
from hasplitbridge.payloads import parse_token
from hasplitbridge.ratelimit import CommandRateLimiter

MAX_LOG_VALUE_CHARS = 120
"""Longest rendering of a payload in a log record, in characters (excluding the truncation note)."""

_RENDER_INPUT_BYTES = 512
"""How many leading bytes of a payload are looked at for the rendering."""


class RejectionReason(StrEnum):
    """Why a command was rejected (US-014); the complete, fixed set."""

    unknown_topic = "unknown_topic"
    action_not_allowed = "action_not_allowed"
    value_out_of_range = "value_out_of_range"
    invalid_payload = "invalid_payload"
    rate_limited = "rate_limited"


class Result(StrEnum):
    """Outcome of a command in the log (US-014)."""

    executed = "executed"
    rejected = "rejected"
    failed = "failed"


class ServiceCall(BaseModel):
    """A fully determined Home Assistant service call.

    Attributes:
        domain: Service domain, from the grant and the fixed tables.
        service: Service name, from the grant and the fixed tables.
        entity_id: Target entity, always the granted entity; None for a free button.
        data: Service data: fixed keys, the validated value and the grant's fixed data.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    domain: str
    service: str
    entity_id: str | None
    data: JsonMapping


class Accepted(BaseModel):
    """A validated command that may be executed (after the rate limit).

    Attributes:
        satellite: Satellite name.
        grant_id: Grant id.
        call: The service call.
        actions: The actions the command needed, all of which are allowed.
        value: Safe rendering of the validated value.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    satellite: str
    grant_id: str
    call: ServiceCall
    actions: tuple[Action, ...]
    value: str


class Rejection(BaseModel):
    """A rejected command.

    Attributes:
        satellite: Satellite name.
        grant_id: Grant id if the topic named one in the strict format, else None.
        reason: The reason from the fixed set.
        detail: Short fixed description, never containing payload content.
        actions: The actions that were determined before the rejection, possibly empty.
        value: Safe rendering of the payload (escaped, length-capped).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    satellite: str
    grant_id: str | None
    reason: RejectionReason
    detail: str
    actions: tuple[Action, ...]
    value: str


type CommandDecision = Accepted | Rejection
"""Result of the decision: an accepted command or a rejection."""


class CommandLogRecord(BaseModel):
    """The structured log line of one command (US-014); no credentials exist in this layer.

    Attributes:
        time: Time supplied by the caller (timezone-aware).
        satellite: Satellite name.
        grant: Grant id, None for a topic that names none.
        action: The actions joined with ``+``, None if none was determined.
        value: Escaped, length-capped rendering of the value.
        result: ``executed``, ``rejected`` or ``failed``.
        reason: The rejection reason, None unless rejected.
        detail: Short fixed description for a rejection.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    time: datetime
    satellite: str
    grant: str | None
    action: str | None
    value: str
    result: Result
    reason: RejectionReason | None
    detail: str | None

    @field_validator("time")
    @classmethod
    def _aware(cls, value: datetime) -> datetime:
        """Require a timezone-aware time.

        Args:
            value: The time.

        Returns:
            The time.

        Raises:
            ValueError: If the time is naive.
        """
        if value.tzinfo is None:
            raise ValueError("time must be timezone-aware")
        return value

    def fields(self) -> Mapping[str, str | None]:
        """Render the record as flat string fields for a structured logger.

        Returns:
            Mapping of field name to text (time in ISO 8601), None for absent values.
        """
        return {
            "time": self.time.isoformat(),
            "satellite": self.satellite,
            "grant": self.grant,
            "action": self.action,
            "value": self.value,
            "result": self.result.value,
            "reason": None if self.reason is None else self.reason.value,
            "detail": self.detail,
        }


def render_text(text: str) -> str:
    """Render untrusted text for a log: escape every control and non-printable character, cap the length.

    A backslash is escaped too, so an escape sequence in the output always comes from this function and a satellite
    cannot forge a line break or a fake field.

    Args:
        text: Any text.

    Returns:
        The escaped text of at most :data:`MAX_LOG_VALUE_CHARS` characters plus a truncation note.
    """
    out: list[str] = []
    length = 0
    for char in text:
        if char == "\\":
            piece = "\\\\"
        elif char.isprintable():
            piece = char
        else:
            code = ord(char)
            if 0xDC80 <= code <= 0xDCFF:  # a byte that was not valid UTF-8 (surrogateescape)
                code -= 0xDC00
            piece = f"\\x{code:02x}" if code < 0x100 else f"\\u{code:04x}" if code < 0x10000 else f"\\U{code:08x}"
        if length + len(piece) > MAX_LOG_VALUE_CHARS:
            return "".join(out) + "...(truncated)"
        out.append(piece)
        length += len(piece)
    return "".join(out)


def render_payload(payload: bytes) -> str:
    """Render raw payload bytes for a log (see :func:`render_text`); invalid UTF-8 is shown as escapes.

    Args:
        payload: The raw bytes.

    Returns:
        The escaped, capped text; a payload longer than the inspected prefix gets a truncation note.
    """
    head = payload[:_RENDER_INPUT_BYTES]
    text = head.decode("utf-8", errors="surrogateescape")
    rendered = render_text(text)
    if len(payload) > _RENDER_INPUT_BYTES and not rendered.endswith("...(truncated)"):
        rendered += "...(truncated)"
    return rendered


class _Reject(Exception):
    """Internal: a command is to be rejected.

    Attributes:
        reason: The rejection reason.
        detail: Short fixed description.
        actions: Actions determined so far.
    """

    def __init__(self, reason: RejectionReason, detail: str, actions: tuple[Action, ...] = ()) -> None:
        """Create the signal.

        Args:
            reason: The rejection reason.
            detail: Short fixed description without payload content.
            actions: Actions determined so far.
        """
        super().__init__(detail)
        self.reason = reason
        self.detail = detail
        self.actions = actions


class _Parsed(BaseModel):
    """Internal: the validated outcome of a route.

    Attributes:
        service: ``domain.service``.
        entity_id: The target entity or None.
        data: The service data.
        actions: The actions used.
        value: Rendering of the validated value.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    service: str
    entity_id: str | None
    data: Mapping[str, JsonValue]
    actions: tuple[Action, ...]
    value: str


_ON_OFF_ACTIONS: Mapping[str, Action] = MappingProxyType({"ON": Action.turn_on, "OFF": Action.turn_off})
_COVER_ACTIONS: Mapping[str, Action] = MappingProxyType(
    {"OPEN": Action.open, "CLOSE": Action.close, "STOP": Action.stop}
)
_LOCK_ACTIONS: Mapping[str, Action] = MappingProxyType({"LOCK": Action.lock, "UNLOCK": Action.unlock})
_LIMIT_KEYS: Mapping[Action, LimitKey] = MappingProxyType(
    {
        Action.set_position: LimitKey.position,
        Action.set_tilt_position: LimitKey.tilt_position,
        Action.set_percentage: LimitKey.percentage,
    }
)
_LIGHT_KEYS: frozenset[str] = frozenset({"state", "brightness", "color", "color_temp"})
_COLOR_KEYS: frozenset[str] = frozenset({"r", "g", "b"})


def _invalid(detail: str) -> _Reject:
    """Build the signal for an invalid payload.

    Args:
        detail: Short fixed description.

    Returns:
        The signal to raise.
    """
    return _Reject(RejectionReason.invalid_payload, detail)


def _require_actions(needed: tuple[Action, ...], allowed: frozenset[Action]) -> None:
    """Require that every needed action is allowed (all-or-nothing).

    Args:
        needed: The actions the command needs.
        allowed: The actions the route allows.

    Raises:
        _Reject: If one is missing.
    """
    missing = [action for action in needed if action not in allowed]
    if missing:
        raise _Reject(RejectionReason.action_not_allowed, f"action '{missing[0].value}' is not allowed", needed)


def _in_range(value: float, bounds: Effective | None, actions: tuple[Action, ...]) -> None:
    """Require a value inside a closed range; the bounds are inclusive.

    Args:
        value: The value.
        bounds: The effective range; None or :attr:`RangeGap.empty` if empty, :attr:`RangeGap.unknown` if a side is
            bounded by nothing real.
        actions: The actions of the command, for the record.

    Raises:
        _Reject: If the value is outside the range, the range is empty or the range is unknown.
    """
    if bounds is RangeGap.unknown:
        raise _Reject(RejectionReason.value_out_of_range, "range unknown", actions)
    if bounds is None or isinstance(bounds, RangeGap) or not bounds[0] <= value <= bounds[1]:
        raise _Reject(RejectionReason.value_out_of_range, "value is outside the allowed range", actions)


def _service_for(plan: GrantPlan, action: Action) -> str:
    """Look up the service of an action of the grant's domain in the fixed table.

    Args:
        plan: The grant plan of an entity grant.
        action: The action.

    Returns:
        ``domain.service``.

    Raises:
        _Reject: If the action has no service in the table or the service is blocked globally (defence in depth: the
            effective actions already exclude blocked services).
    """
    grant = plan.entity_grant
    service = None if grant is None else ACTION_SERVICES.get(grant.domain, {}).get(action)
    if service is None or plan.context.global_config.blocks_service(service):
        raise _Reject(RejectionReason.action_not_allowed, f"action '{action.value}' has no usable service", (action,))
    return service


def _target(plan: GrantPlan) -> str:
    """Return the granted main entity, the only possible target.

    Args:
        plan: The grant plan of an entity grant.

    Returns:
        The entity id.

    Raises:
        _Reject: If the grant has no main entity (a programming error, rejected rather than guessed).
    """
    if plan.main_entity_id is None:
        raise _Reject(RejectionReason.unknown_topic, "grant has no entity")
    return plan.main_entity_id


def _simple(plan: GrantPlan, action: Action, data: Mapping[str, JsonValue], value: str) -> _Parsed:
    """Build the outcome of a call on the granted entity.

    Args:
        plan: The grant plan.
        action: The action.
        data: The service data.
        value: Rendering of the validated value.

    Returns:
        The outcome.
    """
    return _Parsed(
        service=_service_for(plan, action), entity_id=_target(plan), data=data, actions=(action,), value=value
    )


def _token_command(
    plan: GrantPlan, route_actions: frozenset[Action], text: str, table: Mapping[str, Action]
) -> _Parsed:
    """Parse a payload that is one of a fixed set of tokens, each standing for one action.

    Args:
        plan: The grant plan.
        route_actions: The allowed actions of the route.
        text: The decoded payload.
        table: Token to action.

    Returns:
        The outcome.

    Raises:
        _Reject: If the token is unknown or its action is not allowed.
    """
    try:
        token = parse_token(text, frozenset(table))
    except PayloadError as exc:
        raise _invalid(exc.detail) from exc
    action = table[token]
    _require_actions((action,), route_actions)
    return _simple(plan, action, {}, token)


def _press(plan: GrantPlan, resolved: ResolvedCommand, text: str) -> _Parsed:
    """Parse ``PRESS`` for a button, a script or a free button.

    Args:
        plan: The grant plan.
        resolved: The resolved route.
        text: The decoded payload.

    Returns:
        The outcome. A script gets the grant's fixed ``data`` as ``variables``; a free button calls its fixed service
        with its fixed data and no target.

    Raises:
        _Reject: If the payload is not exactly ``PRESS`` or the action is not allowed.
    """
    try:
        parse_token(text, frozenset({"PRESS"}))
    except PayloadError as exc:
        raise _invalid(exc.detail) from exc
    free = plan.button_grant
    if free is not None:
        if plan.context.global_config.blocks_service(free.service):
            raise _Reject(RejectionReason.action_not_allowed, "free button service is blocked", (Action.press,))
        return _Parsed(service=free.service, entity_id=None, data=free.data, actions=(Action.press,), value="PRESS")
    if len(resolved.route.actions) != 1:
        raise _Reject(RejectionReason.action_not_allowed, "route has no single action", ())
    (action,) = resolved.route.actions
    _require_actions((action,), plan.effective)
    entity = plan.entity_grant
    data: Mapping[str, JsonValue] = {}
    if action is Action.start and entity is not None and entity.data:
        data = {"variables": entity.data}
    return _simple(plan, action, data, "PRESS")


def _scene(plan: GrantPlan, resolved: ResolvedCommand, text: str) -> _Parsed:
    """Parse ``ON`` for a scene.

    Args:
        plan: The grant plan.
        resolved: The resolved route.
        text: The decoded payload.

    Returns:
        The outcome.

    Raises:
        _Reject: If the payload is not exactly ``ON`` or ``activate`` is not allowed.
    """
    try:
        parse_token(text, frozenset({"ON"}))
    except PayloadError as exc:
        raise _invalid(exc.detail) from exc
    _require_actions((Action.activate,), resolved.route.actions)
    return _simple(plan, Action.activate, {}, "ON")


def _int_value(text: str, action: Action) -> int:
    """Parse a plain integer payload.

    Args:
        text: The decoded payload.
        action: The action, for the record.

    Returns:
        The integer.

    Raises:
        _Reject: If the payload is not a plain integer.
    """
    try:
        return parse_int(text)
    except PayloadError as exc:
        raise _Reject(RejectionReason.invalid_payload, exc.detail, (action,)) from exc


def _decimal_value(text: str, action: Action) -> float:
    """Parse a plain decimal payload.

    Args:
        text: The decoded payload.
        action: The action, for the record.

    Returns:
        The number.

    Raises:
        _Reject: If the payload is not a plain finite decimal.
    """
    try:
        return parse_decimal(text)
    except PayloadError as exc:
        raise _Reject(RejectionReason.invalid_payload, exc.detail, (action,)) from exc


def _choice(plan: GrantPlan, snapshot: EntitySnapshot | None, text: str, action: Action, key: str) -> _Parsed:
    """Parse a string that must be one of the accepted choices of the entity and the grant.

    Args:
        plan: The grant plan.
        snapshot: The entity's state, if present.
        text: The decoded payload.
        action: ``select_option``, ``set_fan_mode`` or ``set_preset_mode``.
        key: The service data key (``option``, ``fan_mode`` or ``preset_mode``).

    Returns:
        The outcome.

    Raises:
        _Reject: If the string is not printable text or not one of the choices (exact comparison).
    """
    try:
        value = parse_string(text)
    except PayloadError as exc:
        raise _Reject(RejectionReason.invalid_payload, exc.detail, (action,)) from exc
    if value not in allowed_choices(plan, snapshot, action):
        raise _Reject(RejectionReason.value_out_of_range, "value is not an allowed choice", (action,))
    return _simple(plan, action, {key: value}, value)


def _value(plan: GrantPlan, resolved: ResolvedCommand, snapshot: EntitySnapshot | None, text: str) -> _Parsed:
    """Parse the payload of a one-action value channel.

    A cover grant with ``set_position`` or ``set_tilt_position`` may send 0 or 100 although ``open`` or ``close`` is not
    granted: the position is a value of its own action, and the operator narrows it with ``limits``.

    Args:
        plan: The grant plan.
        resolved: The resolved route.
        snapshot: The entity's state, if present.
        text: The decoded payload.

    Returns:
        The outcome.

    Raises:
        _Reject: If the payload is invalid, the action is not allowed or the value is out of range.
    """
    if len(resolved.route.actions) != 1:
        raise _Reject(RejectionReason.unknown_topic, "route has no single action")
    (action,) = resolved.route.actions
    _require_actions((action,), plan.effective)
    match action:
        case Action.set_position | Action.set_tilt_position:
            key = "position" if action is Action.set_position else "tilt_position"
            number = _int_value(text, action)
            _in_range(number, position_range(plan, _LIMIT_KEYS[action]), (action,))
            return _simple(plan, action, {key: number}, str(number))
        case Action.set_percentage:
            number = _int_value(text, action)
            if number == 0:
                _require_actions((Action.set_percentage, Action.turn_off), plan.effective)
            _in_range(number, position_range(plan, _LIMIT_KEYS[action]), (action,))
            return _simple(plan, action, {"percentage": number}, str(number))
        case Action.set_temperature:
            decimal = _decimal_value(text, action)
            _in_range(decimal, temperature_range(plan, snapshot), (action,))
            return _simple(plan, action, {"temperature": whole(decimal)}, format_number(decimal))
        case Action.set_value:
            decimal = _decimal_value(text, action)
            _in_range(decimal, number_range(plan, snapshot), (action,))
            return _simple(plan, action, {"value": whole(decimal)}, format_number(decimal))
        case Action.select_option:
            return _choice(plan, snapshot, text, action, "option")
        case Action.set_fan_mode:
            return _choice(plan, snapshot, text, action, "fan_mode")
        case Action.set_preset_mode:
            return _choice(plan, snapshot, text, action, "preset_mode")
        case Action.set_direction:
            try:
                direction = parse_token(text, FAN_DIRECTIONS)
            except PayloadError as exc:
                raise _Reject(RejectionReason.invalid_payload, exc.detail, (action,)) from exc
            return _simple(plan, action, {"direction": direction}, direction)
        case _:
            raise _Reject(RejectionReason.unknown_topic, "action has no value channel", (action,))


def _light(plan: GrantPlan, resolved: ResolvedCommand, snapshot: EntitySnapshot | None, text: str) -> _Parsed:
    """Parse and validate the JSON command of a light, all-or-nothing.

    Accepted fields: ``state`` (``ON``/``OFF``, required), ``brightness`` (JSON integer), ``color`` (an object with
    exactly the integer keys ``r``, ``g``, ``b``, each 0 to 255) and ``color_temp`` (JSON integer, Kelvin). ``OFF``
    takes no other field. ``ON`` needs ``turn_on`` plus the action of every further field. Brightness 0 turns a light
    off in Home Assistant, so it additionally needs ``turn_off``.

    Args:
        plan: The grant plan.
        resolved: The resolved route.
        snapshot: The light's state, if present.
        text: The decoded payload.

    Returns:
        The outcome: one ``light.turn_on`` or ``light.turn_off`` call.

    Raises:
        _Reject: If anything about the command is not valid, allowed and in range.
    """
    try:
        body = parse_json_object(text)
    except PayloadError as exc:
        raise _invalid(exc.detail) from exc
    if not set(body) <= _LIGHT_KEYS or "state" not in body:
        raise _invalid("unknown or missing field")
    state = body["state"]
    if state == "OFF":
        if len(body) != 1:
            raise _invalid("OFF takes no other field")
        _require_actions((Action.turn_off,), resolved.route.actions)
        return _simple(plan, Action.turn_off, {}, canonical_json(dict(body)))
    if state != "ON":
        raise _invalid("state is not ON or OFF")
    needed: list[Action] = [Action.turn_on]
    data: dict[str, JsonValue] = {}
    brightness = temperature = None
    color: tuple[int, int, int] | None = None
    try:
        if "brightness" in body:
            brightness = json_int(body["brightness"])
            needed.append(Action.brightness)
        if "color" in body:
            color = _color(body["color"])
            needed.append(Action.color)
        if "color_temp" in body:
            temperature = json_int(body["color_temp"])
            needed.append(Action.color_temp)
    except PayloadError as exc:
        raise _invalid(exc.detail) from exc
    if brightness == 0:
        needed.append(Action.turn_off)
    actions = tuple(needed)
    _require_actions(actions, resolved.route.actions)
    if brightness is not None:
        _in_range(brightness, brightness_range(plan), actions)
        data["brightness"] = brightness
    if color is not None:
        if not all(0 <= channel <= 255 for channel in color):
            raise _Reject(RejectionReason.value_out_of_range, "color channel is outside 0 to 255", actions)
        data["rgb_color"] = color
    if temperature is not None:
        _in_range(temperature, kelvin_range(plan, snapshot), actions)
        data["color_temp_kelvin"] = temperature
    service = _service_for(plan, Action.turn_on)
    return _Parsed(
        service=service, entity_id=_target(plan), data=data, actions=actions, value=canonical_json(dict(body))
    )


def _color(value: JsonValue) -> tuple[int, int, int]:
    """Type-check the ``color`` field: an object with exactly the integer keys ``r``, ``g``, ``b``.

    Args:
        value: The parsed field.

    Returns:
        The three channels; their range is checked by the caller, after the actions.

    Raises:
        PayloadError: If the field is not such an object or a channel is not an integer.
    """
    if not isinstance(value, Mapping) or set(value) != _COLOR_KEYS:
        raise PayloadError("color must be an object with r, g and b")
    return (json_int(value["r"]), json_int(value["g"]), json_int(value["b"]))


def _remote(resolved: ResolvedCommand, text: str) -> _Parsed:
    """Parse the payload of a remote route (activity or button, see ``commands_remote.py``).

    Args:
        resolved: The resolved route.
        text: The decoded payload.

    Returns:
        The outcome.

    Raises:
        _Reject: If the command is to be rejected.
    """
    try:
        call = remote_command(resolved, text)
    except RemoteError as exc:
        raise _Reject(RejectionReason(exc.kind.value), exc.detail, exc.actions) from exc
    return _Parsed(
        service=call.service, entity_id=call.entity_id, data=call.data, actions=call.actions, value=call.value
    )


def _media(resolved: ResolvedCommand, snapshot: EntitySnapshot | None, text: str) -> _Parsed:
    """Parse the payload of a media player part (see ``commands_media``).

    Args:
        resolved: The resolved route.
        snapshot: The entity's state, if present.
        text: The decoded payload.

    Returns:
        The outcome; a media route has no ``actions`` entry, so the log shows no action.

    Raises:
        _Reject: If the command is to be rejected.
    """
    try:
        outcome = media_command(resolved.grant, resolved.route.channel, snapshot, text)
    except MediaCommandError as exc:
        raise _Reject(RejectionReason(exc.reason.value), exc.detail) from exc
    return _Parsed(
        service=outcome.service, entity_id=outcome.entity_id, data=outcome.data, actions=(), value=outcome.value
    )


def _dispatch(resolved: ResolvedCommand, snapshot: EntitySnapshot | None, text: str) -> _Parsed:
    """Parse the payload according to the kind of the route.

    Args:
        resolved: The resolved route.
        snapshot: The main entity's state, if present.
        text: The decoded payload.

    Returns:
        The outcome.

    Raises:
        _Reject: If the command is to be rejected.
    """
    plan = resolved.grant
    actions = resolved.route.actions
    match resolved.route.kind:
        case PayloadKind.light_json:
            return _light(plan, resolved, snapshot, text)
        case PayloadKind.on_off:
            return _token_command(plan, actions, text, _ON_OFF_ACTIONS)
        case PayloadKind.cover_command:
            return _token_command(plan, actions, text, _COVER_ACTIONS)
        case PayloadKind.lock_command:
            return _token_command(plan, actions, text, _LOCK_ACTIONS)
        case PayloadKind.press:
            return _press(plan, resolved, text)
        case PayloadKind.scene_on:
            return _scene(plan, resolved, text)
        case PayloadKind.value:
            return _value(plan, resolved, snapshot, text)
        case PayloadKind.media_part:
            return _media(resolved, snapshot, text)
        case PayloadKind.remote_activity | PayloadKind.remote_button:
            return _remote(resolved, text)


def _grant_id_of(plan: SatellitePlan, topic: str) -> str | None:
    """Extract the grant id of a command topic if the strict parser accepts it.

    Args:
        plan: The satellite plan.
        topic: The received topic.

    Returns:
        The grant id (``[a-z0-9_]+``, safe to log), or None.
    """
    parsed = plan.root.parse_command(topic)
    return None if parsed is None else parsed.grant_id


def decide(plan: SatellitePlan, topic: str, payload: bytes, snapshots: Mapping[str, EntitySnapshot]) -> CommandDecision:
    """Decide what a message received on a command topic means.

    Pure and total: it never raises for any topic or payload.

    Args:
        plan: The satellite's plan.
        topic: The topic the message arrived on.
        payload: The raw payload bytes.
        snapshots: The current states by entity id (for the ranges and choices that follow the main entity); an entity
            that is not in the mapping is absent.

    Returns:
        :class:`Accepted` with a fully determined service call, or :class:`Rejection` with a reason.
    """
    grant_id = _grant_id_of(plan, topic)
    resolved = plan.resolve_command(topic)
    if resolved is None:
        return Rejection(
            satellite=plan.satellite,
            grant_id=grant_id,
            reason=RejectionReason.unknown_topic,
            detail="no command route for this topic",
            actions=(),
            value=render_payload(payload),
        )
    entity_id = resolved.grant.main_entity_id
    snapshot = None if entity_id is None else snapshots.get(entity_id)
    try:
        text = decode_text(payload)
        parsed = _dispatch(resolved, snapshot, text)
    except PayloadError as exc:
        return _rejection(plan, resolved, RejectionReason.invalid_payload, exc.detail, (), payload)
    except _Reject as signal:
        return _rejection(plan, resolved, signal.reason, signal.detail, signal.actions, payload)
    domain, _, service = parsed.service.partition(".")
    return Accepted(
        satellite=plan.satellite,
        grant_id=resolved.grant.grant_id,
        call=ServiceCall(domain=domain, service=service, entity_id=parsed.entity_id, data=parsed.data),
        actions=parsed.actions,
        value=render_text(parsed.value),
    )


def _rejection(
    plan: SatellitePlan,
    resolved: ResolvedCommand,
    reason: RejectionReason,
    detail: str,
    actions: tuple[Action, ...],
    payload: bytes,
) -> Rejection:
    """Build a rejection of a resolved command.

    Args:
        plan: The satellite's plan.
        resolved: The resolved route.
        reason: The reason.
        detail: Short fixed description.
        actions: Actions determined so far.
        payload: The raw payload, rendered safely.

    Returns:
        The rejection.
    """
    return Rejection(
        satellite=plan.satellite,
        grant_id=resolved.grant.grant_id,
        reason=reason,
        detail=detail,
        actions=actions,
        value=render_payload(payload),
    )


def apply_rate_limit(
    decision: CommandDecision, plan: SatellitePlan, limiter: CommandRateLimiter, now: float
) -> CommandDecision:
    """Apply the rate limit (US-016) to a decision; call it AFTER :func:`decide`.

    Only an accepted command consumes budget; a rejection is returned unchanged and consumes nothing. An accepted
    command over the limit becomes a ``rate_limited`` rejection.

    Args:
        decision: The result of :func:`decide`.
        plan: The satellite's plan (holds the satellite and grant limits).
        limiter: The shared limiter.
        now: Monotonic seconds supplied by the caller.

    Returns:
        The decision, or a ``rate_limited`` rejection.

    Raises:
        ValueError: If ``now`` is not finite.
    """
    if isinstance(decision, Rejection):
        return decision
    grant_plan = plan.grant(decision.grant_id)
    grant_limit = None
    if grant_plan is not None and grant_plan.grant.rate_limit is not None:
        grant_limit = (grant_plan.grant.rate_limit.count, grant_plan.grant.rate_limit.seconds)
    if limiter.allow(plan.satellite, decision.grant_id, plan.rate_limit, grant_limit, now):
        return decision
    return Rejection(
        satellite=decision.satellite,
        grant_id=decision.grant_id,
        reason=RejectionReason.rate_limited,
        detail="rate limit exceeded",
        actions=decision.actions,
        value=decision.value,
    )


def log_record(decision: CommandDecision, time: datetime, result: Result | None = None) -> CommandLogRecord:
    """Build the structured log record of a decision (US-014).

    Args:
        decision: The decision, after the rate limit.
        time: Timezone-aware time supplied by the caller.
        result: For an accepted command ``executed`` (default) or ``failed`` after a service-call error; ignored for a
            rejection, which is always ``rejected``.

    Returns:
        The record.
    """
    action = "+".join(action.value for action in decision.actions) or None
    if isinstance(decision, Rejection):
        return CommandLogRecord(
            time=time,
            satellite=decision.satellite,
            grant=decision.grant_id,
            action=action,
            value=decision.value,
            result=Result.rejected,
            reason=decision.reason,
            detail=decision.detail,
        )
    return CommandLogRecord(
        time=time,
        satellite=decision.satellite,
        grant=decision.grant_id,
        action=action,
        value=decision.value,
        result=Result.executed if result is None or result is Result.rejected else result,
        reason=None,
        detail=None,
    )


def decide_limited(
    plan: SatellitePlan,
    topic: str,
    payload: bytes,
    snapshots: Mapping[str, EntitySnapshot],
    limiter: CommandRateLimiter,
    now: float,
) -> CommandDecision:
    """Decide a command and apply the rate limit: :func:`decide` followed by :func:`apply_rate_limit`.

    Args:
        plan: The satellite's plan.
        topic: The topic the message arrived on.
        payload: The raw payload bytes.
        snapshots: The current states by entity id.
        limiter: The shared limiter.
        now: Monotonic seconds supplied by the caller.

    Returns:
        The final decision.
    """
    return apply_rate_limit(decide(plan, topic, payload, snapshots), plan, limiter, now)
