"""Mapping of grants and main-instance states to the satellite: plan, discovery and state messages (pure).

A :class:`SatellitePlan` is built once per satellite from its grant file, the context and the guard classification
(:func:`build_plan`). Everything that does not depend on a state is fixed in the plan: which satellite entities exist,
their component and object id (hence the set of expected discovery topics), and their command routes. Everything that
depends on a state is a function of the plan and a state snapshot: discovery payloads (limits, options and
capabilities follow the main entity) and state messages.

Fixed by the plan: the entity kinds and components, hence the discovery topics, and the command routes. A value that
the platform cannot offer without a range (the ``number``) never changes the component; it stays a ``number`` and is
published ``offline`` while its range is unknown (see :func:`grant_state_messages`). Collisions between satellite
entities are load-time errors (:func:`build_plan`).

Availability (US-009): an absent entity and an ``unavailable`` entity give ``offline`` on the per-grant availability
topic and no state messages, so the satellite shows the entity as unavailable and the last state is not overwritten.
An ``unknown`` entity is available with an unknown state (reset payload, JSON ``null``). A free button has no main
entity and no per-grant availability.

A runtime change (a guard label newly set, FR-21) is expressed by building a NEW plan with the new guard map: the
component of the entity may change (``switch`` to ``binary_sensor``), so the set of
:attr:`SatellitePlan.expected_discovery_topics` changes. The runner publishes the new discovery configs and deletes
every retained config topic that is not in the new set (an empty retained payload, see :func:`removal_message`); old
command topics are no longer routed by the new plan, so they are rejected as ``unknown_topic`` from then on. The unique
id is the same for the old and the new component, so the removals should be published BEFORE the new configs.

EXTENSION POINT for grants that yield several satellite entities (``media_player``, ``remote``):
:func:`decomposed_entities`. See the docstring there.
"""

from collections.abc import Callable
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from types import MappingProxyType

from pydantic import BaseModel
from pydantic import ConfigDict

from hasplitbridge.grants import Action
from hasplitbridge.grants import ButtonGrant
from hasplitbridge.grants import Domain
from hasplitbridge.grants import EntityGrant
from hasplitbridge.grants import Grant
from hasplitbridge.grants import JsonValue
from hasplitbridge.grants import SatelliteConfig
from hasplitbridge.hamodel import EntitySnapshot
from hasplitbridge.mapping_climate import climate_discovery
from hasplitbridge.mapping_climate import climate_states
from hasplitbridge.mapping_common import Config
from hasplitbridge.mapping_common import availability_payload
from hasplitbridge.mapping_common import is_available
from hasplitbridge.mapping_cover import cover_discovery
from hasplitbridge.mapping_cover import cover_states
from hasplitbridge.mapping_display import alarm_sensor_discovery
from hasplitbridge.mapping_display import alarm_sensor_states
from hasplitbridge.mapping_display import binary_sensor_discovery
from hasplitbridge.mapping_display import lock_binary_discovery
from hasplitbridge.mapping_display import lock_binary_states
from hasplitbridge.mapping_display import number_sensor_discovery
from hasplitbridge.mapping_display import number_sensor_states
from hasplitbridge.mapping_display import onoff_binary_discovery
from hasplitbridge.mapping_display import onoff_states
from hasplitbridge.mapping_display import script_binary_discovery
from hasplitbridge.mapping_display import select_sensor_discovery
from hasplitbridge.mapping_display import select_sensor_states
from hasplitbridge.mapping_display import sensor_discovery
from hasplitbridge.mapping_display import sensor_states
from hasplitbridge.mapping_display import text_sensor_discovery
from hasplitbridge.mapping_display import text_sensor_states
from hasplitbridge.mapping_fan import fan_discovery
from hasplitbridge.mapping_fan import fan_states
from hasplitbridge.mapping_light import light_discovery
from hasplitbridge.mapping_light import light_states
from hasplitbridge.mapping_media import button_discovery as media_button_discovery
from hasplitbridge.mapping_media import media_entities
from hasplitbridge.mapping_media import mute_discovery as media_mute_discovery
from hasplitbridge.mapping_media import mute_states as media_mute_states
from hasplitbridge.mapping_media import no_states as media_no_states
from hasplitbridge.mapping_media import power_discovery as media_power_discovery
from hasplitbridge.mapping_media import power_states as media_power_states
from hasplitbridge.mapping_media import source_discovery as media_source_discovery
from hasplitbridge.mapping_media import source_states as media_source_states
from hasplitbridge.mapping_media import state_discovery as media_state_discovery
from hasplitbridge.mapping_media import state_states as media_state_states
from hasplitbridge.mapping_media import title_discovery as media_title_discovery
from hasplitbridge.mapping_media import title_states as media_title_states
from hasplitbridge.mapping_media import volume_discovery as media_volume_discovery
from hasplitbridge.mapping_media import volume_states as media_volume_states
from hasplitbridge.mapping_remote import remote_activity_discovery
from hasplitbridge.mapping_remote import remote_activity_sensor_discovery
from hasplitbridge.mapping_remote import remote_activity_sensor_states
from hasplitbridge.mapping_remote import remote_activity_states
from hasplitbridge.mapping_remote import remote_button_discovery
from hasplitbridge.mapping_remote import remote_power_discovery
from hasplitbridge.mapping_remote import remote_power_states
from hasplitbridge.mapping_remote import remote_specs
from hasplitbridge.mapping_simple import button_discovery
from hasplitbridge.mapping_simple import lock_discovery
from hasplitbridge.mapping_simple import lock_states
from hasplitbridge.mapping_simple import no_states
from hasplitbridge.mapping_simple import number_discovery
from hasplitbridge.mapping_simple import number_range_usable
from hasplitbridge.mapping_simple import number_states
from hasplitbridge.mapping_simple import scene_discovery
from hasplitbridge.mapping_simple import select_discovery
from hasplitbridge.mapping_simple import select_states
from hasplitbridge.mapping_simple import switch_discovery
from hasplitbridge.mapping_simple import switch_states
from hasplitbridge.mapping_tracker import tracker_discovery
from hasplitbridge.mapping_tracker import tracker_states
from hasplitbridge.mapping_types import CommandChannel
from hasplitbridge.mapping_types import CommandRoute
from hasplitbridge.mapping_types import DiscoveryPayload
from hasplitbridge.mapping_types import EntityKind
from hasplitbridge.mapping_types import GrantPlan
from hasplitbridge.mapping_types import Message
from hasplitbridge.mapping_types import PayloadKind
from hasplitbridge.mapping_types import PlanContext
from hasplitbridge.mapping_types import SatelliteEntity
from hasplitbridge.mapping_types import StateChannel
from hasplitbridge.mapping_types import canonical_json
from hasplitbridge.policy import GuardReason
from hasplitbridge.policy import effective_actions
from hasplitbridge.ratelimit import LimitSpec
from hasplitbridge.topics import PAYLOAD_OFFLINE
from hasplitbridge.topics import Component
from hasplitbridge.topics import TopicRoot

