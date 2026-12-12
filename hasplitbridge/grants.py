"""Typed, immutable models of the grant files and their loader (US-002).

A configuration directory holds an optional ``global.yaml`` and one YAML file per satellite. Every violation of the
schema aborts loading with a :class:`GrantFileError` that names the file, the entry and the reason. The module is
pure: the only I/O is reading the YAML files in the ``load_*`` functions.

Uniqueness of the per-grant identifier: :attr:`EntityGrant.grant_id` is the entity id with ``.`` replaced by ``_``
and :attr:`ButtonGrant.grant_id` is ``button_`` plus the button key. That mapping is not injective on its own (the
entity ``button.example_x`` and the free button ``example_x`` both give ``button_example_x``), so the loader rejects
every satellite file in which two grants share an identifier. Later code may therefore use the identifier as a topic
segment within one satellite.
"""

import math
import re
import stat
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from types import MappingProxyType
from typing import Annotated
from typing import Self

import yaml
from pydantic import AfterValidator
from pydantic import BaseModel
from pydantic import BeforeValidator
from pydantic import ConfigDict
from pydantic import Field
from pydantic import StrictBool
from pydantic import StrictFloat
from pydantic import StrictInt
from pydantic import StringConstraints
from pydantic import ValidationError
from pydantic import field_validator
from pydantic import model_validator

from hasplitbridge.topics import MAX_TOPIC_LENGTH
from hasplitbridge.topics import Component
from hasplitbridge.topics import TopicRoot

# --------------------------------------------------------------------------------------------------------------------
# Fixed vocabulary
# --------------------------------------------------------------------------------------------------------------------


class Mode(StrEnum):
    """Access mode of a grant (FR-3)."""

    read = "read"
    control = "control"


class Domain(StrEnum):
    """Home Assistant domains the bridge supports."""

    light = "light"
    switch = "switch"
    input_boolean = "input_boolean"
    cover = "cover"
    climate = "climate"
    fan = "fan"
    lock = "lock"
    number = "number"
    input_number = "input_number"
    select = "select"
    input_select = "input_select"
    button = "button"
    input_button = "input_button"
    scene = "scene"
    script = "script"
    sensor = "sensor"
    binary_sensor = "binary_sensor"
    person = "person"
    device_tracker = "device_tracker"
    alarm_control_panel = "alarm_control_panel"
    media_player = "media_player"
    remote = "remote"


class Action(StrEnum):
    """Action names usable in the ``actions`` key of an entity grant (standard domains only)."""

    turn_on = "turn_on"
    turn_off = "turn_off"
    brightness = "brightness"
    color = "color"
    color_temp = "color_temp"
    open = "open"
    close = "close"
    stop = "stop"
    set_position = "set_position"
    set_tilt_position = "set_tilt_position"
    set_temperature = "set_temperature"
    set_fan_mode = "set_fan_mode"
    set_preset_mode = "set_preset_mode"
    set_percentage = "set_percentage"
    set_direction = "set_direction"
    lock = "lock"
    unlock = "unlock"
    set_value = "set_value"
    select_option = "select_option"
    press = "press"
    activate = "activate"
    start = "start"


class MediaPart(StrEnum):
    """Parts of a decomposed media player (US-007)."""

    power = "power"
    playback = "playback"
    volume = "volume"
    mute = "mute"
    source = "source"
    title = "title"  # type: ignore[assignment]  # the part name shadows str.title
    state = "state"


class LimitKey(StrEnum):
    """Keys of the ``limits`` mapping."""

    brightness = "brightness"
    color_temp_kelvin = "color_temp_kelvin"
    position = "position"
    tilt_position = "tilt_position"
    temperature = "temperature"
    percentage = "percentage"
    value = "value"
    volume_level = "volume_level"


ENTITY_ID_PATTERN = r"^[a-z0-9_]+\.[a-z0-9_]+$"
"""Regular expression an entity id (``domain.object_id``) and a ``domain.service`` name must match."""

KEY_PATTERN = r"^[a-z0-9_]+$"
"""Regular expression for satellite names, free-button keys, remote button keys and domain names."""

TOPIC_PREFIX_PATTERN = r"^[a-z0-9_-]+(/[a-z0-9_-]+)*$"
"""Regular expression for the topic prefix: segments of ``[a-z0-9_-]`` separated by ``/``, no wildcards."""

DISPLAY_ONLY_DOMAINS: frozenset[Domain] = frozenset(
    {Domain.sensor, Domain.binary_sensor, Domain.person, Domain.device_tracker, Domain.alarm_control_panel}
)
"""Domains that can never be controlled."""

DECOMPOSED_DOMAINS: frozenset[Domain] = frozenset({Domain.media_player, Domain.remote})
"""Domains that are mapped to several satellite entities and have no ``actions``."""

GUARDED_COVER_CLASSES: frozenset[str] = frozenset({"gate", "garage", "door"})
"""Device classes that make a ``cover`` a guarded entity (FR-20)."""

CONTROL_PARTS: frozenset[MediaPart] = frozenset(
    {MediaPart.power, MediaPart.playback, MediaPart.volume, MediaPart.mute, MediaPart.source}
)
"""Media player parts that call a service."""

DISPLAY_PARTS: frozenset[MediaPart] = frozenset({MediaPart.title, MediaPart.state})
"""Media player parts that only display."""


def _frozen(*actions: Action) -> frozenset[Action]:
    """Build a frozenset of actions.

    Args:
        *actions: The actions.

    Returns:
        The frozenset.
    """
    return frozenset(actions)


_ON_OFF = _frozen(Action.turn_on, Action.turn_off)

DEFAULT_ACTIONS: Mapping[Domain, frozenset[Action]] = MappingProxyType(
    {
        Domain.light: _ON_OFF,
        Domain.switch: _ON_OFF,
        Domain.input_boolean: _ON_OFF,
        Domain.cover: _frozen(Action.open, Action.close, Action.stop),
        Domain.climate: _frozen(Action.set_temperature),
        Domain.fan: _ON_OFF,
        Domain.lock: _frozen(),
        Domain.number: _frozen(Action.set_value),
        Domain.input_number: _frozen(Action.set_value),
        Domain.select: _frozen(Action.select_option),
        Domain.input_select: _frozen(Action.select_option),
        Domain.button: _frozen(Action.press),
        Domain.input_button: _frozen(Action.press),
        Domain.scene: _frozen(Action.activate),
        Domain.script: _frozen(Action.start),
    }
)
"""Default actions per standard domain in mode ``control`` without ``actions`` (before guarding and blocks)."""

DOMAIN_ACTIONS: Mapping[Domain, frozenset[Action]] = MappingProxyType(
    {
        **DEFAULT_ACTIONS,
        Domain.light: _ON_OFF | _frozen(Action.brightness, Action.color, Action.color_temp),
        Domain.cover: DEFAULT_ACTIONS[Domain.cover] | _frozen(Action.set_position, Action.set_tilt_position),
        Domain.climate: DEFAULT_ACTIONS[Domain.climate] | _frozen(Action.set_fan_mode, Action.set_preset_mode),
        Domain.fan: _ON_OFF | _frozen(Action.set_percentage, Action.set_direction),
        Domain.lock: _frozen(Action.lock, Action.unlock),
    }
)
"""All actions a grant may list per standard domain (defaults plus additionally allowable)."""

