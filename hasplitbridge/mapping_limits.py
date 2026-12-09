"""Effective value ranges and option lists: grant limits intersected with what the main entity offers (pure).

Discovery building (what the satellite UI offers) and command validation (what is accepted) both call these functions,
so the two can never disagree.

Ranges come in two kinds. The ranges of ``brightness``, cover positions, fan percentages and volume levels are
bounded by the domain itself (the absolute bounds of ``grants.LIMIT_SPECS``), so they are always known. The ranges of
a colour temperature, a target temperature and a number are open by nature and fail closed: a side counts as bounded
only by something real, namely the grant's limit (``limits``, always both sides) or the bound the main entity reports
(``min_color_temp_kelvin``/``max_color_temp_kelvin``, ``min_temp``/``max_temp``, ``min``/``max``). An entity that is
absent, ``unavailable`` or reports no bound on a side, and has no grant limit, gives :attr:`RangeGap.unknown` and every
value is rejected. The sanity constants and the absolute bounds of the colour temperature only ever narrow a range
that is already bounded on both sides; they are never the sole bound. An empty intersection gives
:attr:`RangeGap.empty`.
"""

import math
from decimal import Decimal
from enum import StrEnum

from hasplitbridge.grants import Action
from hasplitbridge.grants import EntityGrant
from hasplitbridge.grants import LimitKey
from hasplitbridge.hamodel import EntitySnapshot
from hasplitbridge.mapping_common import is_available
from hasplitbridge.mapping_common import sendable
from hasplitbridge.mapping_types import GrantPlan
from hasplitbridge.policy import AllowList
from hasplitbridge.policy import absolute_bounds
from hasplitbridge.policy import effective_allow_list
from hasplitbridge.policy import effective_limit

type Range = tuple[float, float]
"""A closed numeric range ``(low, high)``."""


class RangeGap(StrEnum):
    """Why a range that must be bounded by something real has no usable bounds."""

    unknown = "unknown"
    empty = "empty"


type Effective = Range | RangeGap
"""An effective range, or the reason that no value can be accepted."""

SANE_NUMBER_RANGE: Range = (-1_000_000_000.0, 1_000_000_000.0)
"""Outer guard against absurd numbers; narrows a range that is bounded otherwise, never the sole bound."""

SANE_TEMPERATURE_RANGE: Range = (-100.0, 500.0)
"""Outer guard of a target temperature (unit-agnostic); narrows a bounded range, never the sole bound."""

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


def _grant_range(plan: GrantPlan, key: LimitKey) -> Range | None:
    """Read the range the grant sets for a key.

    Args:
        plan: A grant plan of an entity grant.
        key: The limit key.

    Returns:
        The grant's closed range, or None if the grant sets none.
    """
    bounds = effective_limit(_grant(plan), key)
    return None if bounds is None else (float(bounds.low), float(bounds.high))


def _bounded(grant_limit: Range | None, entity_low: float | None, entity_high: float | None, outer: Range) -> Effective:
    """Combine real bounds (grant limit, entity bounds) into a range that is bounded on both sides.

    Args:
        grant_limit: The grant's range, if it sets one.
        entity_low: The lower bound the entity reports, if any.
        entity_high: The upper bound the entity reports, if any.
        outer: The sanity guard; it only narrows the result.

    Returns:
        The intersection of all real bounds and the guard, :attr:`RangeGap.unknown` if a side has no real bound,
        :attr:`RangeGap.empty` if the intersection is empty.
    """
    lows = [bound for bound in (None if grant_limit is None else grant_limit[0], entity_low) if bound is not None]
    highs = [bound for bound in (None if grant_limit is None else grant_limit[1], entity_high) if bound is not None]
    if not lows or not highs:
        return RangeGap.unknown
    span = intersect(outer, (max(lows), min(highs)))
    return RangeGap.empty if span is None else span


def usable_range(effective: Effective) -> Range | None:
    """Reduce an effective range to what a satellite entity can advertise: bounded and ``low < high``.

    Args:
        effective: The result of one of the ranges that fail closed.

    Returns:
        The range, or None if it is unknown, empty or a single point (Home Assistant requires ``min < max``).
    """
    if isinstance(effective, RangeGap) or effective[0] >= effective[1]:
        return None
    return effective


