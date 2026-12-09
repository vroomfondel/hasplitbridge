"""Boundary model of a Home Assistant state object (pure: no I/O).

The WebSocket API of the main instance delivers states as ``{"entity_id", "state", "attributes", ...}``. This module
validates such a value once, at the boundary, and exposes only what the mapping needs through typed accessors. The
attributes of an entity are foreign data: an accessor never raises, a missing, mistyped, non-finite or otherwise
malformed attribute is simply absent (``None`` or an empty tuple). Strings are sanitised here, so that no payload built
from a snapshot can fail to encode as UTF-8: a text attribute with a lone surrogate counts as absent, a lone surrogate
in the state is replaced, and the state and the unit are capped at 255 characters.
"""

import math
from collections.abc import Mapping
from enum import StrEnum
from types import MappingProxyType
from typing import Annotated

from pydantic import AfterValidator
from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field
from pydantic import StringConstraints
from pydantic import field_validator

from hasplitbridge.grants import ENTITY_ID_PATTERN
from hasplitbridge.grants import JsonValue

STATE_UNAVAILABLE = "unavailable"
"""State string of an entity whose integration cannot reach it."""

STATE_UNKNOWN = "unknown"
"""State string of an entity without a known state."""

MAX_STATE_LENGTH = 255
"""Longest state string kept (Home Assistant itself limits states to 255 characters)."""

MAX_UNIT_LENGTH = 255
"""Longest unit of measurement kept; a longer one is treated as absent."""

REPLACEMENT_CHARACTER = "\ufffd"
"""Replaces a code point in a state that UTF-8 cannot encode (a lone surrogate)."""

FEATURE_COVER_SET_POSITION = 4
"""Bit of ``supported_features`` of a cover: set the position."""

FEATURE_COVER_SET_TILT_POSITION = 128
"""Bit of ``supported_features`` of a cover: set the tilt position."""


class TemperatureUnit(StrEnum):
    """Temperature unit of the main instance; commands and climate states are passed on in this unit."""

    celsius = "°C"
    fahrenheit = "°F"

    @property
    def mqtt_value(self) -> str:
        """The value of the MQTT climate option ``temperature_unit``.

        Returns:
            ``C`` or ``F``.
        """
        return "C" if self is TemperatureUnit.celsius else "F"


def _freeze(value: JsonValue) -> JsonValue:
    """Recursively make a JSON-like value immutable; non-finite floats become None.

    Args:
        value: A validated JSON-like value.

    Returns:
        The immutable equivalent.
    """
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, Mapping):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, tuple):
        return tuple(_freeze(item) for item in value)
    return value


def _freeze_attributes(value: Mapping[str, JsonValue]) -> Mapping[str, JsonValue]:
    """Make the attribute mapping of a snapshot deeply immutable.

    Args:
        value: The validated attributes.

    Returns:
        A read-only mapping.
    """
    return MappingProxyType({key: _freeze(item) for key, item in value.items()})


def _encodable(text: str) -> bool:
    """Tell whether a string can be written as UTF-8 (it has no lone surrogate).

    Args:
        text: Any string.

    Returns:
        True if ``text.encode("utf-8")`` succeeds.
    """
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _clean_state(text: str) -> str:
    """Make a state string safe for a payload: unencodable code points replaced, capped.

    Args:
        text: The state string.

    Returns:
        A string that encodes as UTF-8 and has at most :data:`MAX_STATE_LENGTH` characters.
    """
    if not _encodable(text):
        text = "".join(char if _encodable(char) else REPLACEMENT_CHARACTER for char in text)
    return text[:MAX_STATE_LENGTH]


def _text(value: JsonValue) -> str | None:
    """Read a non-empty string that UTF-8 can encode.

    Args:
        value: An attribute value.

    Returns:
        The string, or None if the value is not a non-empty string or contains a lone surrogate (such a string could
        never be published, so it is treated as absent).
    """
    return value if isinstance(value, str) and value and _encodable(value) else None


