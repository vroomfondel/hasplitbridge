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

Unknown values (documentation reading, see ``docs/REQUIREMENTS.md``): the ``None`` payload resets a sensor to
``unknown`` only where a numeric value is expected (``device_class``, ``state_class``, ``unit_of_measurement`` or
``suggested_display_precision`` set); on a plain text sensor it would show the text ``None``, and on a ``device_class:
enum`` sensor a payload outside ``options`` is an error. So a plain text sensor publishes the placeholder
:data:`~hasplitbridge.mapping_common.PAYLOAD_UNKNOWN`, an enum sensor advertises that placeholder as one extra option
and publishes it for an unknown or not offered state, and a payload is never empty (an empty payload is ignored by
Home Assistant and means deletion for the runner). The binary sensor documents no reset and cannot show text, so it
keeps ``None``.
"""

from hasplitbridge.grants import Action
from hasplitbridge.hamodel import EntitySnapshot
from hasplitbridge.mapping_common import PAYLOAD_RESET
from hasplitbridge.mapping_common import PAYLOAD_UNKNOWN
from hasplitbridge.mapping_common import Config
from hasplitbridge.mapping_common import base_config
from hasplitbridge.mapping_common import known_state
from hasplitbridge.mapping_common import sendable
from hasplitbridge.mapping_common import text_payload
from hasplitbridge.mapping_limits import allowed_choices
from hasplitbridge.mapping_simple import numeric_state
from hasplitbridge.mapping_types import GrantPlan
from hasplitbridge.mapping_types import Message
from hasplitbridge.mapping_types import SatelliteEntity
from hasplitbridge.mapping_types import StateChannel
from hasplitbridge.policy import AllowList
from hasplitbridge.policy import effective_allow_list

SENSOR_STATE_CLASSES: frozenset[str] = frozenset({"measurement", "measurement_angle", "total", "total_increasing"})
"""State classes of a sensor that are passed on."""

_ENUM = "enum"


def enum_options(options: tuple[str, ...]) -> tuple[str, ...]:
    """Build the ``options`` of an enum sensor: the choices plus the placeholder for an unknown value.

    Args:
        options: The choices, already filtered.

    Returns:
        The choices without duplicates, then :data:`PAYLOAD_UNKNOWN` unless it is among them.
    """
    return tuple(dict.fromkeys((*options, PAYLOAD_UNKNOWN)))


def _sensor_options(snapshot: EntitySnapshot) -> tuple[str, ...]:
    """List the options of an enum sensor that can be advertised.

    Args:
        snapshot: The state.

    Returns:
        The entity's options that pass the shared choice predicate; empty unless the device class is ``enum``.
    """
    return sendable(snapshot.options) if snapshot.device_class == _ENUM else ()


def _numeric_expected(snapshot: EntitySnapshot) -> bool:
    """Tell whether the discovery of a granted sensor marks its value as numeric (the ``None`` reset applies).

    Args:
        snapshot: The state.

    Returns:
        True if a device class other than enum, a unit, a state class or a display precision is advertised.
    """
    device_class = snapshot.device_class
    return (
        (device_class is not None and device_class != _ENUM)
        or snapshot.unit_of_measurement is not None
        or snapshot.state_class in SENSOR_STATE_CLASSES
        or snapshot.suggested_display_precision is not None
    )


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
    combination), with the placeholder as one extra option. An enum sensor without any advertisable option is sent
    without a device class.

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
    options = _sensor_options(snapshot)
    if options:
        config["device_class"] = _ENUM
        config["options"] = enum_options(options)
        return config
    if snapshot.device_class is not None and snapshot.device_class != _ENUM:
        config["device_class"] = snapshot.device_class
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
        For an enum sensor the state if it is one of the options, else the placeholder; for a numeric sensor the state
        (capped at 255 characters) or the reset payload for ``unknown``; for a plain text sensor the state or the
        placeholder. Never empty.
    """
    del entity
    state = known_state(snapshot)
    options = _sensor_options(snapshot)
    if options:
        return _state(plan, state if state is not None and state in options else PAYLOAD_UNKNOWN)
    if _numeric_expected(snapshot):
        return _state(plan, PAYLOAD_RESET if not state else state)
    return _state(plan, text_payload(state))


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
        The number as plain text; if the state is no number the reset payload for a sensor with a unit (a numeric
        value is expected) and the placeholder for a sensor without one.
    """
    del entity
    reset = PAYLOAD_RESET if snapshot.unit_of_measurement is not None else PAYLOAD_UNKNOWN
    return _state(plan, numeric_state(snapshot, reset))


def _display_choices(plan: GrantPlan, snapshot: EntitySnapshot | None) -> tuple[tuple[str, ...], bool]:
    """Find what the select sensor may show: the same allowed choices as the control path.

    Args:
        plan: The grant plan of a select grant.
        snapshot: The state, if present.

    Returns:
        The allowed choices, and whether the grant restricts the options with a list of its own.
    """
    grant = plan.entity_grant
    restricted = grant is not None and effective_allow_list(grant, AllowList.options) is not None
    return allowed_choices(plan, snapshot, Action.select_option), restricted


def select_sensor_discovery(plan: GrantPlan, entity: SatelliteEntity, snapshot: EntitySnapshot | None) -> Config:
    """Build the discovery payload of the sensor that shows a selection.

    Args:
        plan: The grant plan.
        entity: The satellite entity.
        snapshot: The state, if present.

    Returns:
        The payload; device class ``enum`` with the allowed choices (the entity's options intersected with the grant's
        ``options`` list) plus the placeholder, if there are any, else a plain text sensor.
    """
    config = _with_state_topic(plan, entity, snapshot)
    choices, _ = _display_choices(plan, snapshot)
    if choices:
        config["device_class"] = _ENUM
        config["options"] = enum_options(choices)
    return config


def select_sensor_states(plan: GrantPlan, entity: SatelliteEntity, snapshot: EntitySnapshot) -> tuple[Message, ...]:
    """Build the state of the sensor that shows a selection.

    Args:
        plan: The grant plan.
        entity: The satellite entity.
        snapshot: An available state.

    Returns:
        The selected option if it is an allowed choice, else the placeholder. Without any choice the sensor is plain
        text: the state, or the placeholder if the grant restricts the options (nothing may be shown) or the state
        is unknown.
    """
    del entity
    state = known_state(snapshot)
    choices, restricted = _display_choices(plan, snapshot)
    if choices:
        return _state(plan, state if state is not None and state in choices else PAYLOAD_UNKNOWN)
    return _state(plan, PAYLOAD_UNKNOWN if restricted else text_payload(state))


ALARM_STATES: tuple[str, ...] = (
    "disarmed",
    "armed_home",
    "armed_away",
    "armed_night",
    "armed_vacation",
    "armed_custom_bypass",
    "pending",
    "arming",
    "disarming",
    "triggered",
)
"""The states of a Home Assistant alarm control panel; the options of the sensor that shows one."""


def alarm_sensor_discovery(plan: GrantPlan, entity: SatelliteEntity, snapshot: EntitySnapshot | None) -> Config:
    """Build the discovery payload of the sensor that shows an alarm control panel.

    The MQTT alarm control panel requires a ``command_topic``, and a satellite may never arm or disarm, so the panel
    is shown as a sensor.

    Args:
        plan: The grant plan.
        entity: The satellite entity.
        snapshot: The state, if present.

    Returns:
        The payload: device class ``enum`` with the fixed alarm states plus the placeholder.
    """
    config = _with_state_topic(plan, entity, snapshot)
    config["device_class"] = _ENUM
    config["options"] = enum_options(ALARM_STATES)
    return config


def alarm_sensor_states(plan: GrantPlan, entity: SatelliteEntity, snapshot: EntitySnapshot) -> tuple[Message, ...]:
    """Build the state of the sensor that shows an alarm control panel.

    Args:
        plan: The grant plan.
        entity: The satellite entity.
        snapshot: An available state.

    Returns:
        The raw state of the panel if it is one of :data:`ALARM_STATES`, else the placeholder.
    """
    del entity
    return _state(plan, snapshot.state if snapshot.state in ALARM_STATES else PAYLOAD_UNKNOWN)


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
        The state text capped at 255 characters, or the placeholder for ``unknown`` and for an empty state.
    """
    del entity
    return _state(plan, text_payload(known_state(snapshot)))