type DiscoveryBuilder = Callable[[GrantPlan, SatelliteEntity, EntitySnapshot | None], Config]
"""Builds the discovery payload of one satellite entity from the plan and the (possibly absent) state."""

type StateBuilder = Callable[[GrantPlan, SatelliteEntity, EntitySnapshot], tuple[Message, ...]]
"""Builds the state messages of one satellite entity from an AVAILABLE state (availability is handled around it)."""

type ChannelBuilder = Callable[[GrantPlan, SatelliteEntity], frozenset[StateChannel]]
"""Lists the state channels a satellite entity can publish on, given what the grant and the guard make of it."""


@dataclass(frozen=True)
class Behaviour:
    """The builders of one entity kind.

    Attributes:
        discovery: Builds the discovery payload.
        states: Builds the state messages.
        channels: Builds the state channels the entity can publish on, for the clean-up of state topics. It follows
            the plan (grant, guard and effective actions, hence the routes); only what depends on the data (a cover's
            position and tilt, the fan modes and presets of a climate, the range of its target temperature, the
            direction of a fan) is listed although a snapshot may not publish it.
    """

    discovery: DiscoveryBuilder
    states: StateBuilder
    channels: ChannelBuilder


def _fixed(*channels: StateChannel) -> ChannelBuilder:
    """Build the channel list of a kind whose channels do not depend on the plan.

    Args:
        *channels: The channels.

    Returns:
        A builder that always returns them.
    """
    fixed = frozenset(channels)

    def build(plan: GrantPlan, entity: SatelliteEntity) -> frozenset[StateChannel]:
        """List the fixed channels.

        Args:
            plan: The grant plan.
            entity: The satellite entity.

        Returns:
            The channels.
        """
        del plan, entity
        return fixed

    return build


def _climate_channels(plan: GrantPlan, entity: SatelliteEntity) -> frozenset[StateChannel]:
    """List the state channels of a climate entity: the target, fan and preset channels only with their route.

    Args:
        plan: The grant plan.
        entity: The climate entity.

    Returns:
        The channels.
    """
    del plan
    optional = (
        (CommandChannel.set_temperature, StateChannel.target_temperature),
        (CommandChannel.set_fan_mode, StateChannel.fan_mode),
        (CommandChannel.set_preset_mode, StateChannel.preset_mode),
    )
    return frozenset(
        {StateChannel.mode, StateChannel.action, StateChannel.current_temperature}
        | {state for command, state in optional if entity.route(command) is not None}
    )