def _number(value: JsonValue) -> float | None:
    """Read a finite number; booleans are not numbers.

    Args:
        value: An attribute value.

    Returns:
        The number as float, or None.
    """
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        result = float(value)
    except OverflowError:
        return None
    return result if math.isfinite(result) else None


def _integer(value: JsonValue) -> int | None:
    """Read an integer; an integral float is accepted, booleans are not.

    Args:
        value: An attribute value.

    Returns:
        The integer, or None.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    number = _number(value)
    if number is not None and number.is_integer():
        return int(number)
    return None


def _texts(value: JsonValue) -> tuple[str, ...]:
    """Read a list of strings; entries that are not non-empty strings and duplicates are dropped.

    Args:
        value: An attribute value.

    Returns:
        The unique strings in order, empty if the value is not a list.
    """
    if not isinstance(value, tuple):
        return ()
    seen: dict[str, None] = {}
    for item in value:
        text = _text(item)
        if text is not None:
            seen.setdefault(text, None)
    return tuple(seen)


class EntitySnapshot(BaseModel):
    """State object of one entity of the main instance, validated at the boundary.

    The model deliberately uses ``extra="ignore"``: Home Assistant adds fields (``last_changed``, ``context``, ...) the
    bridge does not need and that must not make the snapshot invalid. Everything the mapping may use is reachable
    through the accessors; the raw ``attributes`` are never copied into a payload.

    Attributes:
        entity_id: Entity id ``domain.object_id``.
        state: The state string (``unavailable`` and ``unknown`` are ordinary values here).
        attributes: Read-only attributes; lists are tuples, non-finite numbers are None.
    """

    model_config = ConfigDict(frozen=True, extra="ignore")

    entity_id: Annotated[str, StringConstraints(pattern=ENTITY_ID_PATTERN)]
    state: str
    attributes: Annotated[Mapping[str, JsonValue], AfterValidator(_freeze_attributes)] = Field(
        default_factory=lambda: MappingProxyType({})
    )

    @field_validator("state")
    @classmethod
    def _sanitise_state(cls, value: str) -> str:
        """Replace unencodable code points in the state and cap its length.

        Args:
            value: The state string.

        Returns:
            The cleaned state.
        """
        return _clean_state(value)

    def _attr(self, key: str) -> JsonValue:
        """Read one raw attribute.

        Args:
            key: The attribute name (always a literal of this module).

        Returns:
            The value, or None if absent.
        """
        return self.attributes.get(key)

    @property
    def domain(self) -> str:
        """The domain part of the entity id.

        Returns:
            For example ``light``.
        """
        return self.entity_id.partition(".")[0]

    @property
    def is_unavailable(self) -> bool:
        """Whether the entity is unavailable on the main instance.

        Returns:
            True if the state is ``unavailable``.
        """
        return self.state == STATE_UNAVAILABLE

    @property
    def is_unknown(self) -> bool:
        """Whether the state of the entity is unknown.

        Returns:
            True if the state is ``unknown``.
        """
        return self.state == STATE_UNKNOWN

    @property
    def friendly_name(self) -> str | None:
        """The friendly name.

        Returns:
            The name, or None.
        """
        return _text(self._attr("friendly_name"))

    @property
    def device_class(self) -> str | None:
        """The device class, restricted to ``[a-z_]+``.

        Returns:
            The device class, or None.
        """
        value = _text(self._attr("device_class"))
        if value is not None and all((char.islower() and char.isascii()) or char == "_" for char in value):
            return value
        return None

    @property
    def unit_of_measurement(self) -> str | None:
        """The unit of measurement.

        Returns:
            The unit, or None if absent or longer than :data:`MAX_UNIT_LENGTH`.
        """
        value = _text(self._attr("unit_of_measurement"))
        return value if value is not None and len(value) <= MAX_UNIT_LENGTH else None

    @property
    def state_class(self) -> str | None:
        """The state class.

        Returns:
            The state class, or None.
        """
        return _text(self._attr("state_class"))

    @property
    def suggested_display_precision(self) -> int | None:
        """The suggested number of decimals, 0 to 9.

        Returns:
            The precision, or None.
        """
        value = _integer(self._attr("suggested_display_precision"))
        return value if value is not None and 0 <= value <= 9 else None

    @property
    def options(self) -> tuple[str, ...]:
        """The options of a select, input_select or enum sensor.

        Returns:
            The unique options, possibly empty.
        """
        return _texts(self._attr("options"))

    @property
    def supported_features(self) -> int:
        """The ``supported_features`` bit field.

        Returns:
            The bit field, 0 if absent or malformed.
        """
        value = _integer(self._attr("supported_features"))
        return value if value is not None and value >= 0 else 0

    @property
    def brightness(self) -> int | None:
        """The brightness of a light, 0 to 255.

        Returns:
            The brightness, or None.
        """
        value = _integer(self._attr("brightness"))
        return value if value is not None and 0 <= value <= 255 else None

    @property
    def color_mode(self) -> str | None:
        """The active colour mode of a light.

        Returns:
            The mode, or None.
        """
        return _text(self._attr("color_mode"))

    @property
    def supported_color_modes(self) -> frozenset[str]:
        """The colour modes the light supports.

        Returns:
            The set of modes, possibly empty.
        """
        return frozenset(_texts(self._attr("supported_color_modes")))

    @property
    def rgb_color(self) -> tuple[int, int, int] | None:
        """The colour of a light as RGB.

        Returns:
            Three integers 0 to 255, or None.
        """
        raw = self._attr("rgb_color")
        if not isinstance(raw, tuple) or len(raw) != 3:
            return None
        channels = [_integer(item) for item in raw]
        red, green, blue = channels
        if red is None or green is None or blue is None:
            return None
        if not all(0 <= channel <= 255 for channel in (red, green, blue)):
            return None
        return (red, green, blue)

    @property
    def color_temp_kelvin(self) -> int | None:
        """The colour temperature of a light in Kelvin.

        Returns:
            The temperature, or None.
        """
        value = _integer(self._attr("color_temp_kelvin"))
        return value if value is not None and value > 0 else None

    @property
    def min_color_temp_kelvin(self) -> int | None:
        """The lowest colour temperature the light supports.

        Returns:
            The temperature in Kelvin, or None.
        """
        value = _integer(self._attr("min_color_temp_kelvin"))
        return value if value is not None and value > 0 else None

    @property
    def max_color_temp_kelvin(self) -> int | None:
        """The highest colour temperature the light supports.

        Returns:
            The temperature in Kelvin, or None.
        """
        value = _integer(self._attr("max_color_temp_kelvin"))
        return value if value is not None and value > 0 else None

    @property
    def current_position(self) -> int | None:
        """The position of a cover, 0 to 100.

        Returns:
            The position, or None.
        """
        value = _integer(self._attr("current_position"))
        return value if value is not None and 0 <= value <= 100 else None

    @property
    def current_tilt_position(self) -> int | None:
        """The tilt position of a cover, 0 to 100.

        Returns:
            The position, or None.
        """
        value = _integer(self._attr("current_tilt_position"))
        return value if value is not None and 0 <= value <= 100 else None

    @property
    def current_temperature(self) -> float | None:
        """The measured temperature of a climate entity.

        Returns:
            The temperature, or None.
        """
        return _number(self._attr("current_temperature"))

    @property
    def target_temperature(self) -> float | None:
        """The target temperature of a climate entity (attribute ``temperature``).

        Returns:
            The temperature, or None.
        """
        return _number(self._attr("temperature"))

    @property
    def min_temp(self) -> float | None:
        """The lowest target temperature a climate entity accepts.

        Returns:
            The temperature, or None.
        """
        return _number(self._attr("min_temp"))

    @property
    def max_temp(self) -> float | None:
        """The highest target temperature a climate entity accepts.

        Returns:
            The temperature, or None.
        """
        return _number(self._attr("max_temp"))

    @property
    def target_temp_step(self) -> float | None:
        """The step of the target temperature, above 0.

        Returns:
            The step, or None.
        """
        value = _number(self._attr("target_temp_step"))
        return value if value is not None and value > 0 else None

    @property
    def hvac_action(self) -> str | None:
        """The current action of a climate entity.

        Returns:
            The action, or None.
        """
        return _text(self._attr("hvac_action"))

    @property
    def hvac_modes(self) -> tuple[str, ...]:
        """The HVAC modes of a climate entity.

        Returns:
            The modes, possibly empty.
        """
        return _texts(self._attr("hvac_modes"))

    @property
    def fan_modes(self) -> tuple[str, ...]:
        """The fan modes of a climate entity.

        Returns:
            The modes, possibly empty.
        """
        return _texts(self._attr("fan_modes"))

    @property
    def fan_mode(self) -> str | None:
        """The current fan mode of a climate entity.

        Returns:
            The mode, or None.
        """
        return _text(self._attr("fan_mode"))

    @property
    def preset_modes(self) -> tuple[str, ...]:
        """The preset modes of a climate entity.

        Returns:
            The modes, possibly empty.
        """
        return _texts(self._attr("preset_modes"))

    @property
    def preset_mode(self) -> str | None:
        """The current preset mode of a climate entity.

        Returns:
            The mode, or None.
        """
        return _text(self._attr("preset_mode"))

    @property
    def percentage(self) -> int | None:
        """The speed of a fan in percent, 0 to 100.

        Returns:
            The percentage, or None.
        """
        value = _integer(self._attr("percentage"))
        return value if value is not None and 0 <= value <= 100 else None

    @property
    def direction(self) -> str | None:
        """The direction of a fan.

        Returns:
            The direction, or None.
        """
        return _text(self._attr("direction"))

    @property
    def current_activity(self) -> str | None:
        """The running activity of a remote (attribute ``current_activity``).

        Returns:
            The activity name, or None if absent, empty or not a string.
        """
        return _text(self._attr("current_activity"))

    @property
    def activity_list(self) -> tuple[str, ...]:
        """The activities a remote reports about itself (attribute ``activity_list``), for the ``check`` command only.

        Returns:
            The unique activity names, possibly empty.
        """
        return _texts(self._attr("activity_list"))

    @property
    def range_min(self) -> float | None:
        """The lower bound of a number or input_number (attribute ``min``).

        Returns:
            The bound, or None.
        """
        return _number(self._attr("min"))

    @property
    def range_max(self) -> float | None:
        """The upper bound of a number or input_number (attribute ``max``).

        Returns:
            The bound, or None.
        """
        return _number(self._attr("max"))

    @property
    def step(self) -> float | None:
        """The step of a number or input_number, above 0.

        Returns:
            The step, or None.
        """
        value = _number(self._attr("step"))
        return value if value is not None and value > 0 else None

    @property
    def mode(self) -> str | None:
        """The display mode of a number or input_number.

        Returns:
            The mode, or None.
        """
        return _text(self._attr("mode"))

    @property
    def volume_level(self) -> float | None:
        """The volume of a media player, 0 to 1.

        Returns:
            The level, or None.
        """
        value = _number(self._attr("volume_level"))
        return value if value is not None and 0 <= value <= 1 else None

    @property
    def is_volume_muted(self) -> bool | None:
        """Whether a media player is muted.

        Returns:
            True or False if the attribute is a boolean, else None.
        """
        value = self._attr("is_volume_muted")
        return value if isinstance(value, bool) else None

    @property
    def source(self) -> str | None:
        """The selected source of a media player.

        Returns:
            The source, or None.
        """
        return _text(self._attr("source"))

    @property
    def source_list(self) -> tuple[str, ...]:
        """The sources a media player offers.

        Returns:
            The unique sources, possibly empty.
        """
        return _texts(self._attr("source_list"))

    @property
    def media_title(self) -> str | None:
        """The title of the current media of a media player.

        Returns:
            The title, or None.
        """
        return _text(self._attr("media_title"))
