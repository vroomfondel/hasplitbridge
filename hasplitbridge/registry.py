"""Registry models of the main instance and the guard classification over entities (pure: no I/O).

The WebSocket API of the main instance delivers the entity, device, area and label registries as lists of loose
objects. The adapter validates each entry once into the frozen models of this module; everything downstream (the
runner, ``check``, ``suggest``) works on these models only.

Labels: the registries of entities and devices reference labels by their label id, while the configuration names the
guarded label by name. A label counts as present if its id OR its name equals the configured text. Matching more
loosely only ever classifies MORE entities as guarded, so this can only tighten (FR-21).
"""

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


class EntityRegistryItem(BaseModel):
    """One entry of the entity registry (only what the bridge needs).

    Attributes:
        entity_id: Entity id ``domain.object_id``.
        device_id: Id of the device the entity belongs to, if any.
        area_id: Area of the entity itself, if any.
        labels: Ids of the labels on the entity.
    """

    model_config = ConfigDict(frozen=True, extra="ignore")

    entity_id: str
    device_id: str | None = None
    area_id: str | None = None
    labels: frozenset[str] = Field(default_factory=frozenset)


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


class MainInstanceData(BaseModel):
    """Everything read from the main instance in one pass.

    Attributes:
        states: The state of every entity (malformed states are already dropped by the adapter).
        registries: The registries.
        temperature_unit: Temperature unit of the main instance.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    states: tuple[EntitySnapshot, ...]
    registries: Registries
    temperature_unit: TemperatureUnit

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
            Guard classification by entity id for every entity of a supported domain.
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

    Entities of a domain the bridge does not support are left out: they cannot be granted. An entity without a
    snapshot is classified from its labels alone.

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
        if domain is None:
            continue
        item = items.get(entity_id)
        device = devices.get(item.device_id) if item is not None and item.device_id is not None else None
        snapshot = snapshots.get(entity_id)
        result[entity_id] = classify_guard(
            domain,
            None if snapshot is None else snapshot.device_class,
            matching(item.labels) if item is not None else frozenset(),
            matching(device.labels) if device is not None else frozenset(),
            guarded_label,
        )
    return MappingProxyType(result)
