"""Typed vocabulary of the mapping: channels, entity kinds, satellite entities, grant plans (pure: no I/O).

A grant yields one or more :class:`SatelliteEntity` values. Each has a component, an object id, command routes and
state channels of its own. The grant plan (:class:`GrantPlan`) collects them together with the facts of the grant
(effective actions, guard classification, context) that discovery building and command validation both need.
"""

import json
from collections.abc import Mapping
from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field
from pydantic import StringConstraints

from hasplitbridge.grants import Action
from hasplitbridge.grants import ButtonGrant
from hasplitbridge.grants import EntityGrant
from hasplitbridge.grants import GlobalConfig
from hasplitbridge.grants import Grant
from hasplitbridge.grants import JsonValue
from hasplitbridge.hamodel import TemperatureUnit
from hasplitbridge.policy import GuardReason
from hasplitbridge.registry import AreaRef
from hasplitbridge.topics import Component
from hasplitbridge.topics import TopicRoot

COMMAND_TOPIC_KEYS: frozenset[str] = frozenset(
    {
        "command_topic",
        "set_position_topic",
        "tilt_command_topic",
        "brightness_command_topic",
        "color_temp_command_topic",
        "effect_command_topic",
        "hs_command_topic",
        "rgb_command_topic",
        "rgbw_command_topic",
        "rgbww_command_topic",
        "white_command_topic",
        "xy_command_topic",
        "fan_mode_command_topic",
        "mode_command_topic",
        "power_command_topic",
        "preset_mode_command_topic",
        "swing_horizontal_mode_command_topic",
        "swing_mode_command_topic",
        "target_humidity_command_topic",
        "temperature_command_topic",
        "temperature_high_command_topic",
        "temperature_low_command_topic",
        "direction_command_topic",
        "oscillation_command_topic",
        "percentage_command_topic",
    }
)
"""Every option of the emitted platforms that makes Home Assistant publish a command (documentation reading); none of
them may appear without a command route, so a display-only entity has none."""

FORBIDDEN_DISCOVERY_KEYS: frozenset[str] = frozenset(
    {
        "mode_command_topic",
        "power_command_topic",
        "json_attributes_topic",
        "json_attributes_template",
        "command_template",
        "code_format",
    }
)
"""Options that must never appear in a discovery payload (HVAC mode command, attributes, templates, lock codes)."""


class StateChannel(StrEnum):
    """Channels below ``<root>/state/<grant_id>/``."""

    availability = "availability"
    state = "state"
    position = "position"
    tilt = "tilt"
    mode = "mode"
    action = "action"
    current_temperature = "current_temperature"
    target_temperature = "target_temperature"
    fan_mode = "fan_mode"
    preset_mode = "preset_mode"
    percentage = "percentage"
    direction = "direction"
    power = "power"
    volume = "volume"
    mute = "mute"
    source = "source"
    title = "title"  # type: ignore[assignment]  # the channel name shadows str.title
    remote_power = "remote_power"
    remote_activity = "remote_activity"
    location = "location"


class CommandChannel(StrEnum):
    """Channels below ``<root>/cmd/<grant_id>/``."""

    set = "set"
    set_position = "set_position"
    set_tilt = "set_tilt"
    set_temperature = "set_temperature"
    set_fan_mode = "set_fan_mode"
    set_preset_mode = "set_preset_mode"
    set_percentage = "set_percentage"
    set_direction = "set_direction"
    set_power = "set_power"
    set_volume = "set_volume"
    set_mute = "set_mute"
    set_source = "set_source"
    play = "play"
    pause = "pause"
    stop = "stop"
    next = "next"
    previous = "previous"
    set_activity = "set_activity"