def _fan_channels(plan: GrantPlan, entity: SatelliteEntity) -> frozenset[StateChannel]:
    """List the state channels of a fan: the percentage and direction channels only with their route.

    Args:
        plan: The grant plan.
        entity: The fan entity.

    Returns:
        The channels.
    """
    del plan
    optional = (
        (CommandChannel.set_percentage, StateChannel.percentage),
        (CommandChannel.set_direction, StateChannel.direction),
    )
    return frozenset({StateChannel.state} | {state for command, state in optional if entity.route(command) is not None})


_STATE = _fixed(StateChannel.state)

BEHAVIOURS: Mapping[EntityKind, Behaviour] = MappingProxyType(
    {
        EntityKind.light: Behaviour(light_discovery, light_states, _STATE),
        EntityKind.switch: Behaviour(switch_discovery, switch_states, _STATE),
        EntityKind.cover: Behaviour(
            cover_discovery,
            cover_states,
            _fixed(StateChannel.state, StateChannel.position, StateChannel.tilt),
        ),
        EntityKind.climate: Behaviour(climate_discovery, climate_states, _climate_channels),
        EntityKind.fan: Behaviour(fan_discovery, fan_states, _fan_channels),
        EntityKind.lock: Behaviour(lock_discovery, lock_states, _STATE),
        EntityKind.number: Behaviour(number_discovery, number_states, _STATE),
        EntityKind.select: Behaviour(select_discovery, select_states, _STATE),
        EntityKind.button: Behaviour(button_discovery, no_states, _fixed()),
        EntityKind.scene: Behaviour(scene_discovery, no_states, _fixed()),
        EntityKind.script_button: Behaviour(button_discovery, no_states, _fixed()),
        EntityKind.free_button: Behaviour(button_discovery, no_states, _fixed()),
        EntityKind.sensor: Behaviour(sensor_discovery, sensor_states, _STATE),
        EntityKind.binary_sensor: Behaviour(binary_sensor_discovery, onoff_states, _STATE),
        EntityKind.onoff_binary_sensor: Behaviour(onoff_binary_discovery, onoff_states, _STATE),
        EntityKind.lock_binary_sensor: Behaviour(lock_binary_discovery, lock_binary_states, _STATE),
        EntityKind.script_binary_sensor: Behaviour(script_binary_discovery, onoff_states, _STATE),
        EntityKind.number_sensor: Behaviour(number_sensor_discovery, number_sensor_states, _STATE),
        EntityKind.select_sensor: Behaviour(select_sensor_discovery, select_sensor_states, _STATE),
        EntityKind.text_sensor: Behaviour(text_sensor_discovery, text_sensor_states, _STATE),
        EntityKind.tracker: Behaviour(tracker_discovery, tracker_states, _fixed(StateChannel.location)),
        EntityKind.alarm_sensor: Behaviour(alarm_sensor_discovery, alarm_sensor_states, _STATE),
        EntityKind.media_power: Behaviour(media_power_discovery, media_power_states, _fixed(StateChannel.power)),
        EntityKind.media_button: Behaviour(media_button_discovery, media_no_states, _fixed()),
        EntityKind.media_volume: Behaviour(media_volume_discovery, media_volume_states, _fixed(StateChannel.volume)),
        EntityKind.media_mute: Behaviour(media_mute_discovery, media_mute_states, _fixed(StateChannel.mute)),
        EntityKind.media_source: Behaviour(media_source_discovery, media_source_states, _fixed(StateChannel.source)),
        EntityKind.media_title: Behaviour(media_title_discovery, media_title_states, _fixed(StateChannel.title)),
        EntityKind.media_state: Behaviour(media_state_discovery, media_state_states, _STATE),
        EntityKind.remote_activity_select: Behaviour(
            remote_activity_discovery, remote_activity_states, _fixed(StateChannel.remote_activity)
        ),
        EntityKind.remote_activity_sensor: Behaviour(
            remote_activity_sensor_discovery, remote_activity_sensor_states, _fixed(StateChannel.remote_activity)
        ),
        EntityKind.remote_power_binary_sensor: Behaviour(
            remote_power_discovery, remote_power_states, _fixed(StateChannel.remote_power)
        ),
        EntityKind.remote_button: Behaviour(remote_button_discovery, no_states, _fixed()),
    }
)
"""The builders per entity kind; a decomposed grant adds its kinds here."""

