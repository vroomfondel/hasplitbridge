"""Registry models of the main instance and the guard classification over entities (pure: no I/O).

The WebSocket API of the main instance delivers the entity, device, area and label registries as lists of loose
objects. The adapter validates each entry once into the frozen models of this module; everything downstream (the
runner, ``check``, ``suggest``) works on these models only.

Labels: the registries of entities and devices reference labels by their label id, while the configuration names the
guarded label by name. A label counts as present if its id OR its name equals the configured text, ignoring case and
surrounding whitespace. Matching more loosely only ever classifies MORE entities as guarded, so this can only tighten
(FR-21). :meth:`Registries.has_label` tells whether the configured text matches any label of the instance at all.

Cover device class: the state attribute, the entity registry ``device_class`` and ``original_device_class`` all count;
a cover with none of them is not guarded (``check`` reports it as ``cover_class_unknown``).
"""

import re
from collections.abc import Iterable
from collections.abc import Mapping
from types import MappingProxyType

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field

from hasplitbridge.grants import Domain
from hasplitbridge.hamodel import EntitySnapshot
from hasplitbridge.hamodel import TemperatureUnit
from hasplitbridge.policy import GuardReason
from hasplitbridge.policy import classify_guard
from hasplitbridge.policy import label_matches

MAX_AREA_ID_LENGTH = 100
"""Longest area id that is used in a satellite device identifier; an area with a longer id is treated as unknown."""

_AREA_ID = re.compile(r"[a-z0-9_]+")


class EntityRegistryItem(BaseModel):
    """One entry of the entity registry (only what the bridge needs).

    Attributes:
        entity_id: Entity id ``domain.object_id``.
        device_id: Id of the device the entity belongs to, if any.
        area_id: Area of the entity itself, if any.
        labels: Ids of the labels on the entity.
        device_class: Device class set by the user in the entity registry, if the list payload carries it.
        original_device_class: Device class given by the integration, if the list payload carries it.
    """

    model_config = ConfigDict(frozen=True, extra="ignore")

    entity_id: str
    device_id: str | None = None
    area_id: str | None = None
    labels: frozenset[str] = Field(default_factory=frozenset)
    device_class: str | None = None
    original_device_class: str | None = None

    @property
    def device_classes(self) -> frozenset[str]:
        """The device classes the registry knows for the entity.

        Returns:
            Zero, one or two classes.
        """
        return frozenset(item for item in (self.device_class, self.original_device_class) if item is not None)


class DeviceRegistryItem(BaseModel):
    """One entry of the device registry (only what the bridge needs).

    Attributes:
        id: Device id.
        area_id: Area of the device, if any.
        labels: Ids of the labels on the device.
    """

    model_config = ConfigDict(frozen=True, extra="ignore")

    id: str
    area_id: str | None = None
    labels: frozenset[str] = Field(default_factory=frozenset)


class AreaRegistryItem(BaseModel):
    """One entry of the area registry.

    Attributes:
        area_id: Area id.
        name: Display name of the area.
    """

    model_config = ConfigDict(frozen=True, extra="ignore")

    area_id: str
    name: str


class AreaRef(BaseModel):
    """The area of an entity as the mapping needs it: a stable id and the display name.

    Attributes:
        area_id: Area id of the main instance (``[a-z0-9_]``, at most :data:`MAX_AREA_ID_LENGTH` characters).
        name: Display name of the area as registered.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    area_id: str
    name: str


class LabelRegistryItem(BaseModel):
    """One entry of the label registry.

    Attributes:
        label_id: Label id.
        name: Display name of the label.
    """

    model_config = ConfigDict(frozen=True, extra="ignore")

    label_id: str
    name: str


class Registries(BaseModel):
    """The four registries of the main instance.

    Attributes:
        entities: Entity registry entries.
        devices: Device registry entries.
        areas: Area registry entries.
        labels: Label registry entries.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    entities: tuple[EntityRegistryItem, ...] = ()
    devices: tuple[DeviceRegistryItem, ...] = ()
    areas: tuple[AreaRegistryItem, ...] = ()
    labels: tuple[LabelRegistryItem, ...] = ()

    def label_names(self) -> Mapping[str, str]:
        """Map label ids to label names.

        Returns:
            Read-only mapping ``label_id -> name``.
        """
        return MappingProxyType({label.label_id: label.name for label in self.labels})

    def has_label(self, configured: str) -> bool:
        """Tell whether a configured label text matches any label of the instance (id or name, see module docs).

        Args:
            configured: The configured ``guarded_label``.

        Returns:
            True if a label id or name equals it ignoring case and surrounding whitespace.
        """
        return any(label_matches(configured, text) for label in self.labels for text in (label.label_id, label.name))

    def area_names(self) -> Mapping[str, str]:
        """Map area ids to area names.

        Returns:
            Read-only mapping ``area_id -> name``.
        """
        return MappingProxyType({area.area_id: area.name for area in self.areas})

    def entity_areas(self) -> Mapping[str, str | None]:
        """Map entity ids to their area id: the entity's own area, else the area of its device.

        Returns:
            Read-only mapping; None means no area. Entities not in the registry are absent.
        """
        device_areas = {device.id: device.area_id for device in self.devices}
        return MappingProxyType(
            {
                item.entity_id: item.area_id
                if item.area_id is not None
                else (device_areas.get(item.device_id) if item.device_id is not None else None)
                for item in self.entities
            }
        )

    def area_refs(self, entity_ids: Iterable[str]) -> Mapping[str, AreaRef]:
        """Resolve the area of entities for the satellite devices (entity area, else device area).

        An entity without area, with an area id that is not in the area registry, or whose id is not
        ``[a-z0-9_]{1,MAX_AREA_ID_LENGTH}`` is left out, so it stays on the default device.

        Args:
            entity_ids: The entities to resolve.

        Returns:
            Read-only mapping ``entity_id -> AreaRef`` of the entities that have a usable area.
        """
        names = self.area_names()
        areas = self.entity_areas()
        result: dict[str, AreaRef] = {}
        for entity_id in entity_ids:
            area_id = areas.get(entity_id)
            name = names.get(area_id) if area_id is not None else None
            if area_id is None or name is None or len(area_id) > MAX_AREA_ID_LENGTH or not _AREA_ID.fullmatch(area_id):
                continue
            result[entity_id] = AreaRef(area_id=area_id, name=name)
        return MappingProxyType(result)