ACTION_SERVICES: Mapping[Domain, Mapping[Action, str]] = MappingProxyType(
    {
        Domain.light: MappingProxyType(
            {
                Action.turn_on: "light.turn_on",
                Action.turn_off: "light.turn_off",
                Action.brightness: "light.turn_on",
                Action.color: "light.turn_on",
                Action.color_temp: "light.turn_on",
            }
        ),
        Domain.switch: MappingProxyType({Action.turn_on: "switch.turn_on", Action.turn_off: "switch.turn_off"}),
        Domain.input_boolean: MappingProxyType(
            {Action.turn_on: "input_boolean.turn_on", Action.turn_off: "input_boolean.turn_off"}
        ),
        Domain.cover: MappingProxyType(
            {
                Action.open: "cover.open_cover",
                Action.close: "cover.close_cover",
                Action.stop: "cover.stop_cover",
                Action.set_position: "cover.set_cover_position",
                Action.set_tilt_position: "cover.set_cover_tilt_position",
            }
        ),
        Domain.climate: MappingProxyType(
            {
                Action.set_temperature: "climate.set_temperature",
                Action.set_fan_mode: "climate.set_fan_mode",
                Action.set_preset_mode: "climate.set_preset_mode",
            }
        ),
        Domain.fan: MappingProxyType(
            {
                Action.turn_on: "fan.turn_on",
                Action.turn_off: "fan.turn_off",
                Action.set_percentage: "fan.set_percentage",
                Action.set_direction: "fan.set_direction",
            }
        ),
        Domain.lock: MappingProxyType({Action.lock: "lock.lock", Action.unlock: "lock.unlock"}),
        Domain.number: MappingProxyType({Action.set_value: "number.set_value"}),
        Domain.input_number: MappingProxyType({Action.set_value: "input_number.set_value"}),
        Domain.select: MappingProxyType({Action.select_option: "select.select_option"}),
        Domain.input_select: MappingProxyType({Action.select_option: "input_select.select_option"}),
        Domain.button: MappingProxyType({Action.press: "button.press"}),
        Domain.input_button: MappingProxyType({Action.press: "input_button.press"}),
        Domain.scene: MappingProxyType({Action.activate: "scene.turn_on"}),
        Domain.script: MappingProxyType({Action.start: "script.turn_on"}),
    }
)
"""The Home Assistant service (``domain.service``) each action calls, per standard domain."""

PART_SERVICES: Mapping[MediaPart, frozenset[str]] = MappingProxyType(
    {
        MediaPart.power: frozenset({"media_player.turn_on", "media_player.turn_off"}),
        MediaPart.playback: frozenset(
            {
                "media_player.media_play",
                "media_player.media_pause",
                "media_player.media_stop",
                "media_player.media_next_track",
                "media_player.media_previous_track",
            }
        ),
        MediaPart.volume: frozenset({"media_player.volume_set"}),
        MediaPart.mute: frozenset({"media_player.volume_mute"}),
        MediaPart.source: frozenset({"media_player.select_source"}),
        MediaPart.title: frozenset(),
        MediaPart.state: frozenset(),
    }
)
"""The services each media player part calls; display parts call none."""

REMOTE_ACTIVITY_SERVICE = "remote.turn_on"
"""Service called for a remote activity."""

REMOTE_BUTTON_SERVICE = "remote.send_command"
"""Service called for a remote button."""


class LimitSpec(BaseModel):
    """Absolute bounds and requirements of one limit key.

    Attributes:
        low: Lowest permitted value, or None when unbounded.
        high: Highest permitted value, or None when unbounded.
        integer_only: Whether both limit values must be integers.
        action: The action that must be allowed for the limit to make sense, if the limit belongs to an action.
        part: The media player part that must be chosen for the limit to make sense, if it belongs to a part.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    low: float | None = None
    high: float | None = None
    integer_only: bool = False
    action: Action | None = None
    part: MediaPart | None = None


LIMIT_SPECS: Mapping[Domain, Mapping[LimitKey, LimitSpec]] = MappingProxyType(
    {
        Domain.light: MappingProxyType(
            {
                LimitKey.brightness: LimitSpec(low=0, high=255, integer_only=True, action=Action.brightness),
                LimitKey.color_temp_kelvin: LimitSpec(low=1000, high=40000, action=Action.color_temp),
            }
        ),
        Domain.cover: MappingProxyType(
            {
                LimitKey.position: LimitSpec(low=0, high=100, action=Action.set_position),
                LimitKey.tilt_position: LimitSpec(low=0, high=100, action=Action.set_tilt_position),
            }
        ),
        Domain.climate: MappingProxyType({LimitKey.temperature: LimitSpec(action=Action.set_temperature)}),
        Domain.fan: MappingProxyType({LimitKey.percentage: LimitSpec(low=0, high=100, action=Action.set_percentage)}),
        Domain.number: MappingProxyType({LimitKey.value: LimitSpec(action=Action.set_value)}),
        Domain.input_number: MappingProxyType({LimitKey.value: LimitSpec(action=Action.set_value)}),
        Domain.media_player: MappingProxyType({LimitKey.volume_level: LimitSpec(low=0, high=1, part=MediaPart.volume)}),
    }
)
"""Limit keys per domain with their absolute bounds; domains not listed accept no limits."""

# --------------------------------------------------------------------------------------------------------------------
# JSON-like data
# --------------------------------------------------------------------------------------------------------------------

type JsonValue = str | int | float | bool | None | tuple[JsonValue, ...] | Mapping[str, JsonValue]
"""JSON-like value. Lists are stored as tuples and mappings as read-only ``MappingProxyType`` after validation."""


def _freeze_json(value: JsonValue) -> JsonValue:
    """Recursively turn lists into tuples and mappings into read-only mappings.

    Args:
        value: A validated JSON-like value.

    Returns:
        The immutable equivalent.

    Raises:
        ValueError: If the value contains a non-finite float.
    """
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("data must not contain non-finite numbers")
    if isinstance(value, Mapping):
        return MappingProxyType({key: _freeze_json(item) for key, item in value.items()})
    if isinstance(value, tuple):
        return tuple(_freeze_json(item) for item in value)
    return value


def _freeze_mapping(value: Mapping[str, JsonValue]) -> Mapping[str, JsonValue]:
    """Make a validated ``data`` mapping deeply immutable.

    Args:
        value: The validated mapping.

    Returns:
        A read-only mapping with tuples instead of lists.

    Raises:
        ValueError: If the mapping contains a non-finite float.
    """
    return MappingProxyType({key: _freeze_json(item) for key, item in value.items()})


def _empty_mapping() -> Mapping[str, JsonValue]:
    """Return an empty read-only mapping.

    Returns:
        The empty mapping.
    """
    return MappingProxyType({})


JsonMapping = Annotated[Mapping[str, JsonValue], AfterValidator(_freeze_mapping)]
"""Deeply immutable mapping of fixed service data or script variables."""

# --------------------------------------------------------------------------------------------------------------------
# Shared field types
# --------------------------------------------------------------------------------------------------------------------

NonEmptyStr = Annotated[str, StringConstraints(strict=True, min_length=1, pattern=r"\S")]
"""String with at least one non-whitespace character."""

Number = StrictInt | StrictFloat
"""A JSON number; booleans are rejected."""


def _reject_duplicates(value: object) -> object:
    """Reject a list that contains the same item twice.

    Args:
        value: The raw input of a list field.

    Returns:
        The unchanged input.

    Raises:
        ValueError: If a duplicate entry is present.
    """
    if isinstance(value, list):
        try:
            unique = len(set(value)) == len(value)
        except TypeError:
            return value
        if not unique:
            raise ValueError("duplicate entries in list")
    return value


def _limits_from_mapping(value: object) -> object:
    """Convert the ``limits`` mapping of the file into a list of limit records.

    Args:
        value: The raw ``limits`` input.

    Returns:
        A list of ``{"key", "bounds"}`` records, or the input unchanged when it is not a mapping.

    Raises:
        ValueError: If a limit is not a list of exactly two entries or the input is not a mapping.
    """
    if not isinstance(value, Mapping):
        raise ValueError("limits must be a mapping of key to [low, high]")
    records: list[dict[str, object]] = []
    for key, bounds in value.items():
        if not isinstance(bounds, list) or len(bounds) != 2:
            raise ValueError(f"limit '{key}' must be [low, high] with exactly two numbers")
        records.append({"key": key, "bounds": {"low": bounds[0], "high": bounds[1]}})
    return records


def _buttons_from_mapping(value: object) -> object:
    """Convert the remote ``buttons`` mapping of the file into a list of button records.

    Args:
        value: The raw ``buttons`` input.

    Returns:
        A list of button records, or None when the input is None.

    Raises:
        ValueError: If the input is not a mapping of key to mapping.
    """
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise ValueError("buttons must be a mapping of key to {command, device}")
    records: list[dict[str, object]] = []
    for key, body in value.items():
        if not isinstance(body, Mapping):
            raise ValueError(f"button '{key}' must be a mapping with a 'command'")
        records.append({"key": key, **body})
    return records


class _Model(BaseModel):
    """Base of all models: immutable and strict about unknown keys."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class RateLimit(_Model):
    """A rate limit (FR-19).

    Attributes:
        count: Maximum number of commands per period, at least 1.
        seconds: Length of the period in seconds, greater than 0.
    """

    count: Annotated[int, Field(strict=True, ge=1)]
    seconds: Annotated[float, Field(strict=True, gt=0, allow_inf_nan=False)]


