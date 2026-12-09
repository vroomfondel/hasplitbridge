"""Discovery and state builders of display-only satellite entities (``sensor`` and ``binary_sensor``) (pure).

Used for the granted ``sensor`` and ``binary_sensor`` (1:1 with device class, unit, state class and options) and for
every grant that has no command topic although its domain needs one (platforms ``light``, ``switch``, ``fan``, ``lock``,
``number``, ``select``, ``button`` and ``scene`` require ``command_topic`` in Home Assistant). The display variants are:

====================================  ====================  ==========================================================
Main domain                           Satellite entity      State
====================================  ====================  ==========================================================
``light``, ``switch``, ``fan``,       ``binary_sensor``     ``ON`` / ``OFF``
``input_boolean``
``lock``                              ``binary_sensor``     device class ``lock``: ``OFF`` only if locked, else ``ON``
``script``                            ``binary_sensor``     device class ``running``: ``ON`` while the script runs
``number``, ``input_number``          ``sensor``            the number, unit from the entity
``select``, ``input_select``          ``sensor``            device class ``enum`` with the entity's options
``button``, ``input_button``,         ``sensor``            the main entity's state (the time of the last press or
``scene``                                                   activation, or ``unknown``)
====================================  ====================  ==========================================================

The ``None`` payload resets a sensor or binary sensor to ``unknown`` (documentation reading).
"""

from hasplitbridge.hamodel import EntitySnapshot
from hasplitbridge.mapping_common import PAYLOAD_RESET
from hasplitbridge.mapping_common import Config
from hasplitbridge.mapping_common import base_config
from hasplitbridge.mapping_common import known_state
from hasplitbridge.mapping_simple import numeric_state
from hasplitbridge.mapping_types import GrantPlan
from hasplitbridge.mapping_types import Message
from hasplitbridge.mapping_types import SatelliteEntity
from hasplitbridge.mapping_types import StateChannel
from hasplitbridge.payloads import MAX_TEXT_LENGTH

SENSOR_STATE_CLASSES: frozenset[str] = frozenset({"measurement", "measurement_angle", "total", "total_increasing"})
"""State classes of a sensor that are passed on."""

_ENUM = "enum"


def _with_state_topic(plan: GrantPlan, entity: SatelliteEntity, snapshot: EntitySnapshot | None) -> Config:
    """Build the common payload plus the state topic.

    Args:
        plan: The grant plan.
        entity: The satellite entity.
        snapshot: The state, if present.

    Returns:
        A new dict.
    """
    config = base_config(plan, entity, snapshot)
    config["state_topic"] = plan.state_topic(StateChannel.state)
    return config


def _state(plan: GrantPlan, payload: str) -> tuple[Message, ...]:
    """Wrap a payload as the one message of the ``state`` channel.

    Args:
        plan: The grant plan.
        payload: The payload.

    Returns:
        A one-element tuple.
    """
    return (Message(topic=plan.state_topic(StateChannel.state), payload=payload),)


def sensor_discovery(plan: GrantPlan, entity: SatelliteEntity, snapshot: EntitySnapshot | None) -> Config:
    """Build the discovery payload of a granted sensor, 1:1.

    ``options`` is only sent for device class ``enum`` and then without unit and state class (the platform forbids the
    combination).

    Args:
        plan: The grant plan.
        entity: The satellite entity.
        snapshot: The state, if present.

    Returns:
        The payload.
    """
    config = _with_state_topic(plan, entity, snapshot)
    if snapshot is None:
        return config
    device_class = snapshot.device_class
    if device_class is not None:
        config["device_class"] = device_class
    if device_class == _ENUM and snapshot.options:
        config["options"] = snapshot.options
        return config
    if snapshot.unit_of_measurement is not None:
        config["unit_of_measurement"] = snapshot.unit_of_measurement
    if snapshot.state_class in SENSOR_STATE_CLASSES:
        config["state_class"] = snapshot.state_class
    if snapshot.suggested_display_precision is not None:
        config["suggested_display_precision"] = snapshot.suggested_display_precision
    return config


def sensor_states(plan: GrantPlan, entity: SatelliteEntity, snapshot: EntitySnapshot) -> tuple[Message, ...]:
    """Build the state of a granted sensor.

    Args:
        plan: The grant plan.
        entity: The satellite entity.
        snapshot: An available state.

    Returns:
        The state text (capped at 255 characters), or the reset payload for ``unknown`` and for an enum state that is
        not one of the options.
    """
    del entity
    state = known_state(snapshot)
    if state is None:
        return _state(plan, PAYLOAD_RESET)
    if snapshot.device_class == _ENUM and snapshot.options and state not in snapshot.options:
        return _state(plan, PAYLOAD_RESET)
    return _state(plan, state[:MAX_TEXT_LENGTH])


def binary_sensor_discovery(plan: GrantPlan, entity: SatelliteEntity, snapshot: EntitySnapshot | None) -> Config:
    """Build the discovery payload of a granted binary sensor, 1:1.

    Args:
        plan: The grant plan.
        entity: The satellite entity.
        snapshot: The state, if present.

    Returns:
        The payload.
    """
    config = _with_state_topic(plan, entity, snapshot)
    if snapshot is not None and snapshot.device_class is not None:
        config["device_class"] = snapshot.device_class
    return config