_COMPONENTS: Mapping[EntityKind, Component] = MappingProxyType(
    {
        EntityKind.light: Component.LIGHT,
        EntityKind.switch: Component.SWITCH,
        EntityKind.cover: Component.COVER,
        EntityKind.climate: Component.CLIMATE,
        EntityKind.fan: Component.FAN,
        EntityKind.lock: Component.LOCK,
        EntityKind.number: Component.NUMBER,
        EntityKind.select: Component.SELECT,
        EntityKind.button: Component.BUTTON,
        EntityKind.scene: Component.SCENE,
        EntityKind.script_button: Component.BUTTON,
        EntityKind.free_button: Component.BUTTON,
        EntityKind.sensor: Component.SENSOR,
        EntityKind.binary_sensor: Component.BINARY_SENSOR,
        EntityKind.onoff_binary_sensor: Component.BINARY_SENSOR,
        EntityKind.lock_binary_sensor: Component.BINARY_SENSOR,
        EntityKind.script_binary_sensor: Component.BINARY_SENSOR,
        EntityKind.number_sensor: Component.SENSOR,
        EntityKind.select_sensor: Component.SENSOR,
        EntityKind.text_sensor: Component.SENSOR,
        EntityKind.tracker: Component.DEVICE_TRACKER,
        EntityKind.alarm_sensor: Component.SENSOR,
        EntityKind.media_power: Component.SWITCH,
        EntityKind.media_button: Component.BUTTON,
        EntityKind.media_volume: Component.NUMBER,
        EntityKind.media_mute: Component.SWITCH,
        EntityKind.media_source: Component.SELECT,
        EntityKind.media_title: Component.SENSOR,
        EntityKind.media_state: Component.SENSOR,
        EntityKind.remote_activity_select: Component.SELECT,
        EntityKind.remote_activity_sensor: Component.SENSOR,
        EntityKind.remote_power_binary_sensor: Component.BINARY_SENSOR,
        EntityKind.remote_button: Component.BUTTON,
    }
)
"""The MQTT platform of each entity kind."""

_STANDARD_KINDS: Mapping[Domain, tuple[EntityKind, EntityKind]] = MappingProxyType(
    {
        Domain.light: (EntityKind.light, EntityKind.onoff_binary_sensor),
        Domain.switch: (EntityKind.switch, EntityKind.onoff_binary_sensor),
        Domain.input_boolean: (EntityKind.switch, EntityKind.onoff_binary_sensor),
        Domain.cover: (EntityKind.cover, EntityKind.cover),
        Domain.climate: (EntityKind.climate, EntityKind.climate),
        Domain.fan: (EntityKind.fan, EntityKind.onoff_binary_sensor),
        Domain.lock: (EntityKind.lock, EntityKind.lock_binary_sensor),
        Domain.number: (EntityKind.number, EntityKind.number_sensor),
        Domain.input_number: (EntityKind.number, EntityKind.number_sensor),
        Domain.select: (EntityKind.select, EntityKind.select_sensor),
        Domain.input_select: (EntityKind.select, EntityKind.select_sensor),
        Domain.button: (EntityKind.button, EntityKind.text_sensor),
        Domain.input_button: (EntityKind.button, EntityKind.text_sensor),
        Domain.scene: (EntityKind.scene, EntityKind.text_sensor),
        Domain.script: (EntityKind.script_button, EntityKind.script_binary_sensor),
        Domain.sensor: (EntityKind.sensor, EntityKind.sensor),
        Domain.binary_sensor: (EntityKind.binary_sensor, EntityKind.binary_sensor),
        Domain.person: (EntityKind.tracker, EntityKind.tracker),
        Domain.device_tracker: (EntityKind.tracker, EntityKind.tracker),
        Domain.alarm_control_panel: (EntityKind.alarm_sensor, EntityKind.alarm_sensor),
    }
)
"""Per standard domain: the entity kind in control mode and the kind when nothing can be controlled."""

_ON_OFF = frozenset({Action.turn_on, Action.turn_off})


def _route(channel: CommandChannel, kind: PayloadKind, actions: frozenset[Action]) -> CommandRoute:
    """Build a command route.

    Args:
        channel: The channel.
        kind: The payload kind.
        actions: The allowed actions the route can use.

    Returns:
        The route.
    """
    return CommandRoute(channel=channel, kind=kind, actions=actions)


def _value_route(channel: CommandChannel, action: Action, effective: frozenset[Action]) -> tuple[CommandRoute, ...]:
    """Build the route of a one-action value channel if the action is allowed.

    Args:
        channel: The channel.
        action: The action the channel needs.
        effective: The effective actions.

    Returns:
        A one-element tuple, or an empty tuple.
    """
    if action not in effective:
        return ()
    return (_route(channel, PayloadKind.value, frozenset({action})),)


