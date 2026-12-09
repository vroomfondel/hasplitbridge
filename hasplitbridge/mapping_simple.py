"""Discovery and state builders of the simple controllable kinds: switch, lock, number, select and the three buttons.

Facts used (documentation reading, see ``docs/REQUIREMENTS.md``, "Verified against Home Assistant"): ``switch``,
``lock``, ``number``, ``select`` and ``button`` require ``command_topic``; ``scene`` does not, but is only created when
it can be activated; ``select`` requires ``options``; ``number`` defaults to ``min: 1`` and ``max: 100``, so both are
always sent, and only when the range is bounded on both sides (see ``mapping_limits.py``); ``step`` has the smallest
value ``0.001`` and is omitted below it; a ``None`` payload resets the state to unknown (``payload_reset`` of the
number and the switch, select, lock and numeric sensor state topics). Payload defaults (``ON``/``OFF``, ``LOCK``/
``UNLOCK``, ``PRESS``) are not overridden: they are what the command parsing accepts.
"""

import math

from hasplitbridge.grants import Action
from hasplitbridge.hamodel import EntitySnapshot
from hasplitbridge.mapping_common import PAYLOAD_RESET
from hasplitbridge.mapping_common import Config
from hasplitbridge.mapping_common import base_config
from hasplitbridge.mapping_common import known_state
from hasplitbridge.mapping_limits import allowed_choices
from hasplitbridge.mapping_limits import format_number
from hasplitbridge.mapping_limits import number_range
from hasplitbridge.mapping_limits import usable_range
from hasplitbridge.mapping_limits import whole
from hasplitbridge.mapping_types import CommandChannel
from hasplitbridge.mapping_types import GrantPlan
from hasplitbridge.mapping_types import Message
from hasplitbridge.mapping_types import SatelliteEntity
from hasplitbridge.mapping_types import StateChannel

LOCK_STATES: dict[str, str] = {
    "locked": "LOCKED",
    "unlocked": "UNLOCKED",
    "locking": "LOCKING",
    "unlocking": "UNLOCKING",
    "jammed": "JAMMED",
    "open": "UNLOCKED",
    "opening": "UNLOCKING",
}
"""Home Assistant lock state to MQTT lock state; ``open`` and ``opening`` have no MQTT counterpart."""

MIN_NUMBER_STEP = 0.001
"""Smallest ``step`` the MQTT number accepts; a smaller step of the entity is not sent."""

NUMBER_PLACEHOLDER_RANGE: tuple[int, int] = (0, 1)
"""``min``/``max`` of a number whose range is unknown or empty; the entity is then offline and takes no command."""

NUMBER_MODES: frozenset[str] = frozenset({"auto", "box", "slider"})
"""Values of the MQTT number option ``mode``."""


def _with_command(config: Config, plan: GrantPlan, entity: SatelliteEntity) -> Config:
    """Add ``command_topic`` for the ``set`` route if the entity has one.

    Args:
        config: The payload under construction.
        plan: The grant plan.
        entity: The satellite entity.

    Returns:
        The same dict.
    """
    if entity.route(CommandChannel.set) is not None:
        config["command_topic"] = plan.command_topic(CommandChannel.set)
    return config


def _state_message(plan: GrantPlan, payload: str) -> tuple[Message, ...]:
    """Wrap a payload as the one message of the ``state`` channel.

    Args:
        plan: The grant plan.
        payload: The payload.

    Returns:
        A one-element tuple.
    """
    return (Message(topic=plan.state_topic(StateChannel.state), payload=payload),)


def switch_discovery(plan: GrantPlan, entity: SatelliteEntity, snapshot: EntitySnapshot | None) -> Config:
    """Build the discovery payload of an MQTT switch.

    Args:
        plan: The grant plan.
        entity: The satellite entity.
        snapshot: The state, if present.

    Returns:
        The payload.
    """
    config = base_config(plan, entity, snapshot)
    config["state_topic"] = plan.state_topic(StateChannel.state)
    return _with_command(config, plan, entity)


def switch_states(plan: GrantPlan, entity: SatelliteEntity, snapshot: EntitySnapshot) -> tuple[Message, ...]:
    """Build the state of an MQTT switch.

    Args:
        plan: The grant plan.
        entity: The satellite entity.
        snapshot: An available state.

    Returns:
        ``ON``, ``OFF`` or the reset payload.
    """
    del entity
    mapped = {"on": "ON", "off": "OFF"}.get(snapshot.state)
    return _state_message(plan, mapped if mapped is not None else PAYLOAD_RESET)


def lock_discovery(plan: GrantPlan, entity: SatelliteEntity, snapshot: EntitySnapshot | None) -> Config:
    """Build the discovery payload of an MQTT lock (no ``code_format``, no ``payload_open``).

    Args:
        plan: The grant plan.
        entity: The satellite entity.
        snapshot: The state, if present.

    Returns:
        The payload.
    """
    config = base_config(plan, entity, snapshot)
    config["state_topic"] = plan.state_topic(StateChannel.state)
    return _with_command(config, plan, entity)


def lock_states(plan: GrantPlan, entity: SatelliteEntity, snapshot: EntitySnapshot) -> tuple[Message, ...]:
    """Build the state of an MQTT lock.

    Args:
        plan: The grant plan.
        entity: The satellite entity.
        snapshot: An available state.

    Returns:
        ``LOCKED``, ``UNLOCKED``, ``LOCKING``, ``UNLOCKING``, ``JAMMED`` or the reset payload.
    """
    del entity
    return _state_message(plan, LOCK_STATES.get(snapshot.state, PAYLOAD_RESET))


