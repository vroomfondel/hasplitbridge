"""Tests of the conversion from the I/O layer's main-instance data to the view of ``check`` and ``suggest``."""

from hasplitbridge.hamodel import TemperatureUnit
from hasplitbridge.instance_view import view_from_data
from hasplitbridge.policy import GuardReason
from hasplitbridge.registry import AreaRegistryItem
from hasplitbridge.registry import DeviceRegistryItem
from hasplitbridge.registry import EntityRegistryItem
from hasplitbridge.registry import LabelRegistryItem
from hasplitbridge.registry import MainInstanceData
from hasplitbridge.registry import Registries
from tests.mapping_fixtures import snap


def test_view_from_data_carries_states_guards_and_areas() -> None:
    data = MainInstanceData(
        states=(snap("lock.example_door", "locked"), snap("switch.example_relay", "off")),
        registries=Registries(
            entities=(
                EntityRegistryItem(entity_id="lock.example_door", area_id="area_1"),
                EntityRegistryItem(entity_id="switch.example_relay", device_id="dev_1"),
            ),
            devices=(DeviceRegistryItem(id="dev_1", area_id="area_1", labels=frozenset({"label_1"})),),
            areas=(AreaRegistryItem(area_id="area_1", name="Example Room"),),
            labels=(LabelRegistryItem(label_id="label_1", name="example_guarded"),),
        ),
        temperature_unit=TemperatureUnit.celsius,
    )
    view = view_from_data(data, "example_guarded")
    assert set(view.snapshots) == {"lock.example_door", "switch.example_relay"}
    assert view.guards["lock.example_door"] is GuardReason.lock_domain
    assert view.guards["switch.example_relay"] is GuardReason.label_on_device
    assert view.entity_areas == {"lock.example_door": "area_1", "switch.example_relay": "area_1"}
    assert view.area_names == {"area_1": "Example Room"}
    assert view_from_data(data, None).guards["switch.example_relay"] is None


def test_view_reports_an_unknown_guarded_label_and_registry_device_classes() -> None:
    data = MainInstanceData(
        states=(snap("cover.example_gate", "closed"),),
        registries=Registries(
            entities=(EntityRegistryItem(entity_id="cover.example_gate", original_device_class="gate"),),
            labels=(LabelRegistryItem(label_id="label_1", name="Example Guarded"),),
        ),
        temperature_unit=TemperatureUnit.celsius,
    )
    assert view_from_data(data, "example guarded ").guarded_label_known
    assert view_from_data(data, None).guarded_label_known
    assert not view_from_data(data, "example_gaurded").guarded_label_known
    view = view_from_data(data, None)
    assert view.device_classes == {"cover.example_gate": frozenset({"gate"})}
    assert view.guards["cover.example_gate"] is GuardReason.cover_device_class