def _routes(kind: EntityKind, effective: frozenset[Action]) -> tuple[CommandRoute, ...]:
    """Build the command routes of a standard entity from its effective actions.

    Only channels whose action is allowed get a route. The platforms that require a ``command_topic`` (light, fan)
    get their ``set`` route as soon as anything is allowed. A fan whose grant allows only ``set_percentage`` or
    ``set_direction`` therefore has a ``set`` route with an empty action set (see
    :class:`~hasplitbridge.mapping_types.CommandRoute`): the topic must exist, and every ``ON`` or ``OFF`` on it is
    rejected as ``action_not_allowed``.

    Args:
        kind: The entity kind in control mode.
        effective: The effective actions; empty means display only.

    Returns:
        The routes, empty if nothing can be controlled.
    """
    if not effective:
        return ()
    match kind:
        case EntityKind.light:
            return (_route(CommandChannel.set, PayloadKind.light_json, effective),)
        case EntityKind.switch:
            return (_route(CommandChannel.set, PayloadKind.on_off, effective & _ON_OFF),)
        case EntityKind.cover:
            moves = effective & {Action.open, Action.close, Action.stop}
            return (
                *((_route(CommandChannel.set, PayloadKind.cover_command, frozenset(moves)),) if moves else ()),
                *_value_route(CommandChannel.set_position, Action.set_position, effective),
                *_value_route(CommandChannel.set_tilt, Action.set_tilt_position, effective),
            )
        case EntityKind.climate:
            return (
                *_value_route(CommandChannel.set_temperature, Action.set_temperature, effective),
                *_value_route(CommandChannel.set_fan_mode, Action.set_fan_mode, effective),
                *_value_route(CommandChannel.set_preset_mode, Action.set_preset_mode, effective),
            )
        case EntityKind.fan:
            return (
                _route(CommandChannel.set, PayloadKind.on_off, effective & _ON_OFF),
                *_value_route(CommandChannel.set_percentage, Action.set_percentage, effective),
                *_value_route(CommandChannel.set_direction, Action.set_direction, effective),
            )
        case EntityKind.lock:
            return (_route(CommandChannel.set, PayloadKind.lock_command, effective & {Action.lock, Action.unlock}),)
        case EntityKind.number:
            return _value_route(CommandChannel.set, Action.set_value, effective)
        case EntityKind.select:
            return _value_route(CommandChannel.set, Action.select_option, effective)
        case EntityKind.button:
            return (_route(CommandChannel.set, PayloadKind.press, effective & {Action.press}),)
        case EntityKind.scene:
            return (_route(CommandChannel.set, PayloadKind.scene_on, effective & {Action.activate}),)
        case EntityKind.script_button:
            return (_route(CommandChannel.set, PayloadKind.press, effective & {Action.start}),)
        case _:
            return ()


def make_entity(
    context: PlanContext,
    grant_id: str,
    kind: EntityKind,
    object_part: str,
    routes: tuple[CommandRoute, ...],
    suffix: str | None = None,
) -> SatelliteEntity:
    """Create a satellite entity with its identifiers.

    The unique id and the object id are ``hasplitbridge_<satellite>_<grant_id>`` plus ``_<suffix>``; the default
    entity id is ``<component>.<object_part>`` plus ``_<suffix>``.

    Args:
        context: The satellite-wide context.
        grant_id: The grant id.
        kind: The entity kind.
        object_part: The object part of the main entity id (or the free-button key).
        routes: The command routes.
        suffix: None for the only or main entity of a grant, else ``[a-z0-9_]+``.

    Returns:
        The entity.

    Raises:
        ValueError: If a name is not valid for a topic (raised by the topic builders).
    """
    component = _COMPONENTS[kind]
    tail = "" if suffix is None else f"_{suffix}"
    unique_id = f"hasplitbridge_{context.satellite}_{grant_id}{tail}"
    return SatelliteEntity(
        kind=kind,
        component=component,
        suffix=suffix,
        object_id=unique_id,
        unique_id=unique_id,
        default_entity_id=f"{component.value}.{object_part}{tail}",
        discovery_topic=context.root.discovery_config(component, unique_id),
        routes=routes,
    )


def decomposed_entities(
    grant: EntityGrant, context: PlanContext, guard: GuardReason | None, effective: frozenset[Action]
) -> tuple[SatelliteEntity, ...]:
    """EXTENSION POINT: the satellite entities of a decomposed grant (``media_player``, ``remote``).

    Not implemented yet. To add a domain: (1) add its entity kinds to ``EntityKind`` and ``_COMPONENTS``; (2) add a
    :class:`Behaviour` per kind to ``BEHAVIOURS`` (discovery builder, state builder, state channels), using
    :func:`hasplitbridge.mapping_common.base_config` for the common keys; (3) create the entities here with
    :func:`make_entity`, one per part, button or select, each with its own ``suffix`` and its own routes (reuse
    ``PayloadKind`` members or add new ones and the matching branch in ``commands.py``); (4) add channels to
    ``StateChannel`` / ``CommandChannel`` if needed; (5) use ``policy.effective_media_parts`` /
    ``policy.effective_remote`` for what exists, never re-derive it.

    Args:
        grant: A grant of a ``media_player`` or ``remote`` entity.
        context: The satellite-wide context.
        guard: Guard classification of the main entity.
        effective: Always empty for these domains (they have no ``actions``).

    Returns:
        The satellite entities once implemented.

    Raises:
        NotImplementedError: Always, until the decomposed domains are implemented.
    """
    del effective
    match grant.domain:
        case Domain.media_player:
            return media_entities(grant, context, guard, make_entity)
        case Domain.remote:
            object_part = grant.entity.partition(".")[2]
            return tuple(
                make_entity(context, grant.grant_id, spec.kind, object_part, spec.routes, suffix=spec.suffix)
                for spec in remote_specs(grant, context, guard)
            )
        case _:
            raise NotImplementedError(f"'{grant.domain}' is not a decomposed domain")


