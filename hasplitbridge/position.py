"""The numeric fields of a geographic position and their ranges (pure, no I/O).

Shared by both directions: positions a satellite reports (``presence.py``) and positions of granted trackers that
the bridge shows in a satellite (``mapping_tracker.py``). Field names are those of Home Assistant's tracker entities.
"""

import math
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType


@dataclass(frozen=True)
class FieldSpec:
    """Range of one numeric field of a position.

    Attributes:
        minimum: Smallest accepted value (inclusive).
        maximum: Largest accepted value (inclusive).
        required: Whether a position without this field is incomplete.
    """

    minimum: float
    maximum: float
    required: bool = False


FIELDS: Mapping[str, FieldSpec] = MappingProxyType(
    {
        "latitude": FieldSpec(-90.0, 90.0, required=True),
        "longitude": FieldSpec(-180.0, 180.0, required=True),
        "gps_accuracy": FieldSpec(0.0, 1_000_000.0),
        "altitude": FieldSpec(-1_000.0, 100_000.0),
        "vertical_accuracy": FieldSpec(0.0, 1_000_000.0),
        "course": FieldSpec(0.0, 360.0),
        "speed": FieldSpec(0.0, 1_000.0),
    }
)
"""The complete set of position fields and their ranges."""


def is_number(value: object) -> bool:
    """Tell whether a value is a finite number (never a boolean).

    Args:
        value: The candidate.

    Returns:
        True for a finite ``int`` or ``float``.
    """
    if isinstance(value, bool) or not isinstance(value, int | float):
        return False
    return not isinstance(value, float) or math.isfinite(value)


def in_range(value: float, spec: FieldSpec) -> bool:
    """Tell whether a number lies inside the range of a field.

    Args:
        value: A finite number.
        spec: The field.

    Returns:
        True if ``minimum <= value <= maximum``.
    """
    return spec.minimum <= value <= spec.maximum
