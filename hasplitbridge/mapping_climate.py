"""Discovery and state builders of the climate entity (MQTT ``climate``) (pure).

Facts used (documentation reading): every command topic of the MQTT climate is optional; ``modes`` must be a subset of
``auto, off, cool, heat, dry, fan_only`` (a main-instance mode such as ``heat_cool`` is dropped, and its state is
published as the reset payload); ``temperature_unit`` is ``C`` or ``F``; a ``None`` payload resets a state.

There is NO ``mode_command_topic`` and no ``power_command_topic`` in any case (FR-12: the HVAC mode is display only).
Because a ``mode_state_topic`` is always present the mode is not optimistic, so a mode button in the satellite UI
publishes nothing and the displayed mode only follows the main instance. The target temperature, fan mode and preset
mode are only shown in the satellite if their command topic exists (Home Assistant exposes a feature only with its
command topic), so in read mode the satellite shows the HVAC mode, the HVAC action and the current temperature.
"""

import math

from hasplitbridge.grants import Action
from hasplitbridge.hamodel import EntitySnapshot
from hasplitbridge.mapping_common import PAYLOAD_RESET
from hasplitbridge.mapping_common import Config
from hasplitbridge.mapping_common import base_config
from hasplitbridge.mapping_limits import HVAC_MODES_MQTT
from hasplitbridge.mapping_limits import SANE_TEMPERATURE_RANGE
from hasplitbridge.mapping_limits import allowed_choices
from hasplitbridge.mapping_limits import format_number
from hasplitbridge.mapping_limits import temperature_range
from hasplitbridge.mapping_limits import whole
from hasplitbridge.mapping_types import CommandChannel
from hasplitbridge.mapping_types import GrantPlan
from hasplitbridge.mapping_types import Message
from hasplitbridge.mapping_types import SatelliteEntity
from hasplitbridge.mapping_types import StateChannel

HVAC_ACTIONS: frozenset[str] = frozenset({"off", "heating", "cooling", "drying", "idle", "fan"})
"""The values of ``action_topic`` the MQTT climate documents."""


def _hvac_modes(snapshot: EntitySnapshot | None) -> tuple[str, ...]:
    """Reduce the main entity's HVAC modes to those the MQTT climate accepts.

    Args:
        snapshot: The state, if present.

    Returns:
        The modes in the MQTT default order, possibly empty.
    """
    offered = snapshot.hvac_modes if snapshot is not None else ()
    return tuple(mode for mode in HVAC_MODES_MQTT if mode in offered)


def climate_discovery(plan: GrantPlan, entity: SatelliteEntity, snapshot: EntitySnapshot | None) -> Config:
    """Build the discovery payload of an MQTT climate.

    Args:
        plan: The grant plan.
        entity: The satellite entity.
        snapshot: The state, if present.

    Returns:
        The payload. ``min_temp``/``max_temp`` are the entity's range intersected with the grant limit; an empty
        intersection omits them (every temperature is then rejected).
    """
    config = base_config(plan, entity, snapshot)
    config["temperature_unit"] = plan.context.temperature_unit.mqtt_value
    config["current_temperature_topic"] = plan.state_topic(StateChannel.current_temperature)
    config["action_topic"] = plan.state_topic(StateChannel.action)
    modes = _hvac_modes(snapshot)
    if modes:
        config["modes"] = modes
        config["mode_state_topic"] = plan.state_topic(StateChannel.mode)
    if entity.route(CommandChannel.set_temperature) is not None:
        config["temperature_command_topic"] = plan.command_topic(CommandChannel.set_temperature)
        config["temperature_state_topic"] = plan.state_topic(StateChannel.target_temperature)
        span = temperature_range(plan, snapshot)
        if span is not None:
            if span[0] > SANE_TEMPERATURE_RANGE[0]:
                config["min_temp"] = whole(span[0])
            if span[1] < SANE_TEMPERATURE_RANGE[1]:
                config["max_temp"] = whole(span[1])
        if snapshot is not None and snapshot.target_temp_step is not None:
            config["temp_step"] = whole(snapshot.target_temp_step)
    fan_modes = allowed_choices(plan, snapshot, Action.set_fan_mode)
    if entity.route(CommandChannel.set_fan_mode) is not None and fan_modes:
        config["fan_mode_command_topic"] = plan.command_topic(CommandChannel.set_fan_mode)
        config["fan_mode_state_topic"] = plan.state_topic(StateChannel.fan_mode)
        config["fan_modes"] = fan_modes
    preset_modes = allowed_choices(plan, snapshot, Action.set_preset_mode)
    if entity.route(CommandChannel.set_preset_mode) is not None and preset_modes:
        config["preset_mode_command_topic"] = plan.command_topic(CommandChannel.set_preset_mode)
        config["preset_mode_state_topic"] = plan.state_topic(StateChannel.preset_mode)
        config["preset_modes"] = preset_modes
    return config


def _temperature(value: float | None) -> str:
    """Render a temperature or the reset payload.

    Args:
        value: The temperature, if reported.

    Returns:
        Plain text.
    """
    return PAYLOAD_RESET if value is None or not math.isfinite(value) else format_number(value)


def climate_states(plan: GrantPlan, entity: SatelliteEntity, snapshot: EntitySnapshot) -> tuple[Message, ...]:
    """Build the state messages of a climate entity.

    Args:
        plan: The grant plan.
        entity: The satellite entity.
        snapshot: An available state.

    Returns:
        Mode, action and current temperature always; target temperature, fan mode and preset mode only where the
        satellite entity has the matching command topic.
    """
    messages: list[Message] = []
    modes = _hvac_modes(snapshot)
    if modes:
        messages.append(
            Message(
                topic=plan.state_topic(StateChannel.mode),
                payload=snapshot.state if snapshot.state in modes else PAYLOAD_RESET,
            )
        )
    action = snapshot.hvac_action
    messages.append(
        Message(
            topic=plan.state_topic(StateChannel.action),
            payload=action if action in HVAC_ACTIONS and action is not None else PAYLOAD_RESET,
        )
    )
    messages.append(
        Message(
            topic=plan.state_topic(StateChannel.current_temperature), payload=_temperature(snapshot.current_temperature)
        )
    )
    if entity.route(CommandChannel.set_temperature) is not None:
        messages.append(
            Message(
                topic=plan.state_topic(StateChannel.target_temperature),
                payload=_temperature(snapshot.target_temperature),
            )
        )
    fan_modes = allowed_choices(plan, snapshot, Action.set_fan_mode)
    if entity.route(CommandChannel.set_fan_mode) is not None and fan_modes:
        current = snapshot.fan_mode
        messages.append(
            Message(
                topic=plan.state_topic(StateChannel.fan_mode),
                payload=current if current is not None and current in fan_modes else PAYLOAD_RESET,
            )
        )
    preset_modes = allowed_choices(plan, snapshot, Action.set_preset_mode)
    if entity.route(CommandChannel.set_preset_mode) is not None and preset_modes:
        preset = snapshot.preset_mode
        messages.append(
            Message(
                topic=plan.state_topic(StateChannel.preset_mode),
                payload=preset if preset is not None and preset in preset_modes else PAYLOAD_RESET,
            )
        )
    return tuple(messages)
