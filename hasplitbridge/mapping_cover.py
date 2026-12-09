"""Discovery and state builders of the cover (MQTT ``cover``) (pure).

Facts used (documentation reading): ``command_topic`` is optional for a cover, so a display-only cover stays a cover
without any command option; ``payload_open``, ``payload_close`` and ``payload_stop`` can be disabled with ``null`` in a
discovery payload and are, for every action that is not allowed; ``set_position_topic`` and ``tilt_command_topic``
make the position and tilt controls appear. The payload of ``STOP_TILT`` (``stop``) cannot be disabled; it arrives on
the ``set_tilt`` channel and is rejected as an invalid payload. The tilt open and close buttons publish ``tilt_max``
(100) and ``tilt_min`` (0), which are ordinary ``set_tilt_position`` values.

The documentation names a ``None`` reset for the state topic only. It names none for ``position_topic`` and
``tilt_status_topic``, so when ``current_position`` or ``current_tilt_position`` disappears from the main entity nothing
is published and the retained last value stays until the next valid one; a made-up payload would be worse than a stale
one. Both channels are therefore data dependent in ``expected_state_topics``.
"""

from hasplitbridge.grants import Action
from hasplitbridge.hamodel import EntitySnapshot
from hasplitbridge.mapping_common import PAYLOAD_RESET
from hasplitbridge.mapping_common import Config
from hasplitbridge.mapping_common import base_config
from hasplitbridge.mapping_types import CommandChannel
from hasplitbridge.mapping_types import GrantPlan
from hasplitbridge.mapping_types import Message
from hasplitbridge.mapping_types import SatelliteEntity
from hasplitbridge.mapping_types import StateChannel

COVER_STATES: frozenset[str] = frozenset({"open", "opening", "closed", "closing"})
"""Home Assistant cover states the MQTT cover understands with its default payloads."""

COVER_DEVICE_CLASSES: frozenset[str] = frozenset(
    {"awning", "blind", "curtain", "damper", "door", "garage", "gate", "shade", "shutter", "window"}
)
"""Device classes of a cover that are passed on."""

_PAYLOAD_OPTIONS: tuple[tuple[Action, str], ...] = (
    (Action.open, "payload_open"),
    (Action.close, "payload_close"),
    (Action.stop, "payload_stop"),
)


def cover_discovery(plan: GrantPlan, entity: SatelliteEntity, snapshot: EntitySnapshot | None) -> Config:
    """Build the discovery payload of an MQTT cover.

    Args:
        plan: The grant plan.
        entity: The satellite entity.
        snapshot: The state, if present.

    Returns:
        The payload. Position and tilt state topics only if the main cover reports them.
    """
    config = base_config(plan, entity, snapshot)
    config["state_topic"] = plan.state_topic(StateChannel.state)
    if snapshot is not None and snapshot.device_class in COVER_DEVICE_CLASSES:
        config["device_class"] = snapshot.device_class
    if snapshot is not None and snapshot.current_position is not None:
        config["position_topic"] = plan.state_topic(StateChannel.position)
    if snapshot is not None and snapshot.current_tilt_position is not None:
        config["tilt_status_topic"] = plan.state_topic(StateChannel.tilt)
    command = entity.route(CommandChannel.set)
    if command is not None:
        config["command_topic"] = plan.command_topic(CommandChannel.set)
        for action, option in _PAYLOAD_OPTIONS:
            if action not in command.actions:
                config[option] = None
    if entity.route(CommandChannel.set_position) is not None:
        config["set_position_topic"] = plan.command_topic(CommandChannel.set_position)
    if entity.route(CommandChannel.set_tilt) is not None:
        config["tilt_command_topic"] = plan.command_topic(CommandChannel.set_tilt)
    return config


def cover_states(plan: GrantPlan, entity: SatelliteEntity, snapshot: EntitySnapshot) -> tuple[Message, ...]:
    """Build the state messages of a cover.

    Args:
        plan: The grant plan.
        entity: The satellite entity.
        snapshot: An available state.

    Returns:
        The state, and the position and tilt if the main cover reports them; a position or tilt that is missing is
        left alone (no reset payload is documented for these topics).
    """
    del entity
    messages = [
        Message(
            topic=plan.state_topic(StateChannel.state),
            payload=snapshot.state if snapshot.state in COVER_STATES else PAYLOAD_RESET,
        )
    ]
    if snapshot.current_position is not None:
        messages.append(Message(topic=plan.state_topic(StateChannel.position), payload=str(snapshot.current_position)))
    if snapshot.current_tilt_position is not None:
        messages.append(Message(topic=plan.state_topic(StateChannel.tilt), payload=str(snapshot.current_tilt_position)))
    return tuple(messages)
