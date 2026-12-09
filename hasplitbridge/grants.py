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
from collections.abc import Mapping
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
from pydantic import StrictFloat
from pydantic import StrictInt
from pydantic import StringConstraints
from pydantic import ValidationError
from pydantic import field_validator
from pydantic import model_validator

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

DISPLAY_ONLY_DOMAINS: frozenset[Domain] = frozenset({Domain.sensor, Domain.binary_sensor})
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

NonEmptyStr = Annotated[str, StringConstraints(min_length=1, pattern=r"\S")]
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

    host: Annotated[str, StringConstraints(min_length=1, pattern=r"^\S+$")]
    port: Annotated[int, Field(strict=True, ge=1, le=65535)]
    tls: bool = False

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

    key: Annotated[str, StringConstraints(pattern=KEY_PATTERN)]
    command: NonEmptyStr
    device: NonEmptyStr | None = None


class GlobalConfig(_Model):
    """Contents of ``global.yaml``.

    Attributes:
        topic_prefix: Topic prefix, default ``sat``.
        guarded_label: Label name that classifies an entity as guarded (FR-20), if configured.
        blocked_domains: Service domains for which no action is ever executed (FR-12).
        blocked_services: ``domain.service`` entries that are never called (FR-12).
    """

    topic_prefix: Annotated[str, StringConstraints(pattern=TOPIC_PREFIX_PATTERN)] = "sat"
    guarded_label: NonEmptyStr | None = None
    blocked_domains: Annotated[
        frozenset[Annotated[str, StringConstraints(pattern=KEY_PATTERN)]], BeforeValidator(_reject_duplicates)
    ] = frozenset()
    blocked_services: Annotated[
        frozenset[Annotated[str, StringConstraints(pattern=ENTITY_ID_PATTERN)]], BeforeValidator(_reject_duplicates)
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

    entity: Annotated[str, StringConstraints(pattern=ENTITY_ID_PATTERN)]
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

    button: Annotated[str, StringConstraints(pattern=KEY_PATTERN)]
    name: NonEmptyStr
    service: Annotated[str, StringConstraints(pattern=ENTITY_ID_PATTERN)]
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
    """

    path: Path
    satellite: Annotated[str, StringConstraints(pattern=KEY_PATTERN)]
    broker: Broker
    rate_limit: RateLimit | None = None
    grants: tuple[Grant, ...]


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


def _duplicate_key(node: yaml.Node) -> str | None:
    """Find a mapping key that occurs twice anywhere below a YAML node.

    Args:
        node: A composed YAML node.

    Returns:
        The first duplicated scalar key, or None.
    """
    if isinstance(node, yaml.MappingNode):
        seen: set[str] = set()
        for key_node, value_node in node.value:
            if isinstance(key_node, yaml.ScalarNode):
                if key_node.value in seen:
                    return str(key_node.value)
                seen.add(key_node.value)
            nested = _duplicate_key(value_node)
            if nested is not None:
                return nested
    elif isinstance(node, yaml.SequenceNode):
        for item in node.value:
            nested = _duplicate_key(item)
            if nested is not None:
                return nested
    return None


def _read_yaml(path: Path) -> Mapping[str, object]:
    """Read a YAML file that must contain a mapping without duplicate keys.

    Args:
        path: The file.

    Returns:
        The top-level mapping.

    Raises:
        GrantFileError: If the file cannot be read, is not valid YAML, has duplicate keys or is not a mapping.
    """
    try:
        text = path.read_text(encoding="utf-8")
        node = yaml.compose(text, Loader=yaml.SafeLoader)
        loaded: object = yaml.safe_load(text)
    except (OSError, UnicodeDecodeError) as exc:
        raise GrantFileError(path, "file", f"cannot read file: {exc}") from exc
    except yaml.YAMLError as exc:
        raise GrantFileError(path, "file", f"invalid YAML: {exc}") from exc
    duplicate = _duplicate_key(node) if node is not None else None
    if duplicate is not None:
        raise GrantFileError(path, "file", f"duplicate key '{duplicate}'")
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


_SATELLITE_KEYS = frozenset({"satellite", "broker", "rate_limit", "grants"})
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
    return SatelliteConfig(path=path, satellite=name, broker=broker, rate_limit=rate_limit, grants=grants)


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


def load_config_dir(directory: Path) -> BridgeConfig:
    """Load a whole configuration directory.

    Args:
        directory: Directory with an optional ``global.yaml`` and one YAML file per satellite.

    Returns:
        The validated configuration with global blocks applied.

    Raises:
        GrantFileError: If anything is invalid, a satellite name occurs twice or no satellite file exists.
    """
    if not directory.is_dir():
        raise GrantFileError(directory, "directory", "not a directory")
    global_path = directory / "global.yaml"
    has_global = global_path.is_file()
    global_config = load_global(global_path) if has_global else GlobalConfig()
    files = sorted(
        item
        for item in directory.iterdir()
        if item.is_file() and item.suffix in {".yaml", ".yml"} and item.name != "global.yaml"
    )
    if not files:
        raise GrantFileError(directory, "directory", "no satellite file (*.yaml, *.yml) found")
    satellites: list[SatelliteConfig] = []
    names: dict[str, Path] = {}
    for file in files:
        satellite = load_satellite(file)
        if satellite.satellite in names:
            raise GrantFileError(
                file,
                "satellite",
                f"duplicate satellite name '{satellite.satellite}', first used in {names[satellite.satellite]}",
            )
        names[satellite.satellite] = file
        check_global_blocks(satellite, global_config, global_path if has_global else None)
        satellites.append(satellite)
    return BridgeConfig(
        global_config=global_config, global_path=global_path if has_global else None, satellites=tuple(satellites)
    )
