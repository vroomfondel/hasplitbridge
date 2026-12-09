"""Effective value ranges and option lists: grant limits intersected with what the main entity offers (pure).

Discovery building (what the satellite UI offers) and command validation (what is accepted) both call these functions,
so the two can never disagree. Ranges are closed ``(low, high)`` pairs; ``None`` means the intersection is empty, in
which case every value is out of range. A bound the entity does not report falls back to the absolute bounds of the
limit key from ``grants.LIMIT_SPECS`` or, if there are none, to a sanity range that is a guard against absurd input and
not a policy.
"""

import math
from decimal import Decimal

from hasplitbridge.grants import Action
from hasplitbridge.grants import EntityGrant
from hasplitbridge.grants import LimitKey
from hasplitbridge.hamodel import EntitySnapshot
from hasplitbridge.mapping_types import GrantPlan
from hasplitbridge.policy import AllowList
from hasplitbridge.policy import absolute_bounds
from hasplitbridge.policy import effective_allow_list
from hasplitbridge.policy import effective_limit

type Range = tuple[float, float]
"""A closed numeric range ``(low, high)``."""

SANE_NUMBER_RANGE: Range = (-1_000_000_000.0, 1_000_000_000.0)
"""Fallback range of a number whose bounds nobody states."""

SANE_TEMPERATURE_RANGE: Range = (-100.0, 500.0)
"""Fallback range of a target temperature whose bounds nobody states (unit-agnostic sanity bound)."""

HA_COLOR_MODES_RGB: frozenset[str] = frozenset({"hs", "xy", "rgb", "rgbw", "rgbww"})
"""Home Assistant colour modes that count as "supports rgb" on the main light."""

HVAC_MODES_MQTT: tuple[str, ...] = ("auto", "off", "cool", "heat", "dry", "fan_only")
"""The only values the MQTT climate option ``modes`` accepts."""


def _grant(plan: GrantPlan) -> EntityGrant:
    """Return the entity grant of a plan.

    Args:
        plan: A grant plan of an entity grant.

    Returns:
        The grant.

    Raises:
        TypeError: If the plan belongs to a free button (a programming error).
    """
    grant = plan.entity_grant
    if grant is None:
        raise TypeError("free button has no entity limits")
    return grant


def intersect(*ranges: Range | None) -> Range | None:
    """Intersect closed ranges.

    Args:
        *ranges: The ranges; None entries stand for an already empty range.

    Returns:
        The intersection, or None if it is empty.
    """
    low = -math.inf
    high = math.inf
    for item in ranges:
        if item is None:
            return None
        low = max(low, item[0])
        high = min(high, item[1])
    return (low, high) if low <= high else None


def _limit_range(plan: GrantPlan, key: LimitKey) -> Range | None:
    """Read the range the grant sets for a key, unbounded if it sets none.

    Args:
        plan: A grant plan of an entity grant.
        key: The limit key.

    Returns:
        The grant range, or the whole real line.
    """
    bounds = effective_limit(_grant(plan), key)
    if bounds is None:
        return (-math.inf, math.inf)
    return (float(bounds.low), float(bounds.high))


def _absolute(plan: GrantPlan, key: LimitKey, fallback: Range) -> Range:
    """Read the absolute bounds of a key or use a fallback.

    Args:
        plan: A grant plan of an entity grant.
        key: The limit key.
        fallback: The range to use if the key has no finite absolute bounds.

    Returns:
        The bounds.
    """
    bounds = absolute_bounds(_grant(plan).domain, key)
    return fallback if bounds is None else (float(bounds.low), float(bounds.high))


def _entity_range(low: float | None, high: float | None) -> Range:
    """Turn possibly missing entity bounds into a range.

    Args:
        low: The entity's lower bound, if reported.
        high: The entity's upper bound, if reported.

    Returns:
        The range with missing sides unbounded.
    """
    return (-math.inf if low is None else low, math.inf if high is None else high)


def brightness_range(plan: GrantPlan) -> Range | None:
    """Range of an accepted ``brightness``.

    Args:
        plan: Plan of a light grant.

    Returns:
        Absolute 0 to 255 intersected with the grant limit.
    """
    return intersect(_absolute(plan, LimitKey.brightness, SANE_NUMBER_RANGE), _limit_range(plan, LimitKey.brightness))


