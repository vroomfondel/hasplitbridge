"""Command decision of the decomposed media player parts (pure).

The service and the data KEYS are constants of this module (:mod:`hasplitbridge.mapping_media`), chosen by the command
channel the message arrived on; the target is always the granted entity. The message supplies only the value, parsed
with the strict helpers of :mod:`hasplitbridge.payloads`. ``commands.py`` calls :func:`media_command` and turns
:class:`MediaCommandError` into a rejection (this module cannot import ``commands`` without a cycle).
"""

from dataclasses import dataclass
from enum import StrEnum

from hasplitbridge.grants import Domain
from hasplitbridge.grants import JsonValue
from hasplitbridge.grants import MediaPart
from hasplitbridge.hamodel import EntitySnapshot
from hasplitbridge.mapping_media import BUTTON_SERVICES
from hasplitbridge.mapping_media import CHANNEL_PARTS
from hasplitbridge.mapping_media import MUTE_SERVICE
from hasplitbridge.mapping_media import POWER_SERVICES
from hasplitbridge.mapping_media import SOURCE_SERVICE
from hasplitbridge.mapping_media import VOLUME_SERVICE
from hasplitbridge.mapping_media import source_options
from hasplitbridge.mapping_media import volume_range
from hasplitbridge.mapping_types import CommandChannel
from hasplitbridge.mapping_types import GrantPlan
from hasplitbridge.mapping_types import RouteChannel
from hasplitbridge.payloads import PayloadError
from hasplitbridge.payloads import parse_decimal
from hasplitbridge.payloads import parse_string
from hasplitbridge.payloads import parse_token
from hasplitbridge.policy import effective_media_parts

_ON_OFF = frozenset({"ON", "OFF"})
_PRESS = frozenset({"PRESS"})


class MediaFailure(StrEnum):
    """Why a media command is refused; the values are members of ``commands.RejectionReason``."""

    unknown_topic = "unknown_topic"
    invalid_payload = "invalid_payload"
    action_not_allowed = "action_not_allowed"
    value_out_of_range = "value_out_of_range"


class MediaCommandError(Exception):
    """A media command is to be rejected.

    Attributes:
        reason: The failure, a member of the fixed set of rejection reasons.
        detail: Short fixed description without payload content.
    """

    def __init__(self, reason: MediaFailure, detail: str) -> None:
        """Create the error.

        Args:
            reason: The failure.
            detail: Short fixed description without payload content.
        """
        super().__init__(detail)
        self.reason = reason
        self.detail = detail


@dataclass(frozen=True)
class MediaOutcome:
    """A validated media command.

    Attributes:
        service: ``domain.service``, fixed by the channel.
        entity_id: The granted entity.
        data: The service data: fixed keys and the validated value.
        value: Rendering of the validated value for the log.
    """

    service: str
    entity_id: str
    data: dict[str, JsonValue]
    value: str


def _invalid(error: PayloadError) -> MediaCommandError:
    """Wrap a payload error.

    Args:
        error: The error.

    Returns:
        The signal to raise.
    """
    return MediaCommandError(MediaFailure.invalid_payload, error.detail)


def _token(text: str, tokens: frozenset[str]) -> str:
    """Parse one of a fixed set of tokens.

    Args:
        text: The decoded payload.
        tokens: The accepted tokens.

    Returns:
        The token.

    Raises:
        MediaCommandError: If the payload is not exactly one of the tokens.
    """
    try:
        return parse_token(text, tokens)
    except PayloadError as exc:
        raise _invalid(exc) from exc


def _volume(plan: GrantPlan, text: str) -> tuple[str, dict[str, JsonValue]]:
    """Parse and range-check a volume level.

    Args:
        plan: The grant plan.
        text: The decoded payload.

    Returns:
        The service and the data.

    Raises:
        MediaCommandError: If the payload is not a plain decimal or outside the narrowed range (never clamped).
    """
    try:
        level = parse_decimal(text) + 0.0
    except PayloadError as exc:
        raise _invalid(exc) from exc
    bounds = volume_range(plan)
    if bounds is None or not bounds[0] <= level <= bounds[1]:
        raise MediaCommandError(MediaFailure.value_out_of_range, "value is outside the allowed range")
    return VOLUME_SERVICE, {"volume_level": level}


def _source(plan: GrantPlan, snapshot: EntitySnapshot | None, text: str) -> tuple[str, dict[str, JsonValue]]:
    """Parse a source and compare it exactly with the accepted set.

    Args:
        plan: The grant plan.
        snapshot: The entity's state, if present.
        text: The decoded payload.

    Returns:
        The service and the data.

    Raises:
        MediaCommandError: If the payload is not printable text or not an accepted source.
    """
    try:
        source = parse_string(text)
    except PayloadError as exc:
        raise _invalid(exc) from exc
    if source not in source_options(plan, snapshot):
        raise MediaCommandError(MediaFailure.value_out_of_range, "value is not an allowed choice")
    return SOURCE_SERVICE, {"source": source}


def media_command(plan: GrantPlan, channel: RouteChannel, snapshot: EntitySnapshot | None, text: str) -> MediaOutcome:
    """Validate a command received on a media command channel.

    Args:
        plan: The plan of a media player grant.
        channel: The command channel of the route.
        snapshot: The entity's state, if present (for the source list).
        text: The decoded payload.

    Returns:
        The outcome: a fixed service, the granted entity and the validated data.

    Raises:
        MediaCommandError: If the channel is not a media channel of this grant, the part is not controllable (also
            when its service is blocked globally), or the payload is invalid or out of range.
    """
    grant = plan.entity_grant
    if not isinstance(channel, CommandChannel):
        raise MediaCommandError(MediaFailure.unknown_topic, "no media command for this channel")
    command = channel
    part = CHANNEL_PARTS.get(command)
    if grant is None or grant.domain is not Domain.media_player or part is None or plan.main_entity_id is None:
        raise MediaCommandError(MediaFailure.unknown_topic, "no media command for this channel")
    if part not in effective_media_parts(grant, plan.context.global_config, plan.guard).controllable:
        raise MediaCommandError(MediaFailure.action_not_allowed, "part is not allowed")
    data: dict[str, JsonValue] = {}
    value = text
    match part:
        case MediaPart.power:
            value = _token(text, _ON_OFF)
            service = POWER_SERVICES[value]
        case MediaPart.playback:
            value = _token(text, _PRESS)
            service = BUTTON_SERVICES[command]
        case MediaPart.volume:
            service, data = _volume(plan, text)
        case MediaPart.mute:
            value = _token(text, _ON_OFF)
            service, data = MUTE_SERVICE, {"is_volume_muted": value == "ON"}
        case MediaPart.source:
            service, data = _source(plan, snapshot, text)
        case _:
            raise MediaCommandError(MediaFailure.unknown_topic, "part has no command")
    if plan.context.global_config.blocks_service(service):
        raise MediaCommandError(MediaFailure.action_not_allowed, "service is blocked")
    return MediaOutcome(service=service, entity_id=plan.main_entity_id, data=data, value=value)
