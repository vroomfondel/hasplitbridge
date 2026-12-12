"""Mapping of a granted ``remote`` (a universal remote hub) to satellite entities (pure).

Home Assistant's MQTT integration has no ``remote`` platform, so one grant becomes ONE satellite device with these
entities (all names and identifiers are fixed here, the grant only decides which exist):

* ``select`` ``activity``: control mode and at least one listed activity.
* ``sensor`` ``current_activity``: every grant WITHOUT an activity select (display only).
* ``binary_sensor`` ``power``: always, so that a grant is never invisible and can show unavailability.
* ``button`` ``button_<key>``: one per listed button in control mode.

A read-mode grant, and a control grant that lists nothing, therefore yields the power binary sensor and the
current-activity sensor, both display only and without a command topic. The select already shows the running
activity, so the sensor is only created when there is no select.

The device: its name is the grant's ``device``, else the grant's ``name``, else the friendly name of the main entity,
else the entity id. Its identifier is derived from the grant id (``hasplitbridge_<satellite>_<grant_id>``) so that two
hubs with the same friendly name never merge. An explicit ``device`` in the grant is the operator's request to share a
device by name, so then the identifier is the same name-based one the other domains use.

Command channels: the activity select listens on ``set_activity``; each button listens on its own grant-defined channel
``button_<key>`` (see :class:`hasplitbridge.mapping_types.ButtonChannel`). The channels of one grant are a fixed set
derived from the grant file; nothing is created from a message.
"""

from dataclasses import dataclass

from hasplitbridge.grants import Action
from hasplitbridge.grants import Domain
from hasplitbridge.grants import EntityGrant
from hasplitbridge.grants import GlobalConfig
from hasplitbridge.grants import JsonValue
from hasplitbridge.hamodel import EntitySnapshot
from hasplitbridge.mapping_common import ORIGIN_NAME
from hasplitbridge.mapping_common import PAYLOAD_RESET
from hasplitbridge.mapping_common import Config
from hasplitbridge.mapping_common import area_of
from hasplitbridge.mapping_common import base_config
from hasplitbridge.mapping_common import clean_text
from hasplitbridge.mapping_common import slug
from hasplitbridge.mapping_common import text_payload
from hasplitbridge.mapping_types import ButtonChannel
from hasplitbridge.mapping_types import CommandChannel
from hasplitbridge.mapping_types import CommandRoute
from hasplitbridge.mapping_types import EntityKind
from hasplitbridge.mapping_types import GrantPlan
from hasplitbridge.mapping_types import Message
from hasplitbridge.mapping_types import PayloadKind
from hasplitbridge.mapping_types import PlanContext
from hasplitbridge.mapping_types import SatelliteEntity
from hasplitbridge.mapping_types import StateChannel
from hasplitbridge.payloads import is_valid_string
from hasplitbridge.policy import GuardReason
from hasplitbridge.policy import effective_remote

SUFFIX_ACTIVITY = "activity"
"""Suffix of the activity select."""

SUFFIX_CURRENT_ACTIVITY = "current_activity"
"""Suffix of the display sensor of the running activity."""

SUFFIX_POWER = "power"
"""Suffix of the on/off binary sensor."""

SUFFIX_BUTTON_PREFIX = "button_"
"""Prefix of the suffix of a button entity; the rest is the button key."""

NAME_ACTIVITY = "Activity"
"""Entity name of the activity select."""

NAME_CURRENT_ACTIVITY = "Current activity"
"""Entity name of the activity display sensor."""

NAME_POWER = "Power"
"""Entity name of the power binary sensor."""

PAYLOAD_ON = "ON"
"""Payload of a binary sensor that is on."""

PAYLOAD_OFF = "OFF"
"""Payload of a binary sensor that is off."""


@dataclass(frozen=True)
class RemoteSpec:
    """What :func:`remote_specs` decides about one satellite entity before identifiers are made.

    Attributes:
        kind: The entity kind.
        suffix: The identifier suffix.
        routes: The command routes, empty for a display entity.
    """

    kind: EntityKind
    suffix: str
    routes: tuple[CommandRoute, ...]


def is_sendable(text: str) -> bool:
    """Tell whether a satellite could ever send a string as a payload (printable, 1 to 255 characters).

    Args:
        text: An activity name from the grant file.

    Returns:
        True if the strict string parser would accept it (:func:`hasplitbridge.payloads.is_valid_string`).
    """
    return is_valid_string(text)