def entities_for_grant(
    grant: Grant, context: PlanContext, guard: GuardReason | None, effective: frozenset[Action]
) -> tuple[SatelliteEntity, ...]:
    """Create the satellite entities of one grant.

    Args:
        grant: The grant.
        context: The satellite-wide context.
        guard: Guard classification of the main entity.
        effective: The effective actions (see ``policy.effective_actions``); empty if display only.

    Returns:
        One entity for every standard domain and for a free button; none for a free button whose service is blocked
        globally; several for decomposed domains (not implemented).

    Raises:
        NotImplementedError: For a domain that is not a decomposed domain.
    """
    if isinstance(grant, ButtonGrant):
        if context.global_config.blocks_service(grant.service):
            return ()
        press = (_route(CommandChannel.set, PayloadKind.press, frozenset({Action.press})),)
        return (make_entity(context, grant.grant_id, EntityKind.free_button, grant.button, press),)
    if grant.domain in {Domain.media_player, Domain.remote}:
        return decomposed_entities(grant, context, guard, effective)
    control, display = _STANDARD_KINDS[grant.domain]
    kind = control if effective or control is display else display
    routes = _routes(kind, effective) if kind is control else ()
    object_part = grant.entity.partition(".")[2]
    return (make_entity(context, grant.grant_id, kind, object_part, routes),)


def freeze_config(value: JsonValue) -> JsonValue:
    """Make a discovery payload deeply immutable (mappings read-only, sequences tuples).

    Args:
        value: A JSON-like value.

    Returns:
        The immutable equivalent.
    """
    if isinstance(value, Mapping):
        return MappingProxyType({key: freeze_config(item) for key, item in value.items()})
    if isinstance(value, tuple | list):
        return tuple(freeze_config(item) for item in value)
    return value


def entity_discovery(plan: GrantPlan, entity: SatelliteEntity, snapshot: EntitySnapshot | None) -> DiscoveryPayload:
    """Build the discovery payload of one satellite entity.

    Args:
        plan: The grant plan.
        entity: One of the plan's entities.
        snapshot: The state of the main entity, None if it is absent (then the payload is minimal).

    Returns:
        The immutable payload; serialise it with :func:`canonical_json`.
    """
    config = BEHAVIOURS[entity.kind].discovery(plan, entity, snapshot)
    return MappingProxyType({key: freeze_config(item) for key, item in config.items()})


def removal_message(topic: str) -> Message:
    """Build the retained empty message that removes a discovery config (or clears a retained state).

    Args:
        topic: The topic to clear.

    Returns:
        The message with an empty payload.
    """
    return Message(topic=topic, payload="")


def _check_snapshot(plan: GrantPlan, snapshot: EntitySnapshot | None) -> None:
    """Check that a snapshot belongs to the grant.

    Args:
        plan: The grant plan.
        snapshot: The state.

    Raises:
        ValueError: If the snapshot is of another entity.
    """
    if snapshot is not None and snapshot.entity_id != plan.main_entity_id:
        raise ValueError("snapshot belongs to another entity than the grant")


def grant_discovery_messages(plan: GrantPlan, snapshot: EntitySnapshot | None) -> tuple[Message, ...]:
    """Build the discovery messages of one grant.

    Args:
        plan: The grant plan.
        snapshot: The state of its main entity, None if absent (and always None for a free button).

    Returns:
        One message per satellite entity, in plan order.

    Raises:
        ValueError: If the snapshot belongs to another entity.
    """
    _check_snapshot(plan, snapshot)
    return tuple(
        Message(topic=entity.discovery_topic, payload=canonical_json(entity_discovery(plan, entity, snapshot)))
        for entity in plan.entities
    )


