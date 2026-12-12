"""Discovery and state builders of a tracker shown in a satellite (``person`` and ``device_tracker``) (pure).

A granted ``person`` or ``device_tracker`` of the main instance becomes an MQTT ``device_tracker`` in the satellite.
It has no ``state_topic``: the position goes to ``json_attributes_topic`` and the satellite derives ``home`` and every
other zone itself. The payload is, in this order of preference:

* the numeric fields of :data:`hasplitbridge.position.FIELDS` when latitude and longitude are valid;
* ``{"in_zones": ["zone.home"]}`` for the state ``home`` without coordinates (a tracker that only knows the network);
* ``{"in_zones": []}`` for the state ``not_home`` without coordinates;
* ``{}`` otherwise (``unknown``, or a zone of the main instance without coordinates), which changes nothing.

Only numbers and these two fixed zone lists leave the main instance; no zone name and no other attribute does.
A tracker is always display only.
"""

import json
from collections.abc import Mapping

from hasplitbridge.hamodel import EntitySnapshot
from hasplitbridge.mapping_common import Config
from hasplitbridge.mapping_common import base_config
from hasplitbridge.mapping_types import GrantPlan
from hasplitbridge.mapping_types import Message
from hasplitbridge.mapping_types import SatelliteEntity
from hasplitbridge.mapping_types import StateChannel
from hasplitbridge.position import FIELDS
from hasplitbridge.position import in_range
from hasplitbridge.position import is_number

STATE_HOME: str = "home"
"""State of a tracker that is in the home zone of the main instance."""

STATE_NOT_HOME: str = "not_home"
"""State of a tracker that is in no zone of the main instance."""

ZONE_HOME: str = "zone.home"
"""Entity id of the home zone, which every Home Assistant instance has."""


def tracker_discovery(plan: GrantPlan, entity: SatelliteEntity, snapshot: EntitySnapshot | None) -> Config:
    """Build the discovery payload of an MQTT device tracker.

    Args:
        plan: The grant plan.
        entity: The satellite entity.
        snapshot: The state, if present.

    Returns:
        The payload with ``json_attributes_topic`` and ``source_type: gps``, without a state topic.
    """
    config = base_config(plan, entity, snapshot)
    config["json_attributes_topic"] = plan.state_topic(StateChannel.location)
    config["source_type"] = "gps"
    return config


def _coordinates(snapshot: EntitySnapshot) -> dict[str, float] | None:
    """Read the valid position fields of a tracker.

    Args:
        snapshot: An available state.

    Returns:
        The fields as floats, or None if latitude or longitude is missing, not a number or out of range; an invalid
        optional field is left out.
    """
    position: dict[str, float] = {}
    for name, spec in FIELDS.items():
        value = snapshot.attributes.get(name)
        if isinstance(value, bool) or not isinstance(value, int | float) or not is_number(value):
            if spec.required:
                return None
            continue
        if not in_range(value, spec):
            if spec.required:
                return None
            continue
        position[name] = float(value)
    return position


def tracker_states(plan: GrantPlan, entity: SatelliteEntity, snapshot: EntitySnapshot) -> tuple[Message, ...]:
    """Build the position message of an MQTT device tracker.

    Args:
        plan: The grant plan.
        entity: The satellite entity.
        snapshot: An available state.

    Returns:
        One message on the ``location`` channel, see the module description for its payload.
    """
    del entity
    position = _coordinates(snapshot)
    payload: Mapping[str, float] | Mapping[str, tuple[str, ...]]
    if position is not None:
        payload = position
    elif snapshot.state == STATE_HOME:
        payload = {"in_zones": (ZONE_HOME,)}
    elif snapshot.state == STATE_NOT_HOME:
        payload = {"in_zones": ()}
    else:
        payload = {}
    text = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return (Message(topic=plan.state_topic(StateChannel.location), payload=text),)