class EntityKind(StrEnum):
    """What a satellite entity is; selects discovery builder, state builder and the command parsing."""

    light = "light"
    switch = "switch"
    cover = "cover"
    climate = "climate"
    fan = "fan"
    lock = "lock"
    number = "number"
    select = "select"
    button = "button"
    scene = "scene"
    script_button = "script_button"
    free_button = "free_button"
    sensor = "sensor"
    binary_sensor = "binary_sensor"
    onoff_binary_sensor = "onoff_binary_sensor"
    lock_binary_sensor = "lock_binary_sensor"
    script_binary_sensor = "script_binary_sensor"
    number_sensor = "number_sensor"
    select_sensor = "select_sensor"
    text_sensor = "text_sensor"
    tracker = "tracker"
    alarm_sensor = "alarm_sensor"
    media_power = "media_power"
    media_button = "media_button"
    media_volume = "media_volume"
    media_mute = "media_mute"
    media_source = "media_source"
    media_title = "media_title"
    media_state = "media_state"
    remote_activity_select = "remote_activity_select"
    remote_button = "remote_button"
    remote_power_binary_sensor = "remote_power_binary_sensor"
    remote_activity_sensor = "remote_activity_sensor"


class PayloadKind(StrEnum):
    """How the payload of a command route is parsed."""

    light_json = "light_json"
    on_off = "on_off"
    cover_command = "cover_command"
    lock_command = "lock_command"
    press = "press"
    scene_on = "scene_on"
    value = "value"
    media_part = "media_part"
    remote_activity = "remote_activity"
    remote_button = "remote_button"


class Message(BaseModel):
    """One MQTT message the bridge publishes; always retained.

    Attributes:
        topic: The topic.
        payload: The payload as text; an empty payload on a discovery topic removes the entity.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    topic: str
    payload: str


def _plain(value: JsonValue) -> JsonValue:
    """Turn read-only mappings into dicts so that the standard encoder accepts them.

    Args:
        value: A JSON-like value.

    Returns:
        An equal value built from dicts, tuples and scalars.
    """
    if isinstance(value, Mapping):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return tuple(_plain(item) for item in value)
    return value


def canonical_json(value: JsonValue) -> str:
    """Serialise a JSON-like value byte-stably.

    Keys are sorted, separators are compact and non-ASCII characters are kept, so equal values give equal text and a
    payload can be compared with the retained one before publishing it again.

    Args:
        value: A JSON-like value (tuples are written as arrays).

    Returns:
        The canonical JSON text.
    """
    return json.dumps(_plain(value), sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


BUTTON_CHANNEL_PREFIX = "button_"
"""Reserved prefix of the grant-defined button channels; no :class:`CommandChannel` member starts with it."""


class ButtonChannel(BaseModel):
    """A grant-defined command channel: the button of a remote, ``button_<key>`` below ``cmd/<grant_id>/``.

    The standard channels are the fixed :class:`CommandChannel` set. A button key comes from the grant file, so its
    channel cannot be an enum member; it is a separate type with the reserved prefix instead. The key matches
    ``[a-z0-9_]+`` (checked here), so the segment is always a valid topic segment, and no standard channel starts
    with the prefix, so a button can never address a standard channel.

    Attributes:
        key: The button key from the grant file.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    key: Annotated[str, StringConstraints(pattern=r"^[a-z0-9_]+$")]

    @property
    def value(self) -> str:
        """The channel segment, same accessor name as an enum member.

        Returns:
            ``button_<key>``.
        """
        return f"{BUTTON_CHANNEL_PREFIX}{self.key}"


type RouteChannel = CommandChannel | ButtonChannel
"""The channel of a command route: a fixed standard channel or a grant-defined button channel."""


