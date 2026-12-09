"""Command parsing of a granted ``remote``: activity select and buttons (pure).

The satellite can send exactly two things, and the bridge turns them into fixed service calls on the granted entity:

* On ``set_activity``: one option string. It must equal one of the grant's listed activities byte for byte (exact
  comparison: no case folding, no trimming, no Unicode normalisation). The call is ``remote.turn_on`` with
  ``activity: <option>``. An option that is not listed gives ``value_out_of_range``, the same reason the existing
  ``select`` gives for an option outside its list. Anything that is not printable text gives ``invalid_payload``.
  Nothing is evaluated: a template or a JSON document is just a string that is not listed.
* On ``button_<key>``: exactly ``PRESS``. The call is ``remote.send_command`` with the ``command`` and, if the grant
  gives one, the ``device`` of that button. Both values come from the grant file; the payload only triggers.

The grant's list is authoritative for what is accepted. The ``activity_list`` attribute of the main entity is not
consulted: a call for an activity the entity does not have fails harmlessly on the main instance.

There is no way to switch the hub off: the grant file has no key for it and the bridge calls no service the grant file
does not name.

This module does not import ``commands.py`` (which imports it); it reports a rejection as :class:`RemoteError`.
"""

from collections.abc import Mapping
from enum import StrEnum

from pydantic import BaseModel
from pydantic import ConfigDict

from hasplitbridge.grants import REMOTE_ACTIVITY_SERVICE
from hasplitbridge.grants import REMOTE_BUTTON_SERVICE
from hasplitbridge.grants import Action
from hasplitbridge.grants import Domain
from hasplitbridge.grants import JsonValue
from hasplitbridge.mapping import ResolvedCommand
from hasplitbridge.mapping_remote import is_sendable
from hasplitbridge.mapping_types import ButtonChannel
from hasplitbridge.mapping_types import PayloadKind
from hasplitbridge.payloads import PayloadError
from hasplitbridge.payloads import parse_string
from hasplitbridge.payloads import parse_token
from hasplitbridge.policy import effective_remote

PRESS_TOKEN = "PRESS"
"""The only payload of a button."""


class RemoteErrorKind(StrEnum):
    """The rejection reasons a remote command can have (a subset of ``commands.RejectionReason`` values)."""

    unknown_topic = "unknown_topic"
    invalid_payload = "invalid_payload"
    value_out_of_range = "value_out_of_range"
    action_not_allowed = "action_not_allowed"


class RemoteError(Exception):
    """A remote command is to be rejected.

    Attributes:
        kind: The rejection reason.
        detail: Short fixed description without payload content.
        actions: The action determined so far, possibly empty.
    """

    def __init__(self, kind: RemoteErrorKind, detail: str, actions: tuple[Action, ...] = ()) -> None:
        """Create the signal.

        Args:
            kind: The rejection reason.
            detail: Short fixed description without payload content.
            actions: The action determined so far.
        """
        super().__init__(detail)
        self.kind = kind
        self.detail = detail
        self.actions = actions


class RemoteCall(BaseModel):
    """The validated outcome of a remote command.

    Attributes:
        service: ``domain.service``, always one of the two fixed remote services.
        entity_id: The granted entity.
        data: The service data.
        actions: The log action: ``select_option`` for an activity, ``press`` for a button.
        value: The value for the log: the option, or ``PRESS``.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    service: str
    entity_id: str
    data: Mapping[str, JsonValue]
    actions: tuple[Action, ...]
    value: str


def _activity(resolved: ResolvedCommand, text: str) -> RemoteCall:
    """Validate an activity option against the grant's list.

    Args:
        resolved: The resolved route.
        text: The decoded payload.

    Returns:
        The call ``remote.turn_on`` with the option.

    Raises:
        RemoteError: If the payload is not printable text, no activity is allowed, or the option is not listed.
    """
    action = (Action.select_option,)
    try:
        option = parse_string(text)
    except PayloadError as exc:
        raise RemoteError(RemoteErrorKind.invalid_payload, exc.detail, action) from exc
    plan = resolved.grant
    grant = plan.entity_grant
    if grant is None or grant.domain is not Domain.remote or plan.main_entity_id is None:
        raise RemoteError(RemoteErrorKind.unknown_topic, "grant is not a remote", action)
    activities = effective_remote(grant, plan.context.global_config, plan.guard).activities
    if not activities:
        raise RemoteError(RemoteErrorKind.action_not_allowed, "no activity is allowed", action)
    if option not in activities or not is_sendable(option):
        raise RemoteError(RemoteErrorKind.value_out_of_range, "value is not a listed activity", action)
    return RemoteCall(
        service=REMOTE_ACTIVITY_SERVICE,
        entity_id=plan.main_entity_id,
        data={"activity": option},
        actions=action,
        value=option,
    )


def _button(resolved: ResolvedCommand, text: str) -> RemoteCall:
    """Validate a button press and build the fixed call from the grant's button.

    Args:
        resolved: The resolved route.
        text: The decoded payload.

    Returns:
        The call ``remote.send_command`` with the grant's ``command`` and optional ``device``.

    Raises:
        RemoteError: If the payload is not exactly ``PRESS`` or the button is not in the grant.
    """
    action = (Action.press,)
    try:
        parse_token(text, frozenset({PRESS_TOKEN}))
    except PayloadError as exc:
        raise RemoteError(RemoteErrorKind.invalid_payload, exc.detail, action) from exc
    plan = resolved.grant
    grant = plan.entity_grant
    channel = resolved.route.channel
    if (
        grant is None
        or grant.domain is not Domain.remote
        or plan.main_entity_id is None
        or not isinstance(channel, ButtonChannel)
    ):
        raise RemoteError(RemoteErrorKind.unknown_topic, "grant is not a remote", action)
    for button in effective_remote(grant, plan.context.global_config, plan.guard).buttons:
        if button.key == channel.key:
            data: dict[str, JsonValue] = {"command": button.command}
            if button.device is not None:
                data["device"] = button.device
            return RemoteCall(
                service=REMOTE_BUTTON_SERVICE,
                entity_id=plan.main_entity_id,
                data=data,
                actions=action,
                value=PRESS_TOKEN,
            )
    raise RemoteError(RemoteErrorKind.action_not_allowed, "button is not allowed", action)


def remote_command(resolved: ResolvedCommand, text: str) -> RemoteCall:
    """Parse the payload of a remote route.

    Args:
        resolved: The resolved route; its kind is ``remote_activity`` or ``remote_button``.
        text: The decoded payload.

    Returns:
        The fixed service call.

    Raises:
        RemoteError: If the command is to be rejected, or the route is not a remote route.
    """
    match resolved.route.kind:
        case PayloadKind.remote_activity:
            return _activity(resolved, text)
        case PayloadKind.remote_button:
            return _button(resolved, text)
        case _:
            raise RemoteError(RemoteErrorKind.unknown_topic, "not a remote route")