def grant_state_messages(plan: GrantPlan, snapshot: EntitySnapshot | None) -> tuple[Message, ...]:
    """Build the state and availability messages of one grant, in publish order.

    For an available entity the state messages come first and ``online`` last, so the satellite never shows a
    stale state as available. For an absent or ``unavailable`` entity the only message is ``offline``. A free button
    has no state messages. A ``number`` whose range is unknown, empty or a single point (see
    :func:`~hasplitbridge.mapping_simple.number_range_usable`) is published ``offline`` although its state is current:
    it cannot offer a range Home Assistant accepts and the bridge honours, and takes no command.

    Args:
        plan: The grant plan.
        snapshot: The state of its main entity, None if absent.

    Returns:
        The messages to publish retained.

    Raises:
        ValueError: If the snapshot belongs to another entity.
    """
    _check_snapshot(plan, snapshot)
    if plan.main_entity_id is None:
        return ()
    availability_topic = plan.state_topic(StateChannel.availability)
    if snapshot is None or not is_available(snapshot):
        return (Message(topic=availability_topic, payload=availability_payload(snapshot)),)
    states = tuple(
        message for entity in plan.entities for message in BEHAVIOURS[entity.kind].states(plan, entity, snapshot)
    )
    usable = all(number_range_usable(plan, snapshot) for entity in plan.entities if entity.kind is EntityKind.number)
    payload = availability_payload(snapshot) if usable else PAYLOAD_OFFLINE
    return (*states, Message(topic=availability_topic, payload=payload))


class ResolvedCommand(BaseModel):
    """A command topic resolved to the plan that owns it.

    Attributes:
        grant: The grant plan.
        entity: The satellite entity.
        route: The route of the command channel.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    grant: GrantPlan
    entity: SatelliteEntity
    route: CommandRoute


class SatellitePlan(BaseModel):
    """All grants of one satellite, mapped.

    Attributes:
        satellite: The satellite name.
        root: The topic root.
        rate_limit: The satellite-wide rate limit as ``(count, seconds)``, or None.
        grants: The grant plans in file order.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    satellite: str
    root: TopicRoot
    rate_limit: LimitSpec | None
    grants: tuple[GrantPlan, ...]

    def grant(self, grant_id: str) -> GrantPlan | None:
        """Find a grant plan.

        Args:
            grant_id: The grant id.

        Returns:
            The plan, or None if the satellite has no such grant.
        """
        for plan in self.grants:
            if plan.grant_id == grant_id:
                return plan
        return None

    def grants_for_entity(self, entity_id: str) -> tuple[GrantPlan, ...]:
        """Find the grants that need a main-instance entity (FR-1: everything else is not passed on).

        Args:
            entity_id: The entity id of a state change.

        Returns:
            The plans, empty if the entity is not granted.
        """
        return tuple(plan for plan in self.grants if plan.main_entity_id == entity_id)

    @property
    def main_entity_ids(self) -> frozenset[str]:
        """The main-instance entities this satellite needs.

        Returns:
            The entity ids; the filter for state changes.
        """
        return frozenset(plan.main_entity_id for plan in self.grants if plan.main_entity_id is not None)

    @property
    def expected_discovery_topics(self) -> frozenset[str]:
        """The discovery topics that must exist, authoritative for the start-up clean-up (US-009).

        Returns:
            The topics; every other retained config topic of the satellite is surplus.
        """
        return frozenset(entity.discovery_topic for plan in self.grants for entity in plan.entities)

    @property
    def expected_state_topics(self) -> frozenset[str]:
        """The state topics that may exist, for the clean-up of retained state topics (US-009).

        Derived from what each entity can publish given the grant, the guard and the effective actions: a channel that
        needs a command route (target temperature, fan and preset mode of a climate, percentage and direction of a fan)
        is expected only with its route, so a narrowed grant gets the retained topics of the wider one removed. Only
        what depends on the data stays a superset (cover position and tilt, a fan's direction, the choices and target
        range of a climate).

        Returns:
            The topics of every channel the plan's entities can publish, plus the per-grant availability topics.
        """
        topics: set[str] = set()
        for plan in self.grants:
            if plan.main_entity_id is not None:
                topics.add(plan.state_topic(StateChannel.availability))
            for entity in plan.entities:
                topics.update(plan.state_topic(channel) for channel in BEHAVIOURS[entity.kind].channels(plan, entity))
        return frozenset(topics)

    def discovery_messages(self, snapshots: Mapping[str, EntitySnapshot]) -> tuple[Message, ...]:
        """Build all discovery messages.

        Args:
            snapshots: The states by entity id; an entity not in the mapping is absent.

        Returns:
            The messages in grant order.
        """
        return tuple(
            message
            for plan in self.grants
            for message in grant_discovery_messages(
                plan, None if plan.main_entity_id is None else snapshots.get(plan.main_entity_id)
            )
        )

    def state_messages(self, snapshots: Mapping[str, EntitySnapshot]) -> tuple[Message, ...]:
        """Build all state and availability messages.

        Args:
            snapshots: The states by entity id; an entity not in the mapping is absent.

        Returns:
            The messages in grant order.
        """
        return tuple(
            message
            for plan in self.grants
            for message in grant_state_messages(
                plan, None if plan.main_entity_id is None else snapshots.get(plan.main_entity_id)
            )
        )

    def resolve_command(self, topic: str) -> ResolvedCommand | None:
        """Resolve a received topic to a command route with the strict topic parser.

        Args:
            topic: The topic of a received message.

        Returns:
            The resolved route, or None if the topic is not a command topic of a route of this plan.
        """
        parsed = self.root.parse_command(topic)
        if parsed is None:
            return None
        plan = self.grant(parsed.grant_id)
        if plan is None:
            return None
        for entity in plan.entities:
            route = entity.route(parsed.channel)
            if route is not None:
                return ResolvedCommand(grant=plan, entity=entity, route=route)
        return None