class Broker(_Model):
    """Address of a satellite's broker. Never contains credentials.

    Attributes:
        host: Host name, non-empty and without whitespace.
        port: TCP port 1 to 65535; 8883 when ``tls`` is true and the port is omitted, otherwise 1883.
        tls: Whether to use TLS.
    """

    host: Annotated[str, StringConstraints(strict=True, min_length=1, pattern=r"^\S+$")]
    port: Annotated[int, Field(strict=True, ge=1, le=65535)]
    tls: StrictBool = False

    @model_validator(mode="before")
    @classmethod
    def _default_port(cls, data: object) -> object:
        """Fill in the default port depending on ``tls``.

        Args:
            data: The raw input.

        Returns:
            The input with a port when it was omitted.
        """
        if isinstance(data, Mapping) and "port" not in data:
            return {**data, "port": 8883 if data.get("tls") is True else 1883}
        return data


class NumericRange(_Model):
    """A closed numeric range.

    Attributes:
        low: Lower bound.
        high: Upper bound, not below ``low``.
    """

    low: Number
    high: Number

    @model_validator(mode="after")
    def _check_order(self) -> Self:
        """Check that both bounds are finite and ordered.

        Returns:
            The model.

        Raises:
            ValueError: If a bound is not finite or ``low`` exceeds ``high``.
        """
        if not (math.isfinite(self.low) and math.isfinite(self.high)):
            raise ValueError("limit values must be finite numbers")
        if self.low > self.high:
            raise ValueError(f"limit low {self.low} exceeds high {self.high}")
        return self

    def contains(self, value: float) -> bool:
        """Tell whether a value lies inside the closed range.

        Args:
            value: The value to test.

        Returns:
            True if ``low <= value <= high``.
        """
        return self.low <= value <= self.high


class Limit(_Model):
    """A limit of one value of a grant.

    Attributes:
        key: The limited value.
        bounds: The allowed closed range.
    """

    key: LimitKey
    bounds: NumericRange


class RemoteButton(_Model):
    """A button of a remote grant.

    Attributes:
        key: Button key, ``[a-z0-9_]+``.
        command: The command sent to the remote.
        device: Optional device the command is sent to.
    """

    key: Annotated[str, StringConstraints(strict=True, pattern=KEY_PATTERN)]
    command: NonEmptyStr
    device: NonEmptyStr | None = None


class PresenceTracker(_Model):
    """One tracker whose position a satellite may report (return path for presence).

    Attributes:
        id: Tracker id, ``[a-z0-9_]+``; the last segment of the topic on both brokers.
    """

    id: Annotated[str, StringConstraints(strict=True, pattern=KEY_PATTERN, max_length=64)]


DEFAULT_PRESENCE_RATE_LIMIT: RateLimit = RateLimit(count=30, seconds=60.0)
"""Positions accepted per tracker when the ``presence`` block names no ``rate_limit``."""


class PresenceConfig(_Model):
    """The ``presence`` block of a satellite file: which positions the satellite may report to the main instance.

    Attributes:
        trackers: The trackers, at least one, with unique ids.
        rate_limit: Limit per tracker; a position over the limit is discarded.
    """

    trackers: Annotated[tuple[PresenceTracker, ...], Field(min_length=1, max_length=16)]
    rate_limit: RateLimit = DEFAULT_PRESENCE_RATE_LIMIT

    @model_validator(mode="after")
    def _check_unique(self) -> Self:
        """Reject a tracker id that occurs twice.

        Returns:
            The unchanged model.

        Raises:
            ValueError: If two trackers share an id.
        """
        ids = [tracker.id for tracker in self.trackers]
        if len(set(ids)) != len(ids):
            raise ValueError("duplicate tracker id")
        return self

    def has_tracker(self, tracker_id: str) -> bool:
        """Tell whether a tracker id is configured.

        Args:
            tracker_id: The candidate id.

        Returns:
            True if a tracker with this id exists.
        """
        return any(tracker.id == tracker_id for tracker in self.trackers)


PRESENCE_SERVICE: str = "mqtt.publish"
"""The only service the presence return path ever calls on the main instance."""