def onoff_states(plan: GrantPlan, entity: SatelliteEntity, snapshot: EntitySnapshot) -> tuple[Message, ...]:
    """Build the ``ON``/``OFF`` state of a binary sensor.

    Args:
        plan: The grant plan.
        entity: The satellite entity.
        snapshot: An available state.

    Returns:
        ``ON`` for ``on``, ``OFF`` for ``off``, else the reset payload.
    """
    del entity
    return _state(plan, {"on": "ON", "off": "OFF"}.get(snapshot.state, PAYLOAD_RESET))


def onoff_binary_discovery(plan: GrantPlan, entity: SatelliteEntity, snapshot: EntitySnapshot | None) -> Config:
    """Build the discovery payload of the binary sensor that shows a light, switch or fan.

    Args:
        plan: The grant plan.
        entity: The satellite entity.
        snapshot: The state, if present.

    Returns:
        The payload, without a device class.
    """
    return _with_state_topic(plan, entity, snapshot)


def lock_binary_discovery(plan: GrantPlan, entity: SatelliteEntity, snapshot: EntitySnapshot | None) -> Config:
    """Build the discovery payload of the binary sensor that shows a lock.

    Args:
        plan: The grant plan.
        entity: The satellite entity.
        snapshot: The state, if present.

    Returns:
        The payload with device class ``lock``.
    """
    config = _with_state_topic(plan, entity, snapshot)
    config["device_class"] = "lock"
    return config


def lock_binary_states(plan: GrantPlan, entity: SatelliteEntity, snapshot: EntitySnapshot) -> tuple[Message, ...]:
    """Build the state of the binary sensor that shows a lock (``ON`` means unlocked).

    Args:
        plan: The grant plan.
        entity: The satellite entity.
        snapshot: An available state.

    Returns:
        ``OFF`` only for ``locked``; every other known state (unlocked, locking, unlocking, jammed, open) is ``ON``
        because the door is not securely locked; the reset payload for ``unknown``.
    """
    del entity
    state = known_state(snapshot)
    if state is None:
        return _state(plan, PAYLOAD_RESET)
    return _state(plan, "OFF" if state == "locked" else "ON")


def script_binary_discovery(plan: GrantPlan, entity: SatelliteEntity, snapshot: EntitySnapshot | None) -> Config:
    """Build the discovery payload of the binary sensor that shows whether a script runs.

    Args:
        plan: The grant plan.
        entity: The satellite entity.
        snapshot: The state, if present.

    Returns:
        The payload with device class ``running``.
    """
    config = _with_state_topic(plan, entity, snapshot)
    config["device_class"] = "running"
    return config


def number_sensor_discovery(plan: GrantPlan, entity: SatelliteEntity, snapshot: EntitySnapshot | None) -> Config:
    """Build the discovery payload of the sensor that shows a number.

    Args:
        plan: The grant plan.
        entity: The satellite entity.
        snapshot: The state, if present.

    Returns:
        The payload with the unit of the entity, no device class.
    """
    config = _with_state_topic(plan, entity, snapshot)
    if snapshot is not None and snapshot.unit_of_measurement is not None:
        config["unit_of_measurement"] = snapshot.unit_of_measurement
    return config


def number_sensor_states(plan: GrantPlan, entity: SatelliteEntity, snapshot: EntitySnapshot) -> tuple[Message, ...]:
    """Build the state of the sensor that shows a number.

    Args:
        plan: The grant plan.
        entity: The satellite entity.
        snapshot: An available state.

    Returns:
        The number as plain text, or the reset payload.
    """
    del entity
    return _state(plan, numeric_state(snapshot))


def select_sensor_discovery(plan: GrantPlan, entity: SatelliteEntity, snapshot: EntitySnapshot | None) -> Config:
    """Build the discovery payload of the sensor that shows a selection.

    Args:
        plan: The grant plan.
        entity: The satellite entity.
        snapshot: The state, if present.

    Returns:
        The payload; device class ``enum`` with ``options`` when the entity's options are known.
    """
    config = _with_state_topic(plan, entity, snapshot)
    if snapshot is not None and snapshot.options:
        config["device_class"] = _ENUM
        config["options"] = snapshot.options
    return config


def select_sensor_states(plan: GrantPlan, entity: SatelliteEntity, snapshot: EntitySnapshot) -> tuple[Message, ...]:
    """Build the state of the sensor that shows a selection.

    Args:
        plan: The grant plan.
        entity: The satellite entity.
        snapshot: An available state.

    Returns:
        The selected option, or the reset payload if it is not one of the entity's options.
    """
    del entity
    state = known_state(snapshot)
    if state is None or (snapshot.options and state not in snapshot.options):
        return _state(plan, PAYLOAD_RESET)
    return _state(plan, state[:MAX_TEXT_LENGTH])


def text_sensor_discovery(plan: GrantPlan, entity: SatelliteEntity, snapshot: EntitySnapshot | None) -> Config:
    """Build the discovery payload of the sensor that shows a button, scene or similar by its state text.

    Args:
        plan: The grant plan.
        entity: The satellite entity.
        snapshot: The state, if present.

    Returns:
        The payload, without device class or unit.
    """
    return _with_state_topic(plan, entity, snapshot)


def text_sensor_states(plan: GrantPlan, entity: SatelliteEntity, snapshot: EntitySnapshot) -> tuple[Message, ...]:
    """Build the state of the sensor that shows the state text of the main entity.

    Args:
        plan: The grant plan.
        entity: The satellite entity.
        snapshot: An available state.

    Returns:
        The state text capped at 255 characters, or the reset payload for ``unknown``.
    """
    del entity
    state = known_state(snapshot)
    return _state(plan, PAYLOAD_RESET if state is None else state[:MAX_TEXT_LENGTH])
