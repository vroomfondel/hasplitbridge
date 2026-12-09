"""What the read-only commands ``check`` and ``suggest`` need from the main instance (plain data, no I/O)."""

from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field

from hasplitbridge.hamodel import EntitySnapshot
from hasplitbridge.policy import GuardReason
from hasplitbridge.registry import MainInstanceData


class MainInstanceError(Exception):
    """The main instance cannot be read (connection, credentials or protocol problem).

    The message is shown to the operator on stderr; it must not contain credentials.
    """


@dataclass(frozen=True)
class MainInstanceView:
    """A read-only copy of the facts about the main instance.

    Attributes:
        snapshots: State of every entity by entity id.
        guards: Guard classification by entity id (``policy.classify_guard``); None or absent means not guarded.
        entity_areas: Area id by entity id, taken from the entity itself or else from its device; None or absent
            means no area.
        area_names: Area name by area id.
        guarded_label_known: False if a ``guarded_label`` is configured but matches no label id or name of the main
            instance (``check`` reports ``guarded_label_unknown``).
        device_classes: Device classes of the entity registry by entity id (only entities that have any).
    """

    snapshots: Mapping[str, EntitySnapshot]
    guards: Mapping[str, GuardReason | None]
    entity_areas: Mapping[str, str | None]
    area_names: Mapping[str, str]
    guarded_label_known: bool = True
    device_classes: Mapping[str, frozenset[str]] = field(default_factory=dict)


def view_from_data(data: MainInstanceData, guarded_label: str | None) -> MainInstanceView:
    """Build the view of the read-only commands from what the I/O layer read from the main instance.

    Args:
        data: States and registries of the main instance.
        guarded_label: The configured guarded label (``global.yaml``), or None.

    Returns:
        The view.
    """
    registries = data.registries
    return MainInstanceView(
        snapshots=data.snapshots(),
        guards=data.guards(guarded_label),
        entity_areas=registries.entity_areas(),
        area_names=registries.area_names(),
        guarded_label_known=guarded_label is None or registries.has_label(guarded_label),
        device_classes={item.entity_id: item.device_classes for item in registries.entities if item.device_classes},
    )