class GlobalConfig(_Model):
    """Contents of ``global.yaml``.

    Attributes:
        topic_prefix: Topic prefix, default ``sat``.
        presence_topic_prefix: Prefix of the topics on the MAIN instance's broker that positions are published to.
        guarded_label: Label name that classifies an entity as guarded (FR-20), if configured.
        blocked_domains: Service domains for which no action is ever executed (FR-12).
        blocked_services: ``domain.service`` entries that are never called (FR-12).
    """

    topic_prefix: Annotated[str, StringConstraints(strict=True, pattern=TOPIC_PREFIX_PATTERN)] = "sat"
    presence_topic_prefix: Annotated[str, StringConstraints(strict=True, pattern=TOPIC_PREFIX_PATTERN)] = (
        "hasplitbridge/presence"
    )
    guarded_label: NonEmptyStr | None = None
    blocked_domains: Annotated[
        frozenset[Annotated[str, StringConstraints(strict=True, pattern=KEY_PATTERN)]],
        BeforeValidator(_reject_duplicates),
    ] = frozenset()
    blocked_services: Annotated[
        frozenset[Annotated[str, StringConstraints(strict=True, pattern=ENTITY_ID_PATTERN)]],
        BeforeValidator(_reject_duplicates),
    ] = frozenset()

    def blocks_domain(self, domain: str) -> bool:
        """Tell whether a service domain is blocked.

        Args:
            domain: Service domain such as ``light``.

        Returns:
            True if the domain is in ``blocked_domains``.
        """
        return domain in self.blocked_domains

    def blocks_service(self, service: str) -> bool:
        """Tell whether a service is blocked, by name or by its domain.

        Args:
            service: Service in the form ``domain.service``.

        Returns:
            True if the service or its domain is blocked.
        """
        return service in self.blocked_services or self.blocks_domain(service.partition(".")[0])


_OPTIONAL_KEYS: Mapping[str, frozenset[Domain]] = MappingProxyType(
    {
        "parts": frozenset({Domain.media_player}),
        "sources": frozenset({Domain.media_player}),
        "activities": frozenset({Domain.remote}),
        "buttons": frozenset({Domain.remote}),
        "options": frozenset({Domain.select, Domain.input_select}),
        "fan_modes": frozenset({Domain.climate}),
        "preset_modes": frozenset({Domain.climate}),
        "data": frozenset({Domain.script}),
    }
)
"""Optional entity-grant keys and the domains they are valid for."""


class _GrantBase(_Model):
    """Keys common to every grant.

    Attributes:
        name: Optional display name override.
        device: Optional name of the satellite-side device.
        rate_limit: Optional rate limit overriding the satellite's.
    """

    name: NonEmptyStr | None = None
    device: NonEmptyStr | None = None
    rate_limit: RateLimit | None = None


class EntityGrant(_GrantBase):
    """A grant of one entity of the main instance.

    Attributes:
        entity: Entity id ``domain.object_id`` of a supported domain.
        mode: ``read`` (default) or ``control``.
        actions: Explicit action list, or None when absent. An empty tuple means "control mode, nothing allowed".
        limits: Value limits.
        parts: Media player only: chosen parts, or None when absent (see policy for the read-mode default).
        sources: Media player only: allowed sources.
        activities: Remote only: allowed activities.
        buttons: Remote only: buttons.
        options: Select only: allowed options.
        fan_modes: Climate only: allowed fan modes.
        preset_modes: Climate only: allowed preset modes.
        data: Script only: fixed variables.
    """

    entity: Annotated[str, StringConstraints(strict=True, pattern=ENTITY_ID_PATTERN)]
    mode: Mode = Mode.read
    actions: Annotated[tuple[Action, ...], BeforeValidator(_reject_duplicates)] | None = None
    limits: Annotated[tuple[Limit, ...], BeforeValidator(_limits_from_mapping)] = ()
    parts: Annotated[tuple[MediaPart, ...], Field(min_length=1), BeforeValidator(_reject_duplicates)] | None = None
    sources: Annotated[tuple[NonEmptyStr, ...], Field(min_length=1), BeforeValidator(_reject_duplicates)] | None = None
    activities: Annotated[tuple[NonEmptyStr, ...], BeforeValidator(_reject_duplicates)] | None = None
    buttons: Annotated[tuple[RemoteButton, ...], BeforeValidator(_buttons_from_mapping)] | None = None
    options: Annotated[tuple[NonEmptyStr, ...], Field(min_length=1), BeforeValidator(_reject_duplicates)] | None = None
    fan_modes: Annotated[tuple[NonEmptyStr, ...], Field(min_length=1), BeforeValidator(_reject_duplicates)] | None = (
        None
    )
    preset_modes: (
        Annotated[tuple[NonEmptyStr, ...], Field(min_length=1), BeforeValidator(_reject_duplicates)] | None
    ) = None
    data: JsonMapping = Field(default_factory=_empty_mapping)

    @field_validator("entity")
    @classmethod
    def _check_domain(cls, value: str) -> str:
        """Check that the entity's domain is supported.

        Args:
            value: The entity id.

        Returns:
            The entity id.

        Raises:
            ValueError: If the domain is not supported.
        """
        domain = value.partition(".")[0]
        if domain not in {member.value for member in Domain}:
            raise ValueError(f"unsupported domain '{domain}'")
        return value

    @property
    def domain(self) -> Domain:
        """The entity's domain.

        Returns:
            The domain enum member.
        """
        return Domain(self.entity.partition(".")[0])

    @property
    def grant_id(self) -> str:
        """Identifier of the grant within its satellite: the entity id with ``.`` replaced by ``_``.

        Returns:
            The identifier, usable as a topic segment (``[a-z0-9_]+``).
        """
        return self.entity.replace(".", "_")

    @property
    def allowed_actions(self) -> frozenset[Action]:
        """Actions the file allows before guarding and global blocks: explicit list, else defaults, empty in read.

        Returns:
            The set of actions.
        """
        if self.mode is not Mode.control:
            return frozenset()
        if self.actions is not None:
            return frozenset(self.actions)
        return DEFAULT_ACTIONS.get(self.domain, frozenset())

    @model_validator(mode="after")
    def _validate_domain_rules(self) -> Self:
        """Check all rules that depend on the domain and the mode.

        Returns:
            The model.

        Raises:
            ValueError: If any rule is violated.
        """
        domain = self.domain
        control = self.mode is Mode.control
        if control and domain in DISPLAY_ONLY_DOMAINS:
            raise ValueError(f"domain '{domain}' is display only, mode 'control' is not possible")
        self._check_keys_belong_to_domain(domain)
        self._check_actions(domain)
        self._check_limits(domain)
        self._check_allow_lists(domain)
        if domain is Domain.media_player:
            self._check_media_player()
        elif domain is Domain.remote:
            self._check_remote()
        elif domain is Domain.script and "data" in self.model_fields_set and not control:
            raise ValueError("'data' requires mode 'control'")
        return self

    def _check_keys_belong_to_domain(self, domain: Domain) -> None:
        """Reject optional keys that do not belong to the domain.

        Args:
            domain: The entity's domain.

        Raises:
            ValueError: If a key is not valid for the domain.
        """
        for key, domains in _OPTIONAL_KEYS.items():
            given = key in self.model_fields_set and getattr(self, key) is not None
            if given and domain not in domains:
                raise ValueError(f"key '{key}' is not valid for domain '{domain}'")

    def _check_actions(self, domain: Domain) -> None:
        """Check the explicit action list against mode and domain.

        Args:
            domain: The entity's domain.

        Raises:
            ValueError: If actions are given in mode read or an action does not belong to the domain.
        """
        if self.actions is None:
            return
        if self.mode is not Mode.control:
            raise ValueError("'actions' contradicts mode 'read'; use mode 'control'")
        valid = DOMAIN_ACTIONS.get(domain, frozenset())
        for action in self.actions:
            if action not in valid:
                raise ValueError(f"action '{action}' does not belong to domain '{domain}'")

    def _check_limits(self, domain: Domain) -> None:
        """Check every limit against the absolute bounds and the allowed actions or parts.

        Args:
            domain: The entity's domain.

        Raises:
            ValueError: If a limit is not valid.
        """
        if self.limits and self.mode is not Mode.control:
            raise ValueError("'limits' requires mode 'control'")
        specs = LIMIT_SPECS.get(domain, MappingProxyType({}))
        for limit in self.limits:
            spec = specs.get(limit.key)
            if spec is None:
                raise ValueError(f"limit '{limit.key}' is not valid for domain '{domain}'")
            self._check_limit(limit, spec)

    def _check_limit(self, limit: Limit, spec: LimitSpec) -> None:
        """Check one limit against its specification.

        Args:
            limit: The limit.
            spec: Its specification.

        Raises:
            ValueError: If the limit is outside the absolute bounds, not integer, or its action or part is missing.
        """
        low, high = limit.bounds.low, limit.bounds.high
        if spec.integer_only and not (isinstance(low, int) and isinstance(high, int)):
            raise ValueError(f"limit '{limit.key}' must consist of integers")
        if (spec.low is not None and low < spec.low) or (spec.high is not None and high > spec.high):
            raise ValueError(f"limit '{limit.key}' must lie within [{spec.low}, {spec.high}]")
        if spec.action is not None and spec.action not in self.allowed_actions:
            raise ValueError(f"limit '{limit.key}' needs action '{spec.action}', which is not allowed")
        if spec.part is not None and (self.parts is None or spec.part not in self.parts):
            raise ValueError(f"limit '{limit.key}' needs part '{spec.part}', which is not chosen")

    def _check_allow_lists(self, domain: Domain) -> None:
        """Check that allow-lists belong to an allowed action.

        Args:
            domain: The entity's domain.

        Raises:
            ValueError: If an allow-list has no allowed action to apply to.
        """
        required: tuple[tuple[str, tuple[str, ...] | None, Action], ...] = (
            ("options", self.options, Action.select_option),
            ("fan_modes", self.fan_modes, Action.set_fan_mode),
            ("preset_modes", self.preset_modes, Action.set_preset_mode),
        )
        for key, values, action in required:
            if values is not None and action not in self.allowed_actions:
                raise ValueError(f"'{key}' needs action '{action}' (domain '{domain}'), which is not allowed")

    def _check_media_player(self) -> None:
        """Check parts and sources of a media player.

        Raises:
            ValueError: If parts and sources are inconsistent with the mode.
        """
        parts = self.parts
        if self.mode is Mode.control and parts is None:
            raise ValueError("media_player in mode 'control' requires non-empty 'parts'")
        if parts is not None and self.mode is Mode.read:
            bad = [part for part in parts if part not in DISPLAY_PARTS]
            if bad:
                raise ValueError(f"mode 'read' allows only the parts 'title' and 'state', not '{bad[0]}'")
        has_source = parts is not None and MediaPart.source in parts
        if has_source and self.sources is None:
            raise ValueError("part 'source' requires 'sources'")
        if self.sources is not None and not has_source:
            raise ValueError("'sources' requires the part 'source'")

    def _check_remote(self) -> None:
        """Check that remote lists are only used in mode control.

        Raises:
            ValueError: If activities or buttons are given in mode read.
        """
        if self.mode is not Mode.control and (self.activities is not None or self.buttons is not None):
            raise ValueError("'activities' and 'buttons' require mode 'control'")