def offered_activities(grant: EntityGrant, global_config: GlobalConfig, guard: GuardReason | None) -> tuple[str, ...]:
    """List the activities the satellite is offered and the bridge accepts: the grant's list in the grant's order.

    The grant's list is authoritative. The ``activity_list`` attribute of the main entity is deliberately not used:
    a call for an activity the entity does not have fails harmlessly on the main instance, and the ``check`` command
    compares the lists. An entry that the satellite could never send (not printable, over-long) is dropped from both.

    Args:
        grant: The remote grant.
        global_config: The global configuration (blocked services).
        guard: The guard classification of the main entity.

    Returns:
        The activities, empty in read mode, if nothing is listed or if the service is blocked globally.
    """
    remote = effective_remote(grant, global_config, guard)
    return tuple(activity for activity in remote.activities if is_sendable(activity))


def button_label(key: str) -> str:
    """Derive a readable name from a button key (``volume_up`` becomes ``Volume up``).

    Args:
        key: The button key, ``[a-z0-9_]+``.

    Returns:
        The label; the key itself if nothing readable remains.
    """
    return " ".join(part for part in key.split("_") if part).capitalize() or key


def remote_specs(grant: EntityGrant, context: PlanContext, guard: GuardReason | None) -> tuple[RemoteSpec, ...]:
    """Decide which satellite entities a remote grant yields (see the module docstring).

    Args:
        grant: A grant of a ``remote`` entity.
        context: The satellite-wide context.
        guard: The guard classification of the main entity.

    Returns:
        The entity specs in discovery order: activity select or activity sensor, the buttons in grant order, power.

    Raises:
        ValueError: If the grant is not a remote grant or two buttons share a key.
    """
    if grant.domain is not Domain.remote:
        raise ValueError("not a remote grant")
    specs: list[RemoteSpec] = []
    if offered_activities(grant, context.global_config, guard):
        select_route = CommandRoute(
            channel=CommandChannel.set_activity,
            kind=PayloadKind.remote_activity,
            actions=frozenset({Action.select_option}),
        )
        specs.append(RemoteSpec(EntityKind.remote_activity_select, SUFFIX_ACTIVITY, (select_route,)))
    else:
        specs.append(RemoteSpec(EntityKind.remote_activity_sensor, SUFFIX_CURRENT_ACTIVITY, ()))
    buttons = effective_remote(grant, context.global_config, guard).buttons
    if len({button.key for button in buttons}) != len(buttons):
        raise ValueError("two remote buttons share a key")
    for button in buttons:
        route = CommandRoute(
            channel=ButtonChannel(key=button.key),
            kind=PayloadKind.remote_button,
            actions=frozenset({Action.press}),
        )
        specs.append(RemoteSpec(EntityKind.remote_button, f"{SUFFIX_BUTTON_PREFIX}{button.key}", (route,)))
    specs.append(RemoteSpec(EntityKind.remote_power_binary_sensor, SUFFIX_POWER, ()))
    return tuple(specs)


def _device_name(grant: EntityGrant, snapshot: EntitySnapshot | None) -> str:
    """Choose the device name: ``device``, else ``name``, else the friendly name, else the entity id.

    Args:
        grant: The remote grant.
        snapshot: The state, if present.

    Returns:
        The cleaned name.
    """
    candidates = (grant.device, grant.name, None if snapshot is None else snapshot.friendly_name, grant.entity)
    for candidate in candidates:
        if candidate is not None and clean_text(candidate):
            return clean_text(candidate)
    return grant.grant_id


def remote_device_block(plan: GrantPlan, snapshot: EntitySnapshot | None) -> JsonValue:
    """Build the ``device`` block shared by every entity of one remote grant.

    Args:
        plan: The grant plan of a remote grant.
        snapshot: The state, if present.

    Returns:
        ``{identifiers, manufacturer, name}``, plus ``suggested_area`` if the remote has an area; the identifier
        derives from the grant id unless the grant names a ``device`` explicitly.

    Raises:
        TypeError: If the plan belongs to a free button (a programming error).
    """
    grant = plan.entity_grant
    if grant is None:
        raise TypeError("free button has no remote device")
    name = _device_name(grant, snapshot)
    tail = slug(name) if grant.device is not None and clean_text(grant.device) else grant.grant_id
    identifier = f"{ORIGIN_NAME}_{plan.context.satellite}_{tail}"
    block: dict[str, JsonValue] = {"identifiers": (identifier,), "manufacturer": ORIGIN_NAME, "name": name}
    area = area_of(plan)
    if area is not None:
        block["suggested_area"] = clean_text(area.name)
    return block


def _config(plan: GrantPlan, entity: SatelliteEntity, snapshot: EntitySnapshot | None, name: str) -> Config:
    """Build the common payload with the remote's own name and device.

    Args:
        plan: The grant plan.
        entity: The satellite entity.
        snapshot: The state, if present.
        name: The entity name.

    Returns:
        A new dict.
    """
    config = base_config(plan, entity, snapshot)
    config["name"] = name
    config["device"] = remote_device_block(plan, snapshot)
    return config