def kelvin_range(plan: GrantPlan, snapshot: EntitySnapshot | None) -> Range | None:
    """Range of an accepted ``color_temp`` in Kelvin.

    Args:
        plan: Plan of a light grant.
        snapshot: The light's state, if present.

    Returns:
        Absolute bounds, the light's own range and the grant limit intersected.
    """
    entity = _entity_range(
        None if snapshot is None else snapshot.min_color_temp_kelvin,
        None if snapshot is None else snapshot.max_color_temp_kelvin,
    )
    return intersect(
        _absolute(plan, LimitKey.color_temp_kelvin, SANE_NUMBER_RANGE),
        entity,
        _limit_range(plan, LimitKey.color_temp_kelvin),
    )


def position_range(plan: GrantPlan, key: LimitKey) -> Range | None:
    """Range of an accepted cover position or tilt position, or of a fan percentage.

    Args:
        plan: Plan of a cover or fan grant.
        key: ``position``, ``tilt_position`` or ``percentage``.

    Returns:
        Absolute 0 to 100 intersected with the grant limit.
    """
    return intersect(_absolute(plan, key, SANE_NUMBER_RANGE), _limit_range(plan, key))


def temperature_range(plan: GrantPlan, snapshot: EntitySnapshot | None) -> Range | None:
    """Range of an accepted target temperature.

    Args:
        plan: Plan of a climate grant.
        snapshot: The climate entity's state, if present.

    Returns:
        The sanity range, the entity's ``min_temp``/``max_temp`` and the grant limit intersected.
    """
    entity = _entity_range(
        None if snapshot is None else snapshot.min_temp, None if snapshot is None else snapshot.max_temp
    )
    return intersect(SANE_TEMPERATURE_RANGE, entity, _limit_range(plan, LimitKey.temperature))


def number_range(plan: GrantPlan, snapshot: EntitySnapshot | None) -> Range | None:
    """Range of an accepted value of a number or input_number.

    Args:
        plan: Plan of a number grant.
        snapshot: The entity's state, if present.

    Returns:
        The sanity range, the entity's ``min``/``max`` and the grant limit intersected.
    """
    entity = _entity_range(
        None if snapshot is None else snapshot.range_min, None if snapshot is None else snapshot.range_max
    )
    return intersect(SANE_NUMBER_RANGE, entity, _limit_range(plan, LimitKey.value))


_ALLOW_LISTS: dict[Action, AllowList] = {
    Action.select_option: AllowList.options,
    Action.set_fan_mode: AllowList.fan_modes,
    Action.set_preset_mode: AllowList.preset_modes,
}


def allowed_choices(plan: GrantPlan, snapshot: EntitySnapshot | None, action: Action) -> tuple[str, ...]:
    """List the strings a choice action accepts: what the entity offers intersected with the grant's allow-list.

    The order is the entity's. Without a snapshot the grant's allow-list is all that is known; without an allow-list
    and without a snapshot nothing is known and nothing is accepted. An entity that offers nothing accepts nothing.

    Args:
        plan: Plan of an entity grant.
        snapshot: The entity's state, if present.
        action: ``select_option``, ``set_fan_mode`` or ``set_preset_mode``.

    Returns:
        The accepted strings, possibly empty.
    """
    kind = _ALLOW_LISTS[action]
    allow = effective_allow_list(_grant(plan), kind)
    if snapshot is None:
        return () if allow is None else allow
    offered = {
        Action.select_option: snapshot.options,
        Action.set_fan_mode: snapshot.fan_modes,
        Action.set_preset_mode: snapshot.preset_modes,
    }[action]
    return offered if allow is None else tuple(item for item in offered if item in allow)


def whole(value: float) -> int | float:
    """Return an integral float as int so that serialisation is stable (``18`` not ``18.0``).

    Args:
        value: A finite number.

    Returns:
        The int if the value is integral, else the float.
    """
    return int(value) if value.is_integer() else value


def format_number(value: float) -> str:
    """Format a finite number as plain text the way Home Assistant expects it (no exponent for ordinary values).

    Args:
        value: A finite number.

    Returns:
        ``21`` or ``21.5``.
    """
    text = str(whole(value))
    return format(Decimal(text), "f") if "e" in text.lower() else text