class ButtonGrant(_GrantBase):
    """A free button: a fixed service call with fixed data.

    Attributes:
        button: Button key, ``[a-z0-9_]+``.
        name: Display name (required here).
        service: The fixed service ``domain.service``.
        data: The fixed service data.
    """

    button: Annotated[str, StringConstraints(strict=True, pattern=KEY_PATTERN)]
    name: NonEmptyStr
    service: Annotated[str, StringConstraints(strict=True, pattern=ENTITY_ID_PATTERN)]
    data: JsonMapping = Field(default_factory=_empty_mapping)

    @property
    def grant_id(self) -> str:
        """Identifier of the grant within its satellite: ``button_`` plus the key.

        Returns:
            The identifier, usable as a topic segment.
        """
        return f"button_{self.button}"


Grant = EntityGrant | ButtonGrant
"""Any grant of a satellite file."""


class SatelliteConfig(_Model):
    """One validated satellite file.

    Attributes:
        path: File the configuration was loaded from.
        satellite: Satellite name, ``[a-z0-9_]+``.
        broker: Address of the satellite's broker.
        rate_limit: Optional satellite-wide rate limit.
        grants: All grants in file order.
        presence: Optional return path for presence; None means the satellite may report no position.
    """

    path: Path
    satellite: Annotated[str, StringConstraints(strict=True, pattern=KEY_PATTERN)]
    broker: Broker
    rate_limit: RateLimit | None = None
    grants: tuple[Grant, ...]
    presence: PresenceConfig | None = None


class BridgeConfig(_Model):
    """The whole configuration directory.

    Attributes:
        global_config: The global configuration (defaults when ``global.yaml`` is absent).
        global_path: Path of ``global.yaml`` if it exists.
        satellites: All satellites sorted by file name.
    """

    global_config: GlobalConfig
    global_path: Path | None = None
    satellites: tuple[SatelliteConfig, ...]


# --------------------------------------------------------------------------------------------------------------------
# Errors and loading
# --------------------------------------------------------------------------------------------------------------------


class GrantFileError(Exception):
    """A grant or global file is invalid.

    Attributes:
        path: The offending file or directory.
        entry: Human-readable locator inside the file, such as ``grants[3] (climate.example_room)``.
        reason: What is wrong.
    """

    def __init__(self, path: Path, entry: str, reason: str) -> None:
        """Create the error.

        Args:
            path: The offending file or directory.
            entry: Locator inside the file.
            reason: What is wrong.
        """
        super().__init__(path, entry, reason)
        self.path = path
        self.entry = entry
        self.reason = reason

    def __str__(self) -> str:
        """Show file, entry and reason.

        Returns:
            One line with all three.
        """
        return f"{self.path}: {self.entry}: {self.reason}"


def _format_errors(error: ValidationError) -> str:
    """Turn a pydantic error into a readable reason.

    Args:
        error: The validation error.

    Returns:
        The reasons joined with ``; ``, each prefixed with the key path where there is one.
    """
    parts: list[str] = []
    for detail in error.errors():
        location = ".".join(str(item) for item in detail["loc"])
        message = "unknown key" if detail["type"] == "extra_forbidden" else detail["msg"].removeprefix("Value error, ")
        parts.append(f"{location}: {message}" if location else message)
    return "; ".join(parts)


MAX_CONFIG_FILE_BYTES: int = 1024 * 1024
"""Largest accepted configuration file (1 MiB); a bigger file is rejected unread."""

MAX_YAML_DEPTH: int = 32
"""Deepest accepted nesting of mappings and lists in a configuration file."""

MAX_ID_LENGTH: int = 255
"""Longest accepted grant id and remote button key: Home Assistant's own limit for an entity id (255)."""