def brightness_range(plan: GrantPlan) -> Range | None:
    """Range of an accepted ``brightness``.

    Args:
        plan: Plan of a light grant.

    Returns:
        Absolute 0 to 255 intersected with the grant limit.
    """
    return intersect(_absolute(plan, LimitKey.brightness, SANE_NUMBER_RANGE), _limit_range(plan, LimitKey.brightness))


def kelvin_range(plan: GrantPlan, snapshot: EntitySnapshot | None) -> Effective:
    """Range of an accepted ``color_temp`` in Kelvin.

    Bounded by the grant's ``color_temp_kelvin`` limit and by the light's own range, whichever exist; the absolute
    bounds of the limit key only narrow it. Without a bound on a side (no limit, no snapshot, ``unavailable`` or the
    attribute missing) the range is unknown.

    Args:
        plan: Plan of a light grant.
        snapshot: The light's state, if present.

    Returns:
        The range, or the reason there is none.
    """
    reporting = snapshot if is_available(snapshot) and snapshot is not None else None
    return _bounded(
        _grant_range(plan, LimitKey.color_temp_kelvin),
        None if reporting is None else reporting.min_color_temp_kelvin,
        None if reporting is None else reporting.max_color_temp_kelvin,
        _absolute(plan, LimitKey.color_temp_kelvin, SANE_NUMBER_RANGE),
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


def temperature_range(plan: GrantPlan, snapshot: EntitySnapshot | None) -> Effective:
    """Range of an accepted target temperature.

    Bounded by the grant's ``temperature`` limit and by the entity's ``min_temp``/``max_temp``, whichever exist; the
    sanity range only narrows it. Without a bound on a side the range is unknown.

    Args:
        plan: Plan of a climate grant.
        snapshot: The climate entity's state, if present.

    Returns:
        The range, or the reason there is none.
    """
    reporting = snapshot if is_available(snapshot) and snapshot is not None else None
    return _bounded(
        _grant_range(plan, LimitKey.temperature),
        None if reporting is None else reporting.min_temp,
        None if reporting is None else reporting.max_temp,
        SANE_TEMPERATURE_RANGE,
    )


def number_range(plan: GrantPlan, snapshot: EntitySnapshot | None) -> Effective:
    """Range of an accepted value of a number or input_number.

    Bounded by the grant's ``value`` limit and by the entity's ``min``/``max``, whichever exist; the sanity range only
    narrows it. Without a bound on a side the range is unknown.

    Args:
        plan: Plan of a number grant.
        snapshot: The entity's state, if present.

    Returns:
        The range, or the reason there is none.
    """
    reporting = snapshot if is_available(snapshot) and snapshot is not None else None
    return _bounded(
        _grant_range(plan, LimitKey.value),
        None if reporting is None else reporting.range_min,
        None if reporting is None else reporting.range_max,
        SANE_NUMBER_RANGE,
    )


_ALLOW_LISTS: dict[Action, AllowList] = {
    Action.select_option: AllowList.options,
    Action.set_fan_mode: AllowList.fan_modes,
    Action.set_preset_mode: AllowList.preset_modes,
}


def allowed_choices(plan: GrantPlan, snapshot: EntitySnapshot | None, action: Action) -> tuple[str, ...]:
    """List the strings a choice action accepts: what the entity offers intersected with the grant's allow-list.

    Only strings a satellite could send (printable, 1 to 255 characters, see :func:`payloads.is_valid_string`) are
    listed, so everything advertised can also be selected. The order is the entity's. Without a snapshot the grant's
    allow-list is all that is known; without an allow-list and without a snapshot nothing is known and nothing is
    accepted. An entity that offers nothing accepts nothing.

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
        return () if allow is None else sendable(allow)
    offered = {
        Action.select_option: snapshot.options,
        Action.set_fan_mode: snapshot.fan_modes,
        Action.set_preset_mode: snapshot.preset_modes,
    }[action]
    return sendable(offered if allow is None else (item for item in offered if item in allow))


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
