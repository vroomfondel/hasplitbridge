"""Building blocks shared by all discovery builders (pure).

The common part of every discovery payload is built here: name, ``unique_id``, ``default_entity_id``, ``device``,
``origin`` and the two-topic availability.

How Home Assistant composes the displayed name (from reading the documentation, not from a running instance): MQTT
entities have ``has_entity_name`` set, so the entity is shown as ``<device name> <name>``. The bridge always sends a
device, so a satellite entity named ``Ceiling`` on the default device is shown as ``Bridge example Ceiling``; on the
device of an area (below) it is shown as ``Example Room Ceiling``. The
``name`` is therefore only the entity part: the grant's ``name``, else the friendly name of the main entity, else the
entity id. Naming the device after the entity and sending ``name: null`` would give the bare name, but that needs one
device per entity and is left to decomposed grants that have a device of their own.
"""

import html
import re
import unicodedata
from collections.abc import Iterable

from hasplitbridge.grants import JsonValue
from hasplitbridge.hamodel import STATE_UNAVAILABLE
from hasplitbridge.hamodel import STATE_UNKNOWN
from hasplitbridge.hamodel import EntitySnapshot
from hasplitbridge.mapping_types import GrantPlan
from hasplitbridge.mapping_types import SatelliteEntity
from hasplitbridge.mapping_types import StateChannel
from hasplitbridge.payloads import is_valid_string
from hasplitbridge.registry import AreaRef
from hasplitbridge.topics import PAYLOAD_OFFLINE
from hasplitbridge.topics import PAYLOAD_ONLINE

ORIGIN_NAME = "hasplitbridge"
"""Value of ``origin.name`` and of the device manufacturer."""

PAYLOAD_RESET = "None"
"""Payload that resets the state of an MQTT entity to ``unknown``.

Used only where the platform documentation names it: switch, select, cover state, fan state and percentage, lock,
number, climate (mode, action, temperatures, fan and preset mode) and numeric sensors. A plain text sensor and an enum
sensor would show or reject the literal ``None``, so they use :data:`PAYLOAD_UNKNOWN`. The binary sensor documents no
reset at all; it uses this payload because it cannot show text.
"""

PAYLOAD_UNKNOWN = "unknown"
"""Fixed placeholder of a text sensor whose value is unknown, empty or not offered; also the extra enum option."""

MAX_NAME_LENGTH = 255
"""Longest name sent to the satellite, in characters."""

type Config = dict[str, JsonValue]
"""A discovery payload under construction."""


def slug(text: str) -> str:
    """Reduce a name to ``[a-z0-9_]+`` for an identifier.

    Args:
        text: Any display name.

    Returns:
        The lower-case ASCII slug, ``device`` if nothing remains.
    """
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", "_", ascii_text.lower()).strip("_") or "device"


def text_payload(text: str | None) -> str:
    """Build the payload of a plain text sensor: the text capped at 255 characters, never empty.

    An empty MQTT payload is deletion of the retained topic for the runner and ignored by Home Assistant, so an empty
    or missing text becomes the placeholder.

    Args:
        text: The text, or None if there is none.

    Returns:
        The text (at most :data:`MAX_NAME_LENGTH` characters), or :data:`PAYLOAD_UNKNOWN` if it is None or empty.
    """
    return PAYLOAD_UNKNOWN if not text else text[:MAX_NAME_LENGTH]


def sendable(items: Iterable[str]) -> tuple[str, ...]:
    """Keep the strings a satellite could send as a choice (the predicate of :func:`payloads.parse_string`).

    Args:
        items: Options, modes, sources or activities.

    Returns:
        The strings that are printable and 1 to 255 characters long, in order, without duplicates.
    """
    return tuple(dict.fromkeys(item for item in items if is_valid_string(item)))


def clean_text(text: str) -> str:
    """Make a foreign name safe for a payload: HTML entities decoded, printable characters only, trimmed, capped.

    Some integrations deliver HTML-escaped names (``65&quot; TV``); they are decoded once before cleaning.

    Args:
        text: The name.

    Returns:
        The cleaned name, possibly empty.
    """
    printable = "".join(char for char in html.unescape(text) if char.isprintable())
    return printable.strip()[:MAX_NAME_LENGTH]


def is_available(snapshot: EntitySnapshot | None) -> bool:
    """Tell whether a grant's entity is available on the main instance.

    Args:
        snapshot: The state, or None if the entity is absent.

    Returns:
        False if the entity is absent or ``unavailable``; ``unknown`` counts as available with an unknown state.
    """
    return snapshot is not None and snapshot.state != STATE_UNAVAILABLE