_WORST_SUFFIX = "x" * (MAX_ID_LENGTH + 16)
"""Stand-in for the longest suffix of a satellite entity when the worst-case topic length is checked."""

_STR_TAG = "tag:yaml.org,2002:str"
_MERGE_KEY = "<<"


class _ConfigLoader(yaml.SafeLoader):
    """Safe YAML loader that resolves plain scalars like the YAML 1.2 core schema, only stricter.

    Plain scalars become booleans only as ``true``/``false`` (``true``, ``True`` or ``TRUE``), integers only
    as plain decimals without leading zeros, floats only in decimal notation, null as ``null``/``~``/empty. Everything
    else stays a string: ``yes``, ``no``, ``on``, ``off``, ``010``, ``0x1f``, ``1_0``, ``1:30`` and dates. The
    merge key ``<<`` and the timestamp type are not resolved at all.
    """

    yaml_implicit_resolvers: dict[str, list[tuple[str, re.Pattern[str]]]] = {}


_ConfigLoader.add_implicit_resolver(
    "tag:yaml.org,2002:bool", re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"), list("tTfF")
)
_ConfigLoader.add_implicit_resolver(
    "tag:yaml.org,2002:int", re.compile(r"^[-+]?(?:0|[1-9][0-9]*)$"), list("-+0123456789")
)
_DECIMAL = r"(?:0|[1-9][0-9]*)"
_EXPONENT = r"(?:[eE][-+]?[0-9]+)"
_FLOAT = (
    rf"[-+]?(?:{_DECIMAL}(?:\.[0-9]*{_EXPONENT}?|{_EXPONENT})|\.[0-9]+{_EXPONENT}?)"
    r"|[-+]?\.(?:inf|Inf|INF)|\.(?:nan|NaN|NAN)"
)
_ConfigLoader.add_implicit_resolver("tag:yaml.org,2002:float", re.compile(rf"^(?:{_FLOAT})$"), list("-+0123456789."))
_ConfigLoader.add_implicit_resolver(
    "tag:yaml.org,2002:null", re.compile(r"^(?:~|null|Null|NULL|)$"), ["~", "n", "N", ""]
)


def _event_violation(text: str) -> str | None:
    """Find anchors, aliases and explicit tags other than ``!!str`` in the event stream.

    Args:
        text: The YAML text.

    Returns:
        The reason the file is rejected, or None.
    """
    for event in yaml.parse(text, Loader=_ConfigLoader):
        if isinstance(event, yaml.NodeEvent) and event.anchor is not None:
            return "anchors and aliases are not supported (write every value out)"
        tag = getattr(event, "tag", None)
        if tag is not None and tag != _STR_TAG:
            return f"explicit tag '{tag}' is not supported (only !!str)"
    return None


def _node_violation(node: yaml.Node, depth: int = 0) -> str | None:
    """Find a too deep nesting, a merge key or a duplicate mapping key anywhere below a YAML node.

    Args:
        node: A composed YAML node.
        depth: Nesting level of the node.

    Returns:
        The reason the file is rejected, or None.
    """
    if depth > MAX_YAML_DEPTH:
        return f"nested deeper than {MAX_YAML_DEPTH} levels"
    children: list[yaml.Node] = []
    if isinstance(node, yaml.MappingNode):
        seen: set[str] = set()
        for key_node, value_node in node.value:
            if isinstance(key_node, yaml.ScalarNode):
                if key_node.value == _MERGE_KEY or key_node.tag == "tag:yaml.org,2002:merge":
                    return "merge keys ('<<') are not supported (write every key out)"
                if key_node.value in seen:
                    return f"duplicate key '{key_node.value}'"
                seen.add(key_node.value)
            children.append(value_node)
    elif isinstance(node, yaml.SequenceNode):
        children.extend(node.value)
    for child in children:
        nested = _node_violation(child, depth + 1)
        if nested is not None:
            return nested
    return None


def _read_text(path: Path) -> str:
    """Read a regular configuration file of bounded size.

    Args:
        path: The file; symbolic links are followed.

    Returns:
        The decoded text.

    Raises:
        GrantFileError: If the path is not a readable regular file, too large or not UTF-8.
    """
    try:
        if not stat.S_ISREG(path.stat().st_mode):
            raise GrantFileError(path, "file", "not a regular file (directory, dangling link or special file)")
        with path.open("rb") as handle:
            raw = handle.read(MAX_CONFIG_FILE_BYTES + 1)
        if len(raw) > MAX_CONFIG_FILE_BYTES:
            raise GrantFileError(path, "file", f"file is larger than {MAX_CONFIG_FILE_BYTES} bytes")
        return raw.decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise GrantFileError(path, "file", f"cannot read file: {exc}") from exc


def _read_yaml(path: Path) -> Mapping[str, object]:
    """Read a YAML file that must contain a mapping, with strict scalars and without anchors or merge keys.

    Args:
        path: The file.

    Returns:
        The top-level mapping.

    Raises:
        GrantFileError: If the file cannot be read, is too large, is not valid YAML, uses anchors, aliases, merge
            keys, explicit tags, duplicate keys or too deep nesting, or is not a mapping.
    """
    text = _read_text(path)
    loader = _ConfigLoader(text)
    try:
        violation = _event_violation(text)
        if violation is not None:
            raise GrantFileError(path, "file", violation)
        node = loader.get_single_node()
        violation = _node_violation(node) if node is not None else None
        if violation is not None:
            raise GrantFileError(path, "file", violation)
        loaded: object = loader.construct_document(node) if node is not None else None
    except yaml.YAMLError as exc:
        raise GrantFileError(path, "file", f"invalid YAML: {exc}") from exc
    except RecursionError as exc:
        raise GrantFileError(path, "file", "nested too deeply") from exc
    finally:
        loader.dispose()
    if not isinstance(loaded, dict):
        raise GrantFileError(path, "top level", "the file must contain a mapping")
    return {str(key): value for key, value in loaded.items()}


def load_global(path: Path) -> GlobalConfig:
    """Load and validate a global file.

    Args:
        path: Path of ``global.yaml``.

    Returns:
        The global configuration.

    Raises:
        GrantFileError: If the file is invalid.
    """
    raw = _read_yaml(path)
    try:
        return GlobalConfig.model_validate(raw)
    except ValidationError as exc:
        raise GrantFileError(path, "global", _format_errors(exc)) from exc


def _entry_label(index: int, raw: object) -> str:
    """Build the locator of a raw grant entry.

    Args:
        index: Position in the ``grants`` list.
        raw: The raw entry.

    Returns:
        For example ``grants[3] (climate.example_room)``.
    """
    if isinstance(raw, Mapping):
        if isinstance(raw.get("entity"), str):
            return f"grants[{index}] ({raw['entity']})"
        if isinstance(raw.get("button"), str):
            return f"grants[{index}] (button {raw['button']})"
    return f"grants[{index}]"


def _grant_label(index: int, grant: Grant) -> str:
    """Build the locator of a validated grant.

    Args:
        index: Position in the ``grants`` list.
        grant: The grant.

    Returns:
        For example ``grants[3] (climate.example_room)``.
    """
    if isinstance(grant, EntityGrant):
        return f"grants[{index}] ({grant.entity})"
    return f"grants[{index}] (button {grant.button})"