def _describe(plan: GrantPlan, entity: SatelliteEntity) -> str:
    """Name a satellite entity for an error message.

    Args:
        plan: The grant plan.
        entity: One of its entities.

    Returns:
        For example ``grant 'tv' (media_player.example_tv, part 'power')``.
    """
    free = plan.button_grant
    source = f"button {free.button}" if free is not None else plan.main_entity_id or plan.grant_id
    part = "" if entity.suffix is None else f", part '{entity.suffix}'"
    return f"grant '{plan.grant_id}' ({source}{part})"


def _check_collisions(plans: Sequence[GrantPlan]) -> None:
    """Reject two satellite entities that share an identifier Home Assistant or the bridge keys on.

    Checked: the discovery topic, the ``unique_id`` within one component, the ``default_entity_id`` (Home Assistant
    would suffix one of two equal ids with ``_2`` and the generated Universal Media Player package could then name the
    wrong entity), every command topic and every state topic.

    Args:
        plans: The grant plans in file order.

    Raises:
        ValueError: With a message that names both owners and the identifier, for the first collision found.
    """
    seen: dict[tuple[str, str], tuple[int, str]] = {}

    def claim(kind: str, identifier: str, position: int, owner: str, scope: str = "") -> None:
        """Record an identifier or fail if another entity holds it.

        Args:
            kind: What the identifier is, for the message.
            identifier: The identifier.
            position: The index of the entity in plan order, so that two equal descriptions still differ.
            owner: Who uses it, for the message.
            scope: Extra key part when the identifier is unique only within a scope (the component).

        Raises:
            ValueError: If the identifier is already held by another entity.
        """
        key = (f"{kind}/{scope}", identifier)
        other = seen.setdefault(key, (position, owner))
        if other[0] != position:
            raise ValueError(f"{kind} '{identifier}' is used by both {other[1]} and {owner}")

    position = 0
    for plan in plans:
        for entity in plan.entities:
            position += 1
            owner = _describe(plan, entity)
            claim("discovery topic", entity.discovery_topic, position, owner)
            claim("unique_id", entity.unique_id, position, owner, scope=entity.component.value)
            claim("default_entity_id", entity.default_entity_id, position, owner)
            for route in entity.routes:
                claim("command topic", plan.command_topic(route.channel), position, owner)
            for channel in BEHAVIOURS[entity.kind].channels(plan, entity):
                claim("state topic", plan.state_topic(channel), position, owner)


def build_plan(
    config: SatelliteConfig, context: PlanContext, guards: Mapping[str, GuardReason | None]
) -> SatellitePlan:
    """Map all grants of a satellite.

    Args:
        config: The validated satellite file.
        context: The satellite-wide context; its satellite name and topic root must match the file.
        guards: Guard classification per main entity id (``policy.classify_guard``); a missing entry means not guarded.

    Returns:
        The plan.

    Raises:
        ValueError: If the context does not match the file, or two satellite entities collide: the message names both
            grants (and their entities) and the identifier that is used twice (see :func:`_check_collisions`).
    """
    if context.satellite != config.satellite or context.root.name != config.satellite:
        raise ValueError("context does not belong to the satellite of the file")
    plans: list[GrantPlan] = []
    for grant in config.grants:
        guard = guards.get(grant.entity) if isinstance(grant, EntityGrant) else None
        effective = (
            effective_actions(grant, context.global_config, guard)
            if isinstance(grant, EntityGrant) and grant.domain not in {Domain.media_player, Domain.remote}
            else frozenset[Action]()
        )
        entities = entities_for_grant(grant, context, guard, effective)
        plans.append(GrantPlan(grant=grant, context=context, guard=guard, effective=effective, entities=entities))
    _check_collisions(plans)
    satellite_limit = None if config.rate_limit is None else (config.rate_limit.count, config.rate_limit.seconds)
    return SatellitePlan(satellite=config.satellite, root=context.root, rate_limit=satellite_limit, grants=tuple(plans))


__all__ = [
    "BEHAVIOURS",
    "Behaviour",
    "ResolvedCommand",
    "SatellitePlan",
    "build_plan",
    "decomposed_entities",
    "entities_for_grant",
    "entity_discovery",
    "grant_discovery_messages",
    "grant_state_messages",
    "make_entity",
    "removal_message",
]