class MainInstanceData(BaseModel):
    """Everything read from the main instance in one pass.

    Attributes:
        states: The state of every entity (malformed states are already dropped by the adapter).
        registries: The registries.
        temperature_unit: Temperature unit of the main instance.
        running: Whether the main instance had finished starting when it was read; False means integrations may
            still be loading and entities can be missing.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    states: tuple[EntitySnapshot, ...]
    registries: Registries
    temperature_unit: TemperatureUnit
    running: bool = True

    def snapshots(self) -> Mapping[str, EntitySnapshot]:
        """Index the states by entity id.

        Returns:
            Read-only mapping ``entity_id -> snapshot``.
        """
        return MappingProxyType({state.entity_id: state for state in self.states})

    def guards(self, guarded_label: str | None) -> Mapping[str, GuardReason | None]:
        """Classify all entities of the instance (see :func:`classify_guards`).

        Args:
            guarded_label: The configured guarded label, or None.

        Returns:
            Guard classification by entity id for every entity.
        """
        snapshots = self.snapshots()
        return classify_guards(snapshots.keys(), snapshots, self.registries, guarded_label)


def _domain_of(entity_id: str) -> Domain | None:
    """Read the supported domain of an entity id.

    Args:
        entity_id: Entity id.

    Returns:
        The domain, or None for a domain the bridge does not support.
    """
    try:
        return Domain(entity_id.partition(".")[0])
    except ValueError:
        return None


def classify_guards(
    entity_ids: Iterable[str],
    snapshots: Mapping[str, EntitySnapshot],
    registries: Registries,
    guarded_label: str | None,
) -> Mapping[str, GuardReason | None]:
    """Classify entities as guarded (FR-20) using their labels, their device's labels and the cover device class.

    Entities of a domain the bridge does not support are classified by their labels alone (a free button may target
    them). An entity without a snapshot is classified from its labels alone.

    Args:
        entity_ids: The entities to classify.
        snapshots: States by entity id, for the cover device class.
        registries: The registries, for labels.
        guarded_label: The configured guarded label (id or name), or None.

    Returns:
        Read-only mapping from entity id to the reason, None if not guarded.
    """
    names = registries.label_names()
    devices = {device.id: device for device in registries.devices}
    items = {item.entity_id: item for item in registries.entities}

    def matching(label_ids: frozenset[str]) -> frozenset[str]:
        """Expand label ids to the set of their ids and names.

        Args:
            label_ids: Label ids from a registry entry.

        Returns:
            Ids and names together.
        """
        return frozenset(label_ids | {names[label_id] for label_id in label_ids if label_id in names})

    result: dict[str, GuardReason | None] = {}
    for entity_id in entity_ids:
        domain = _domain_of(entity_id)
        item = items.get(entity_id)
        device = devices.get(item.device_id) if item is not None and item.device_id is not None else None
        snapshot = snapshots.get(entity_id)
        result[entity_id] = classify_guard(
            domain,
            None if snapshot is None else snapshot.device_class,
            matching(item.labels) if item is not None else frozenset(),
            matching(device.labels) if device is not None else frozenset(),
            guarded_label,
            item.device_classes if item is not None else frozenset(),
        )
    return MappingProxyType(result)