def _parse_grant(path: Path, index: int, raw: object) -> Grant:
    """Validate one raw grant entry.

    Args:
        path: The satellite file.
        index: Position in the ``grants`` list.
        raw: The raw entry.

    Returns:
        The typed grant.

    Raises:
        GrantFileError: If the entry is invalid.
    """
    label = _entry_label(index, raw)
    if not isinstance(raw, Mapping):
        raise GrantFileError(path, label, "a grant must be a mapping")
    if "entity" in raw and "button" in raw:
        raise GrantFileError(path, label, "a grant must have either 'entity' or 'button', not both")
    try:
        if "entity" in raw:
            return EntityGrant.model_validate(raw)
        if "button" in raw:
            return ButtonGrant.model_validate(raw)
    except ValidationError as exc:
        raise GrantFileError(path, label, _format_errors(exc)) from exc
    raise GrantFileError(path, label, "a grant must have either 'entity' or 'button'")


def _check_unique(path: Path, grants: tuple[Grant, ...]) -> None:
    """Check that entities, free-button keys and grant identifiers are unique.

    Args:
        path: The satellite file.
        grants: The validated grants.

    Raises:
        GrantFileError: If two grants share an entity, a button key or an identifier.
    """
    by_id: dict[str, int] = {}
    for index, grant in enumerate(grants):
        first = by_id.get(grant.grant_id)
        if first is not None:
            other = grants[first]
            if _same_target(grant, other):
                what = "entity" if isinstance(grant, EntityGrant) else "button key"
                reason = f"duplicate {what}, first used by {_grant_label(first, other)}"
            else:
                reason = f"identifier '{grant.grant_id}' collides with {_grant_label(first, other)}"
            raise GrantFileError(path, _grant_label(index, grant), reason)
        by_id[grant.grant_id] = index


def _same_target(left: Grant, right: Grant) -> bool:
    """Tell whether two grants of the same kind name the same entity or button key.

    Args:
        left: First grant.
        right: Second grant.

    Returns:
        True if both name the same entity or the same key.
    """
    if isinstance(left, EntityGrant) and isinstance(right, EntityGrant):
        return left.entity == right.entity
    if isinstance(left, ButtonGrant) and isinstance(right, ButtonGrant):
        return left.button == right.button
    return False


_SATELLITE_KEYS = frozenset({"satellite", "broker", "rate_limit", "grants", "presence"})
"""Keys allowed at the top level of a satellite file."""


def load_satellite(path: Path) -> SatelliteConfig:
    """Load and validate one satellite file (without the global blocks, see :func:`check_global_blocks`).

    Args:
        path: The satellite file.

    Returns:
        The typed satellite configuration.

    Raises:
        GrantFileError: If the file is invalid.
    """
    raw = _read_yaml(path)
    for key in raw:
        if key not in _SATELLITE_KEYS:
            raise GrantFileError(path, "top level", f"unknown key '{key}'")
    for key in ("satellite", "broker", "grants"):
        if key not in raw:
            raise GrantFileError(path, "top level", f"missing required key '{key}'")
    name = raw["satellite"]
    if not isinstance(name, str) or re.fullmatch(KEY_PATTERN, name) is None:
        raise GrantFileError(path, "satellite", "must be a string of [a-z0-9_]+")
    try:
        broker = Broker.model_validate(raw["broker"])
    except ValidationError as exc:
        raise GrantFileError(path, "broker", _format_errors(exc)) from exc
    rate_limit: RateLimit | None = None
    if raw.get("rate_limit") is not None:
        try:
            rate_limit = RateLimit.model_validate(raw["rate_limit"])
        except ValidationError as exc:
            raise GrantFileError(path, "rate_limit", _format_errors(exc)) from exc
    raw_grants = raw["grants"]
    if not isinstance(raw_grants, list):
        raise GrantFileError(path, "grants", "must be a list")
    grants = tuple(_parse_grant(path, index, item) for index, item in enumerate(raw_grants))
    _check_unique(path, grants)
    presence: PresenceConfig | None = None
    if raw.get("presence") is not None:
        try:
            presence = PresenceConfig.model_validate(raw["presence"])
        except ValidationError as exc:
            raise GrantFileError(path, "presence", _format_errors(exc)) from exc
    return SatelliteConfig(
        path=path, satellite=name, broker=broker, rate_limit=rate_limit, grants=grants, presence=presence
    )


def _blocked_reason(grant: Grant, global_config: GlobalConfig) -> str | None:
    """Find out why a grant explicitly asks for something that is globally blocked.

    Default actions are not considered: they are silently dropped by the policy.

    Args:
        grant: The grant.
        global_config: The global configuration.

    Returns:
        A reason, or None if nothing explicit is blocked.
    """
    if isinstance(grant, ButtonGrant):
        if global_config.blocks_service(grant.service):
            return f"free button service '{grant.service}' is blocked"
        return None
    domain = grant.domain
    if grant.mode is not Mode.control:
        return None
    if global_config.blocks_domain(domain.value):
        return f"domain '{domain}' is blocked, mode 'control' is not possible"
    services: list[tuple[str, str]] = []
    for action in grant.actions or ():
        services.append((f"action '{action}'", ACTION_SERVICES[domain][action]))
    for part in grant.parts or ():
        services.extend((f"part '{part}'", service) for service in sorted(PART_SERVICES[part]))
    if grant.activities:
        services.append(("activities", REMOTE_ACTIVITY_SERVICE))
    if grant.buttons:
        services.append(("buttons", REMOTE_BUTTON_SERVICE))
    for label, service in services:
        if global_config.blocks_service(service):
            return f"{label} needs the blocked service '{service}'"
    return None


def check_global_blocks(satellite: SatelliteConfig, global_config: GlobalConfig, global_path: Path | None) -> None:
    """Reject grants that explicitly ask for something globally blocked (FR-12).

    Args:
        satellite: The satellite configuration.
        global_config: The global configuration.
        global_path: Path of the global file, named in the message.

    Raises:
        GrantFileError: If an explicit grant needs a blocked service or domain.
    """
    source = f"blocked by {global_path if global_path is not None else 'global configuration'}"
    for index, grant in enumerate(satellite.grants):
        reason = _blocked_reason(grant, global_config)
        if reason is not None:
            raise GrantFileError(satellite.path, _grant_label(index, grant), f"{reason} ({source})")


GLOBAL_FILE_NAME = "global.yaml"
"""The only accepted name of the global file."""

_YAML_SUFFIXES = frozenset({".yaml", ".yml"})


@dataclass(frozen=True)
class ConfigFiles:
    """The files of a configuration directory.

    Attributes:
        global_path: ``global.yaml`` if present.
        satellites: Satellite files sorted by name.
    """

    global_path: Path | None
    satellites: tuple[Path, ...]