def number_range_usable(plan: GrantPlan, snapshot: EntitySnapshot | None) -> bool:
    """Tell whether the number can offer a range that Home Assistant accepts and the bridge honours.

    Args:
        plan: The grant plan of a number grant.
        snapshot: The state, if present.

    Returns:
        True if the effective range is bounded on both sides and ``min < max``.
    """
    return usable_range(number_range(plan, snapshot)) is not None


def number_discovery(plan: GrantPlan, entity: SatelliteEntity, snapshot: EntitySnapshot | None) -> Config:
    """Build the discovery payload of an MQTT number.

    ``min``/``max`` are the effective range of :func:`mapping_limits.number_range`, so the satellite UI offers exactly
    the values the bridge accepts. The platform requires ``command_topic`` and defaults to ``1``..``100``, so when the
    range is unknown (no grant limit and the entity reports no bound), empty or a single point, the placeholder
    :data:`NUMBER_PLACEHOLDER_RANGE` is sent and the grant is published as ``offline`` (see
    ``mapping.grant_state_messages``): the satellite shows the number unavailable and every command is rejected.
    ``step`` is the entity's when it is at least :data:`MIN_NUMBER_STEP`; ``unit_of_measurement`` and ``mode`` come
    from the entity when valid.

    Args:
        plan: The grant plan.
        entity: The satellite entity.
        snapshot: The state, if present.

    Returns:
        The payload.
    """
    config = base_config(plan, entity, snapshot)
    config["state_topic"] = plan.state_topic(StateChannel.state)
    bounds = usable_range(number_range(plan, snapshot))
    low, high = NUMBER_PLACEHOLDER_RANGE if bounds is None else bounds
    config["min"] = whole(low)
    config["max"] = whole(high)
    if snapshot is not None:
        if snapshot.step is not None and snapshot.step >= MIN_NUMBER_STEP:
            config["step"] = whole(snapshot.step)
        if snapshot.unit_of_measurement is not None:
            config["unit_of_measurement"] = snapshot.unit_of_measurement
        if snapshot.mode in NUMBER_MODES:
            config["mode"] = snapshot.mode
    return _with_command(config, plan, entity)


def number_states(plan: GrantPlan, entity: SatelliteEntity, snapshot: EntitySnapshot) -> tuple[Message, ...]:
    """Build the state of an MQTT number.

    Args:
        plan: The grant plan.
        entity: The satellite entity.
        snapshot: An available state.

    Returns:
        The number as plain text, or the reset payload if the state is not a finite number.
    """
    del entity
    return _state_message(plan, numeric_state(snapshot))


def numeric_state(snapshot: EntitySnapshot, reset: str = PAYLOAD_RESET) -> str:
    """Render the state of a numeric entity as plain text.

    Args:
        snapshot: An available state.
        reset: The payload for a state that is not a number; the reset payload by default.

    Returns:
        ``21`` or ``21.5``, or ``reset`` if the state is unknown or not a finite number.
    """
    state = known_state(snapshot)
    if state is None:
        return reset
    try:
        value = float(state)
    except ValueError:
        return reset
    return format_number(value) if math.isfinite(value) else reset


def select_discovery(plan: GrantPlan, entity: SatelliteEntity, snapshot: EntitySnapshot | None) -> Config:
    """Build the discovery payload of an MQTT select.

    Args:
        plan: The grant plan.
        entity: The satellite entity.
        snapshot: The state, if present.

    Returns:
        The payload; ``options`` is the entity's options intersected with the grant's list.
    """
    config = base_config(plan, entity, snapshot)
    config["state_topic"] = plan.state_topic(StateChannel.state)
    config["options"] = allowed_choices(plan, snapshot, Action.select_option)
    return _with_command(config, plan, entity)


def select_states(plan: GrantPlan, entity: SatelliteEntity, snapshot: EntitySnapshot) -> tuple[Message, ...]:
    """Build the state of an MQTT select.

    Args:
        plan: The grant plan.
        entity: The satellite entity.
        snapshot: An available state.

    Returns:
        The option, or the reset payload if the state is not one of the offered options.
    """
    del entity
    options = allowed_choices(plan, snapshot, Action.select_option)
    return _state_message(plan, snapshot.state if snapshot.state in options else PAYLOAD_RESET)


def button_discovery(plan: GrantPlan, entity: SatelliteEntity, snapshot: EntitySnapshot | None) -> Config:
    """Build the discovery payload of an MQTT button (button, script and free button).

    Args:
        plan: The grant plan.
        entity: The satellite entity.
        snapshot: The state, if present.

    Returns:
        The payload; there is no state topic.
    """
    return _with_command(base_config(plan, entity, snapshot), plan, entity)


def scene_discovery(plan: GrantPlan, entity: SatelliteEntity, snapshot: EntitySnapshot | None) -> Config:
    """Build the discovery payload of an MQTT scene.

    Args:
        plan: The grant plan.
        entity: The satellite entity.
        snapshot: The state, if present.

    Returns:
        The payload; there is no state topic.
    """
    return _with_command(base_config(plan, entity, snapshot), plan, entity)


def no_states(plan: GrantPlan, entity: SatelliteEntity, snapshot: EntitySnapshot) -> tuple[Message, ...]:
    """Build the (empty) state of a kind that has no state topic.

    Args:
        plan: The grant plan.
        entity: The satellite entity.
        snapshot: An available state.

    Returns:
        An empty tuple.
    """
    del plan, entity, snapshot
    return ()