class CommandRoute(BaseModel):
    """What is accepted on one command channel of a satellite entity.

    Attributes:
        channel: The command channel.
        kind: How the payload is parsed.
        actions: The allowed actions this route can use. A ``value`` route has exactly one and every route of a
            standard entity has at least one, with two exceptions: the ``set`` route of a fan whose grant allows
            neither ``turn_on`` nor ``turn_off`` (the platform requires ``command_topic``, so the route exists and
            every ``ON``/``OFF`` is rejected as ``action_not_allowed``) and the routes of the decomposed
            ``media_player`` parts, which carry no ``Action`` at all.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    channel: RouteChannel
    kind: PayloadKind
    actions: frozenset[Action]


class SatelliteEntity(BaseModel):
    """One entity that is created in the satellite for a grant.

    Attributes:
        kind: The entity kind.
        component: The MQTT platform.
        suffix: None for the only or main entity of a grant, a ``[a-z0-9_]+`` part for further entities.
        object_id: Object id in the discovery topic, equal to ``unique_id``.
        unique_id: ``hasplitbridge_<satellite>_<grant_id>`` plus ``_<suffix>``.
        default_entity_id: ``<component>.<object part of the main entity id>`` plus ``_<suffix>``.
        discovery_topic: Topic of the retained discovery config.
        routes: Command routes, empty when the entity has no command topic.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: EntityKind
    component: Component
    suffix: str | None
    object_id: str
    unique_id: str
    default_entity_id: str
    discovery_topic: str
    routes: tuple[CommandRoute, ...]

    def route(self, channel: str) -> CommandRoute | None:
        """Find the route of a command channel.

        Args:
            channel: The channel segment of a received topic.

        Returns:
            The route, or None if the entity has none for this channel.
        """
        for route in self.routes:
            if route.channel.value == channel:
                return route
        return None


class PlanContext(BaseModel):
    """What the mapping needs besides the grants and states, identical for all grants of a satellite.

    Attributes:
        satellite: Satellite name; equals ``root.name``.
        root: Topic root of the satellite.
        global_config: The global configuration.
        temperature_unit: Temperature unit of the main instance.
        bridge_version: Version for the ``origin`` block.
        entity_areas: Area of the granted main entities by entity id; empty offline (``acl``, ``satellite-yaml``),
            where every entity then stays on the default device.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    satellite: str
    root: TopicRoot
    global_config: GlobalConfig
    temperature_unit: TemperatureUnit
    bridge_version: str
    entity_areas: Mapping[str, AreaRef] = Field(default_factory=dict)


class GrantPlan(BaseModel):
    """Everything derived from one grant that does not depend on a state.

    Attributes:
        grant: The grant.
        context: The satellite-wide context.
        guard: Guard classification of the main entity (FR-20), None if not guarded or not an entity grant.
        effective: Effective actions after guarding and global blocks; empty for a free button and for display.
        entities: The satellite entities of the grant.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    grant: Grant
    context: PlanContext
    guard: GuardReason | None
    effective: frozenset[Action]
    entities: tuple[SatelliteEntity, ...]

    @property
    def grant_id(self) -> str:
        """The grant id, a topic segment.

        Returns:
            The identifier.
        """
        return self.grant.grant_id

    @property
    def entity_grant(self) -> EntityGrant | None:
        """The grant as an entity grant.

        Returns:
            The grant, or None for a free button.
        """
        return self.grant if isinstance(self.grant, EntityGrant) else None

    @property
    def button_grant(self) -> ButtonGrant | None:
        """The grant as a free button.

        Returns:
            The grant, or None for an entity grant.
        """
        return self.grant if isinstance(self.grant, ButtonGrant) else None

    @property
    def main_entity_id(self) -> str | None:
        """The entity of the main instance the grant is about.

        Returns:
            The entity id, or None for a free button.
        """
        return self.grant.entity if isinstance(self.grant, EntityGrant) else None

    def state_topic(self, channel: StateChannel) -> str:
        """Build a state topic of this grant.

        Args:
            channel: The state channel.

        Returns:
            ``<root>/state/<grant_id>/<channel>``.
        """
        return self.context.root.state(self.grant_id, channel.value)

    def command_topic(self, channel: RouteChannel) -> str:
        """Build a command topic of this grant.

        Args:
            channel: The command channel.

        Returns:
            ``<root>/cmd/<grant_id>/<channel>``.
        """
        return self.context.root.command(self.grant_id, channel.value)


type DiscoveryPayload = Mapping[str, JsonValue]
"""A discovery config as an immutable JSON-like mapping."""