def scan_config_dir(directory: Path) -> ConfigFiles:
    """List the configuration files of a directory; nothing may be skipped silently.

    Rules for every entry:

    * Names starting with ``.`` are ignored (container platforms mount ConfigMaps and Secrets with ``..data`` links
      and ``..<timestamp>`` directories). The visible entries of such a mount are symbolic links to regular files,
      which are followed.
    * ``global.yaml`` is the global file. It must be a regular file (or a link to one), otherwise loading fails.
    * A file that only differs from it in case or in ``.yml`` (``Global.yaml``, ``global.YAML``, ``global.yml``) is a
      misnamed global file and is rejected, because silently treating it as a satellite or ignoring it would lose
      the blocks.
    * ``*.yaml`` and ``*.yml`` (suffix compared case-insensitively) are satellite files; a directory or a dangling
      link with such a name fails when it is read.
    * Other sub-directories are ignored.
    * Any other entry (``b.yaml.bak``, ``notes.txt``) is rejected.

    Args:
        directory: The configuration directory.

    Returns:
        The global file and the satellite files.

    Raises:
        GrantFileError: If the directory cannot be listed, a misnamed global file or a foreign entry is present.
    """
    try:
        entries = sorted(directory.iterdir(), key=lambda item: item.name)
    except OSError as exc:
        raise GrantFileError(directory, "directory", f"cannot list directory: {exc}") from exc
    global_path: Path | None = None
    satellites: list[Path] = []
    for entry in entries:
        name = entry.name
        if name.startswith("."):
            continue
        if name == GLOBAL_FILE_NAME:
            global_path = entry
        elif name.casefold() in {GLOBAL_FILE_NAME, "global.yml"}:
            raise GrantFileError(entry, "file", f"misnamed global file, the name must be exactly '{GLOBAL_FILE_NAME}'")
        elif Path(name).suffix.casefold() in _YAML_SUFFIXES:
            satellites.append(entry)
        elif not entry.is_dir():
            raise GrantFileError(entry, "file", "not a configuration file (expected *.yaml or *.yml); remove it")
    return ConfigFiles(global_path=global_path, satellites=tuple(satellites))


def _check_topics(path: Path, root: TopicRoot, grants: tuple[Grant, ...]) -> None:
    """Check that every grant yields valid topics of bounded length below the satellite's root.

    Args:
        path: The satellite file.
        root: The topic root of the satellite.
        grants: The validated grants.

    Raises:
        GrantFileError: If a grant id or remote button key is too long or a topic cannot be built.
    """
    for index, grant in enumerate(grants):
        keys = [grant.grant_id]
        if isinstance(grant, EntityGrant):
            keys.extend(button.key for button in grant.buttons or ())
        for key in keys:
            if len(key) > MAX_ID_LENGTH:
                raise GrantFileError(
                    path, _grant_label(index, grant), f"'{key}' is longer than {MAX_ID_LENGTH} characters"
                )
        object_id = f"hasplitbridge_{root.name}_{grant.grant_id}_{_WORST_SUFFIX}"
        try:
            topics = (
                root.discovery_config(Component.BINARY_SENSOR, object_id),
                root.command(grant.grant_id, f"button_{'x' * MAX_ID_LENGTH}"),
                root.state(grant.grant_id, "availability"),
            )
        except ValueError as exc:
            raise GrantFileError(path, _grant_label(index, grant), f"invalid topic: {exc}") from exc
        if any(len(topic) > MAX_TOPIC_LENGTH for topic in topics):
            raise GrantFileError(path, _grant_label(index, grant), "topics derived from this grant would be too long")


def _topic_root(satellite: SatelliteConfig, global_config: GlobalConfig, global_path: Path | None) -> TopicRoot:
    """Build and validate the topic root of a satellite.

    Args:
        satellite: The satellite configuration.
        global_config: The global configuration (``topic_prefix``).
        global_path: Path of the global file for the message, None if defaults are used.

    Returns:
        The topic root.

    Raises:
        GrantFileError: If prefix and satellite name do not give a valid, short enough topic root.
    """
    try:
        return TopicRoot(global_config.topic_prefix, satellite.satellite)
    except ValueError as exc:
        origin = f"topic_prefix of {global_path}" if global_path is not None else "the default topic_prefix"
        raise GrantFileError(satellite.path, "satellite", f"invalid topic root ({exc}); see {origin}") from exc


def presence_main_topic(global_config: GlobalConfig, satellite: str, tracker_id: str) -> str:
    """Build the topic on the main instance's broker for one tracker of one satellite.

    Args:
        global_config: The global configuration (``presence_topic_prefix``).
        satellite: Satellite name, ``[a-z0-9_]+``.
        tracker_id: Tracker id, ``[a-z0-9_]+``.

    Returns:
        ``<presence_topic_prefix>/<satellite>/<tracker_id>``.
    """
    return f"{global_config.presence_topic_prefix}/{satellite}/{tracker_id}"


def _check_presence(satellite: SatelliteConfig, global_config: GlobalConfig, global_path: Path | None) -> None:
    """Check that a satellite's presence block is usable under the global configuration.

    Args:
        satellite: The satellite configuration.
        global_config: The global configuration.
        global_path: Path of the global file for the message, None if defaults are used.

    Raises:
        GrantFileError: If ``mqtt.publish`` is globally blocked or a topic on the main broker would be too long.
    """
    if satellite.presence is None:
        return
    origin = str(global_path) if global_path is not None else "the defaults"
    if global_config.blocks_service(PRESENCE_SERVICE):
        raise GrantFileError(satellite.path, "presence", f"needs {PRESENCE_SERVICE}, which is blocked in {origin}")
    for tracker in satellite.presence.trackers:
        if len(presence_main_topic(global_config, satellite.satellite, tracker.id)) > MAX_TOPIC_LENGTH:
            raise GrantFileError(satellite.path, "presence", f"topic of tracker '{tracker.id}' would be too long")


def load_config_dir(directory: Path, allow_no_satellites: bool = False) -> BridgeConfig:
    """Load a whole configuration directory.

    Args:
        directory: Directory with an optional ``global.yaml`` and one YAML file per satellite (see
            :func:`scan_config_dir` for what is accepted and rejected).
        allow_no_satellites: Accept a directory without satellite files (for ``suggest``).

    Returns:
        The validated configuration with global blocks applied.

    Raises:
        GrantFileError: If anything is invalid, a satellite name occurs twice or no satellite file exists.
    """
    if not directory.is_dir():
        raise GrantFileError(directory, "directory", "not a directory")
    found = scan_config_dir(directory)
    global_config = load_global(found.global_path) if found.global_path is not None else GlobalConfig()
    if not found.satellites and not allow_no_satellites:
        raise GrantFileError(directory, "directory", "no satellite file (*.yaml, *.yml) found")
    satellites: list[SatelliteConfig] = []
    names: dict[str, Path] = {}
    for file in found.satellites:
        satellite = load_satellite(file)
        if satellite.satellite in names:
            raise GrantFileError(
                file,
                "satellite",
                f"duplicate satellite name '{satellite.satellite}', first used in {names[satellite.satellite]}",
            )
        names[satellite.satellite] = file
        _check_topics(file, _topic_root(satellite, global_config, found.global_path), satellite.grants)
        check_global_blocks(satellite, global_config, found.global_path)
        _check_presence(satellite, global_config, found.global_path)
        satellites.append(satellite)
    return BridgeConfig(global_config=global_config, global_path=found.global_path, satellites=tuple(satellites))