def known_state(snapshot: EntitySnapshot) -> str | None:
    """Return the state string unless it is ``unknown``.

    Args:
        snapshot: An available entity's state.

    Returns:
        The state, or None for ``unknown``.
    """
    return None if snapshot.state == STATE_UNKNOWN else snapshot.state


def availability_payload(snapshot: EntitySnapshot | None) -> str:
    """Build the payload of the per-grant availability topic.

    Args:
        snapshot: The state, or None if the entity is absent.

    Returns:
        ``online`` or ``offline``.
    """
    return PAYLOAD_ONLINE if is_available(snapshot) else PAYLOAD_OFFLINE


def display_name(plan: GrantPlan, snapshot: EntitySnapshot | None) -> str:
    """Choose the entity name: the grant's name, else the friendly name, else the entity id.

    Args:
        plan: The grant plan.
        snapshot: The state, if present.

    Returns:
        The name.
    """
    candidates: list[str | None] = [plan.grant.name]
    candidates.append(None if snapshot is None else snapshot.friendly_name)
    candidates.append(plan.main_entity_id)
    candidates.append(plan.grant_id)
    for candidate in candidates:
        if candidate is not None and clean_text(candidate):
            return clean_text(candidate)
    return plan.grant_id


def area_of(plan: GrantPlan) -> AreaRef | None:
    """Find the usable area of the plan's main entity.

    Args:
        plan: The grant plan.

    Returns:
        The area, or None for a free button, an entity without area or an area whose cleaned name is empty.
    """
    entity_id = plan.main_entity_id
    area = None if entity_id is None else plan.context.entity_areas.get(entity_id)
    return area if area is not None and clean_text(area.name) else None


def device_name(plan: GrantPlan) -> str:
    """Choose the device name: the grant's ``device``, else the area name, else ``Bridge <satellite>``.

    The area name is used as it is (no prefix), so that an entity reads ``<Area> <name>`` in the satellite. The
    identifier (see :func:`device_block`) carries the satellite and the area id, so equal names cannot merge devices.

    Args:
        plan: The grant plan.

    Returns:
        The device name.
    """
    chosen = clean_text(plan.grant.device) if plan.grant.device is not None else ""
    if chosen:
        return chosen
    area = area_of(plan)
    return clean_text(area.name) if area is not None else f"Bridge {plan.context.satellite}"


def device_block(plan: GrantPlan) -> JsonValue:
    """Build the ``device`` block.

    Without an explicit ``device`` in the grant, an entity with an area goes on the device of that area
    (``hasplitbridge_<satellite>_area_<area_id>``, ``suggested_area`` is the area name). An explicit ``device`` keeps
    the name-derived identifier and gets no ``suggested_area``: the grant may bundle entities of several areas.

    Args:
        plan: The grant plan.

    Returns:
        ``{identifiers, manufacturer, name}``, plus ``suggested_area`` for an area device.
    """
    name = device_name(plan)
    area = area_of(plan)
    if plan.grant.device is None or not clean_text(plan.grant.device):
        if area is not None:
            identifier = f"{ORIGIN_NAME}_{plan.context.satellite}_area_{area.area_id}"
            return {
                "identifiers": (identifier,),
                "manufacturer": ORIGIN_NAME,
                "name": name,
                "suggested_area": clean_text(area.name),
            }
    identifier = f"{ORIGIN_NAME}_{plan.context.satellite}_{slug(name)}"
    return {"identifiers": (identifier,), "manufacturer": ORIGIN_NAME, "name": name}


def base_config(plan: GrantPlan, entity: SatelliteEntity, snapshot: EntitySnapshot | None) -> Config:
    """Build the part of a discovery payload that every platform has.

    The availability is a list of two topics with ``availability_mode: all``: the bridge status (last will) and the
    per-grant availability. A free button has only the bridge status.

    Args:
        plan: The grant plan.
        entity: The satellite entity.
        snapshot: The state of the main entity, if present.

    Returns:
        A new dict with ``name``, ``unique_id``, ``default_entity_id``, ``device``, ``origin``, ``availability`` and
        ``availability_mode``.
    """
    availability: list[JsonValue] = [{"topic": plan.context.root.bridge_status}]
    if plan.main_entity_id is not None:
        availability.append({"topic": plan.state_topic(StateChannel.availability)})
    return {
        "name": display_name(plan, snapshot),
        "unique_id": entity.unique_id,
        "default_entity_id": entity.default_entity_id,
        "device": device_block(plan),
        "origin": {"name": ORIGIN_NAME, "sw_version": plan.context.bridge_version},
        "availability": tuple(availability),
        "availability_mode": "all",
    }
