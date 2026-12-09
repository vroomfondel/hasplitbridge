"""Discovery and state builders of the fan (MQTT ``fan``) (pure).

Facts used (documentation reading): ``command_topic`` is required; ``retain`` defaults to TRUE for the fan (unlike
the other platforms), so ``retain: false`` is always sent: a retained command would be replayed to the bridge. The
direction values are ``forward`` and ``reverse``; a ``None`` payload resets the state and the percentage
(``payload_reset_percentage_topic``). No reset is documented for the direction, so a direction that is missing or not
one of the two values is not published and the retained last value stays.

A grant that allows only ``set_percentage`` and/or ``set_direction`` still gets ``command_topic`` (the platform
requires it); its ``set`` route has an empty action set and every ``ON``/``OFF`` is rejected as ``action_not_allowed``.
"""

from hasplitbridge.hamodel import EntitySnapshot
from hasplitbridge.mapping_common import PAYLOAD_RESET
from hasplitbridge.mapping_common import Config
from hasplitbridge.mapping_common import base_config
from hasplitbridge.mapping_types import CommandChannel
from hasplitbridge.mapping_types import GrantPlan
from hasplitbridge.mapping_types import Message
from hasplitbridge.mapping_types import SatelliteEntity
from hasplitbridge.mapping_types import StateChannel

FAN_DIRECTIONS: frozenset[str] = frozenset({"forward", "reverse"})
"""The accepted directions, on commands and in states."""


def fan_discovery(plan: GrantPlan, entity: SatelliteEntity, snapshot: EntitySnapshot | None) -> Config:
    """Build the discovery payload of an MQTT fan.

    Args:
        plan: The grant plan.
        entity: The satellite entity.
        snapshot: The state, if present.

    Returns:
        The payload.
    """
    config = base_config(plan, entity, snapshot)
    config["state_topic"] = plan.state_topic(StateChannel.state)
    config["retain"] = False
    if entity.route(CommandChannel.set) is not None:
        config["command_topic"] = plan.command_topic(CommandChannel.set)
    if entity.route(CommandChannel.set_percentage) is not None:
        config["percentage_command_topic"] = plan.command_topic(CommandChannel.set_percentage)
        config["percentage_state_topic"] = plan.state_topic(StateChannel.percentage)
    if entity.route(CommandChannel.set_direction) is not None:
        config["direction_command_topic"] = plan.command_topic(CommandChannel.set_direction)
        config["direction_state_topic"] = plan.state_topic(StateChannel.direction)
    return config


def fan_states(plan: GrantPlan, entity: SatelliteEntity, snapshot: EntitySnapshot) -> tuple[Message, ...]:
    """Build the state messages of a fan.

    Args:
        plan: The grant plan.
        entity: The satellite entity.
        snapshot: An available state.

    Returns:
        ``ON``/``OFF``/reset on ``state``; percentage and direction only where their command topic exists.
    """
    messages = [
        Message(
            topic=plan.state_topic(StateChannel.state),
            payload={"on": "ON", "off": "OFF"}.get(snapshot.state, PAYLOAD_RESET),
        )
    ]
    if entity.route(CommandChannel.set_percentage) is not None:
        percentage = snapshot.percentage
        messages.append(
            Message(
                topic=plan.state_topic(StateChannel.percentage),
                payload=PAYLOAD_RESET if percentage is None else str(percentage),
            )
        )
    direction = snapshot.direction
    if entity.route(CommandChannel.set_direction) is not None and direction in FAN_DIRECTIONS and direction is not None:
        messages.append(Message(topic=plan.state_topic(StateChannel.direction), payload=direction))
    return tuple(messages)
