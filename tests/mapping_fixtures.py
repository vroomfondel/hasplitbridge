"""Shared builders for the mapping and command tests (invented example data only)."""

from collections.abc import Mapping
from collections.abc import Sequence
from pathlib import Path

from hasplitbridge.grants import Broker
from hasplitbridge.grants import ButtonGrant
from hasplitbridge.grants import EntityGrant
from hasplitbridge.grants import GlobalConfig
from hasplitbridge.grants import Grant
from hasplitbridge.grants import Mode
from hasplitbridge.grants import SatelliteConfig
from hasplitbridge.hamodel import EntitySnapshot
from hasplitbridge.hamodel import TemperatureUnit
from hasplitbridge.mapping import SatellitePlan
from hasplitbridge.mapping import build_plan
from hasplitbridge.mapping_types import PlanContext
from hasplitbridge.policy import GuardReason
from hasplitbridge.registry import AreaRef
from hasplitbridge.topics import TopicRoot

type RawJson = str | int | float | bool | None | Sequence[RawJson] | Mapping[str, RawJson]
"""JSON-like test input as written in Python source (lists allowed; the models freeze them)."""

SATELLITE = "example"
"""The invented satellite name."""

ROOT = TopicRoot("sat", SATELLITE)
"""Topic root of the example satellite."""

VERSION = "0.0.1"
"""Bridge version used in the origin block."""


def context(
    global_config: GlobalConfig | None = None,
    unit: TemperatureUnit = TemperatureUnit.celsius,
    areas: Mapping[str, AreaRef] | None = None,
) -> PlanContext:
    """Build a plan context.

    Args:
        global_config: The global configuration, defaults to none.
        unit: The temperature unit of the main instance.
        areas: Area by main entity id, none by default.

    Returns:
        The context.
    """
    return PlanContext(
        satellite=SATELLITE,
        root=ROOT,
        global_config=global_config if global_config is not None else GlobalConfig(),
        temperature_unit=unit,
        bridge_version=VERSION,
        entity_areas=areas or {},
    )


def grant(entity: str, mode: Mode = Mode.control, /, **fields: RawJson) -> EntityGrant:
    """Build an entity grant.

    Args:
        entity: The entity id.
        mode: The mode.
        **fields: Further grant keys.

    Returns:
        The validated grant.
    """
    return EntityGrant.model_validate({"entity": entity, "mode": mode.value, **fields})


def button(key: str = "example_rest_action", **fields: RawJson) -> ButtonGrant:
    """Build a free-button grant.

    Args:
        key: The button key.
        **fields: Further keys; defaults give the service ``rest_command.example`` with ``{level: 2}``.

    Returns:
        The validated grant.
    """
    body: dict[str, RawJson] = {
        "button": key,
        "name": "Example",
        "service": "rest_command.example",
        "data": {"level": 2},
    }
    body.update(fields)
    return ButtonGrant.model_validate(body)


def plan_of(
    *grants: Grant,
    guards: Mapping[str, GuardReason | None] | None = None,
    global_config: GlobalConfig | None = None,
    unit: TemperatureUnit = TemperatureUnit.celsius,
    rate_limit: Mapping[str, RawJson] | None = None,
    areas: Mapping[str, AreaRef] | None = None,
) -> SatellitePlan:
    """Build the plan of a satellite file with the given grants.

    Args:
        *grants: The grants.
        guards: Guard classification per entity id.
        global_config: The global configuration.
        unit: The temperature unit.
        rate_limit: Optional satellite rate limit ``{count, seconds}``.
        areas: Area by main entity id.

    Returns:
        The plan.
    """
    config = SatelliteConfig.model_validate(
        {
            "path": Path("example.yaml"),
            "satellite": SATELLITE,
            "broker": Broker(host="broker.example.com", port=1883),
            "rate_limit": rate_limit,
            "grants": grants,
        }
    )
    return build_plan(config, context(global_config, unit, areas), guards if guards is not None else {})


def snap(entity_id: str, state: str, **attributes: RawJson) -> EntitySnapshot:
    """Build a state snapshot from a raw state object.

    Args:
        entity_id: The entity id.
        state: The state.
        **attributes: The attributes.

    Returns:
        The snapshot.
    """
    return EntitySnapshot.model_validate({"entity_id": entity_id, "state": state, "attributes": attributes})


def state_topic(grant_id: str, channel: str) -> str:
    """Build the expected state topic.

    Args:
        grant_id: The grant id.
        channel: The channel.

    Returns:
        The topic.
    """
    return f"sat/example/state/{grant_id}/{channel}"


def command_topic(grant_id: str, channel: str) -> str:
    """Build the expected command topic.

    Args:
        grant_id: The grant id.
        channel: The channel.

    Returns:
        The topic.
    """
    return f"sat/example/cmd/{grant_id}/{channel}"


def expected_base(
    grant_id: str, name: str, default_entity_id: str, device: str = "Bridge example", entity_availability: bool = True
) -> dict[str, RawJson]:
    """Build the keys every discovery payload has.

    Args:
        grant_id: The grant id.
        name: The expected entity name.
        default_entity_id: The expected ``default_entity_id``.
        device: The expected device name.
        entity_availability: Whether the per-grant availability topic is expected (not for a free button).

    Returns:
        The expected common part of the payload.
    """
    availability: list[RawJson] = [{"topic": "sat/example/bridge/status"}]
    if entity_availability:
        availability.append({"topic": state_topic(grant_id, "availability")})
    slug = "".join(char if char.isalnum() else "_" for char in device.lower())
    return {
        "name": name,
        "unique_id": f"hasplitbridge_example_{grant_id}",
        "default_entity_id": default_entity_id,
        "device": {"identifiers": [f"hasplitbridge_example_{slug}"], "manufacturer": "hasplitbridge", "name": device},
        "origin": {"name": "hasplitbridge", "sw_version": VERSION},
        "availability": availability,
        "availability_mode": "all",
    }