def _offered(plan: GrantPlan) -> tuple[str, ...]:
    """List the offered activities of a plan.

    Args:
        plan: The grant plan of a remote grant.

    Returns:
        The activities.
    """
    grant = plan.entity_grant
    return () if grant is None else offered_activities(grant, plan.context.global_config, plan.guard)


def remote_activity_discovery(plan: GrantPlan, entity: SatelliteEntity, snapshot: EntitySnapshot | None) -> Config:
    """Build the discovery payload of the activity select: ``options`` is exactly the grant's list.

    Args:
        plan: The grant plan.
        entity: The satellite entity.
        snapshot: The state, if present.

    Returns:
        The payload.
    """
    config = _config(plan, entity, snapshot, NAME_ACTIVITY)
    config["state_topic"] = plan.state_topic(StateChannel.remote_activity)
    config["options"] = _offered(plan)
    config["command_topic"] = plan.command_topic(CommandChannel.set_activity)
    return config


def remote_activity_states(plan: GrantPlan, entity: SatelliteEntity, snapshot: EntitySnapshot) -> tuple[Message, ...]:
    """Build the state of the activity select.

    Args:
        plan: The grant plan.
        entity: The satellite entity.
        snapshot: An available state.

    Returns:
        The ``current_activity`` attribute if it is one of the offered options, else the reset payload.
    """
    del entity
    activity = snapshot.current_activity
    payload = activity if activity is not None and activity in _offered(plan) else PAYLOAD_RESET
    return (Message(topic=plan.state_topic(StateChannel.remote_activity), payload=payload),)


def remote_activity_sensor_discovery(
    plan: GrantPlan, entity: SatelliteEntity, snapshot: EntitySnapshot | None
) -> Config:
    """Build the discovery payload of the display sensor of the running activity.

    Args:
        plan: The grant plan.
        entity: The satellite entity.
        snapshot: The state, if present.

    Returns:
        The payload; there is no command topic.
    """
    config = _config(plan, entity, snapshot, NAME_CURRENT_ACTIVITY)
    config["state_topic"] = plan.state_topic(StateChannel.remote_activity)
    return config


def remote_activity_sensor_states(
    plan: GrantPlan, entity: SatelliteEntity, snapshot: EntitySnapshot
) -> tuple[Message, ...]:
    """Build the state of the display sensor of the running activity.

    Args:
        plan: The grant plan.
        entity: The satellite entity.
        snapshot: An available state.

    Returns:
        The ``current_activity`` attribute as printable text of at most 255 characters, or the placeholder (a text
        sensor: ``None`` would be shown as text).
    """
    del entity
    text = None if snapshot.current_activity is None else clean_text(snapshot.current_activity)
    return (Message(topic=plan.state_topic(StateChannel.remote_activity), payload=text_payload(text)),)


def remote_power_discovery(plan: GrantPlan, entity: SatelliteEntity, snapshot: EntitySnapshot | None) -> Config:
    """Build the discovery payload of the power binary sensor.

    Args:
        plan: The grant plan.
        entity: The satellite entity.
        snapshot: The state, if present.

    Returns:
        The payload; there is no command topic (the bridge offers no switching off, see the requirements).
    """
    config = _config(plan, entity, snapshot, NAME_POWER)
    config["state_topic"] = plan.state_topic(StateChannel.remote_power)
    config["device_class"] = "power"
    return config


def remote_power_states(plan: GrantPlan, entity: SatelliteEntity, snapshot: EntitySnapshot) -> tuple[Message, ...]:
    """Build the state of the power binary sensor.

    Args:
        plan: The grant plan.
        entity: The satellite entity.
        snapshot: An available state.

    Returns:
        ``ON`` for ``on``, ``OFF`` for ``off``, else the reset payload.
    """
    del entity
    payload = {"on": PAYLOAD_ON, "off": PAYLOAD_OFF}.get(snapshot.state, PAYLOAD_RESET)
    return (Message(topic=plan.state_topic(StateChannel.remote_power), payload=payload),)


def remote_button_discovery(plan: GrantPlan, entity: SatelliteEntity, snapshot: EntitySnapshot | None) -> Config:
    """Build the discovery payload of one button.

    Args:
        plan: The grant plan.
        entity: The button entity; its suffix is ``button_<key>`` and its only route has the button's channel.
        snapshot: The state, if present.

    Returns:
        The payload; there is no state topic.
    """
    suffix = entity.suffix or ""
    key = suffix.removeprefix(SUFFIX_BUTTON_PREFIX)
    config = _config(plan, entity, snapshot, button_label(key))
    for route in entity.routes:
        config["command_topic"] = plan.command_topic(route.channel)
    return config
