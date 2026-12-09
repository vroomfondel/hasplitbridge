"""Discovery and state builders of the light (MQTT ``light`` with ``schema: json``) (pure).

Facts used (documentation reading): ``command_topic`` is required; ``color_temp_kelvin: true`` makes colour
temperatures Kelvin; ``supported_color_modes`` must be only ``["onoff"]`` or only ``["brightness"]`` if either is used;
``brightness`` is "the light supports brightness when an rgb mode is supported"; ``flash`` and ``transition`` default
to true and are switched off so that Home Assistant never sends those fields; ``effect`` defaults to false.

Brightness is implied by colour modes in Home Assistant: if a colour is allowed but ``brightness`` is not, the
satellite UI still shows a brightness slider, but ``brightness`` is sent as ``false`` and every command that carries
a ``brightness`` field is rejected by the bridge.
"""

import math

from pydantic import BaseModel
from pydantic import ConfigDict

from hasplitbridge.grants import Action
from hasplitbridge.grants import JsonValue
from hasplitbridge.hamodel import EntitySnapshot
from hasplitbridge.mapping_common import Config
from hasplitbridge.mapping_common import base_config
from hasplitbridge.mapping_common import known_state
from hasplitbridge.mapping_limits import HA_COLOR_MODES_RGB
from hasplitbridge.mapping_limits import kelvin_range
from hasplitbridge.mapping_limits import usable_range
from hasplitbridge.mapping_types import CommandChannel
from hasplitbridge.mapping_types import GrantPlan
from hasplitbridge.mapping_types import Message
from hasplitbridge.mapping_types import SatelliteEntity
from hasplitbridge.mapping_types import StateChannel
from hasplitbridge.mapping_types import canonical_json

_NO_BRIGHTNESS_MODES: frozenset[str] = frozenset({"onoff", "unknown"})


class LightCaps(BaseModel):
    """What the satellite light offers: allowed by the grant AND supported by the main light.

    Attributes:
        color_modes: The value of ``supported_color_modes``: ``["onoff"]``, ``["brightness"]`` or a subset of
            ``["rgb", "color_temp"]``.
        brightness: Whether brightness may be commanded (the grant allows it and the light supports it).
        kelvin: The ``(min, max)`` Kelvin range when ``color_temp`` is offered, else None.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    color_modes: tuple[str, ...]
    brightness: bool
    kelvin: tuple[int, int] | None

    @property
    def shows_brightness(self) -> bool:
        """Whether the state carries a brightness (any mode other than ``onoff``).

        Returns:
            True for ``brightness``, ``rgb`` and ``color_temp``.
        """
        return self.color_modes != ("onoff",)


def light_caps(plan: GrantPlan, snapshot: EntitySnapshot | None) -> LightCaps:
    """Intersect what the grant allows with what the main light supports.

    Any of ``hs``, ``xy``, ``rgb``, ``rgbw`` and ``rgbww`` on the main light counts as "supports rgb". Without a
    snapshot nothing is known to be supported, so only ``onoff`` is offered. The ``color_temp`` mode is offered only if
    the light supports it and its Kelvin range is bounded on both sides by the grant's limit or by the light's own
    range with ``min < max`` (see :func:`~hasplitbridge.mapping_limits.kelvin_range`); otherwise no value could be
    accepted and the mode is left out.

    Args:
        plan: The light grant plan.
        snapshot: The light's state, if present.

    Returns:
        The capabilities.
    """
    main = snapshot.supported_color_modes if snapshot is not None else frozenset[str]()
    brightness_supported = bool(main - _NO_BRIGHTNESS_MODES)
    allowed = plan.effective
    rgb = Action.color in allowed and bool(main & HA_COLOR_MODES_RGB)
    kelvin: tuple[int, int] | None = None
    if Action.color_temp in allowed and "color_temp" in main:
        span = usable_range(kelvin_range(plan, snapshot))
        if span is not None:
            kelvin = (math.ceil(span[0]), math.floor(span[1]))
            if kelvin[0] >= kelvin[1]:
                kelvin = None
    modes = tuple(mode for mode, offered in (("rgb", rgb), ("color_temp", kelvin is not None)) if offered)
    if modes:
        return LightCaps(color_modes=modes, brightness=Action.brightness in allowed, kelvin=kelvin)
    if Action.brightness in allowed and brightness_supported:
        return LightCaps(color_modes=("brightness",), brightness=True, kelvin=None)
    return LightCaps(color_modes=("onoff",), brightness=False, kelvin=None)


def light_discovery(plan: GrantPlan, entity: SatelliteEntity, snapshot: EntitySnapshot | None) -> Config:
    """Build the discovery payload of the JSON light.

    Args:
        plan: The grant plan.
        entity: The satellite entity.
        snapshot: The state, if present.

    Returns:
        The payload.
    """
    caps = light_caps(plan, snapshot)
    config = base_config(plan, entity, snapshot)
    config["schema"] = "json"
    config["state_topic"] = plan.state_topic(StateChannel.state)
    config["supported_color_modes"] = caps.color_modes
    config["brightness"] = caps.brightness
    config["color_temp_kelvin"] = True
    config["flash"] = False
    config["transition"] = False
    if caps.kelvin is not None:
        config["min_kelvin"] = caps.kelvin[0]
        config["max_kelvin"] = caps.kelvin[1]
    if entity.route(CommandChannel.set) is not None:
        config["command_topic"] = plan.command_topic(CommandChannel.set)
    return config


def light_states(plan: GrantPlan, entity: SatelliteEntity, snapshot: EntitySnapshot) -> tuple[Message, ...]:
    """Build the JSON state of the light.

    The object has ``state`` (``ON``, ``OFF`` or null for unknown) and, for an ``ON`` light and only where the satellite
    offers them, ``brightness``, ``color_mode`` with ``color`` (``r``, ``g``, ``b``) or ``color_temp`` (Kelvin).

    Args:
        plan: The grant plan.
        entity: The satellite entity.
        snapshot: An available state.

    Returns:
        One message on the ``state`` channel.
    """
    del entity
    caps = light_caps(plan, snapshot)
    body: dict[str, JsonValue] = {}
    state = known_state(snapshot)
    if state == "on":
        body["state"] = "ON"
        body.update(_on_fields(caps, snapshot))
    elif state == "off":
        body["state"] = "OFF"
    else:
        body["state"] = None
    return (Message(topic=plan.state_topic(StateChannel.state), payload=canonical_json(body)),)


def _on_fields(caps: LightCaps, snapshot: EntitySnapshot) -> dict[str, JsonValue]:
    """Build the brightness and colour fields of the state of a light that is on.

    Args:
        caps: What the satellite offers.
        snapshot: The light's state.

    Returns:
        The extra fields, possibly empty.
    """
    fields: dict[str, JsonValue] = {}
    if caps.shows_brightness and snapshot.brightness is not None:
        fields["brightness"] = snapshot.brightness
    main_mode = snapshot.color_mode
    if main_mode is None:
        return fields
    if "rgb" in caps.color_modes and main_mode in HA_COLOR_MODES_RGB and snapshot.rgb_color is not None:
        red, green, blue = snapshot.rgb_color
        fields["color_mode"] = "rgb"
        fields["color"] = {"r": red, "g": green, "b": blue}
    elif "color_temp" in caps.color_modes and main_mode == "color_temp" and snapshot.color_temp_kelvin is not None:
        fields["color_mode"] = "color_temp"
        fields["color_temp"] = snapshot.color_temp_kelvin
    return fields
