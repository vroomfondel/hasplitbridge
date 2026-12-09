"""Tests of the registry models and the guard classification."""

from hasplitbridge.policy import GuardReason
from hasplitbridge.registry import AreaRegistryItem
from hasplitbridge.registry import DeviceRegistryItem
from hasplitbridge.registry import EntityRegistryItem
from hasplitbridge.registry import LabelRegistryItem
from hasplitbridge.registry import Registries
from hasplitbridge.registry import classify_guards
from tests.runner_fakes import instance_data
from tests.runner_fakes import label_registries
from tests.runner_fakes import state

LABEL = "example_guarded"


def test_labels_on_the_entity_and_on_the_device_are_found_by_name() -> None:
    on_entity = classify_guards(["switch.example_relay"], {}, label_registries("switch.example_relay", LABEL), LABEL)
    on_device = classify_guards(
        ["switch.example_relay"], {}, label_registries("switch.example_relay", LABEL, on_device=True), LABEL
    )
    assert on_entity == {"switch.example_relay": GuardReason.label_on_entity}
    assert on_device == {"switch.example_relay": GuardReason.label_on_device}


def test_the_label_id_matches_too_which_can_only_tighten() -> None:
    registries = label_registries("switch.example_relay", "renamed_label")
    assert classify_guards(["switch.example_relay"], {}, registries, "label_renamed_label") == {
        "switch.example_relay": GuardReason.label_on_entity
    }


def test_no_configured_label_means_no_label_guard() -> None:
    registries = label_registries("switch.example_relay", LABEL)
    assert classify_guards(["switch.example_relay"], {}, registries, None) == {"switch.example_relay": None}


def test_lock_domain_and_cover_device_class_need_no_label() -> None:
    snapshots = {
        "cover.example_gate": state("cover.example_gate", "closed", device_class="gate"),
        "cover.example_blind": state("cover.example_blind", "closed", device_class="blind"),
    }
    result = classify_guards(
        ["lock.example_door", "cover.example_gate", "cover.example_blind"], snapshots, Registries(), None
    )
    assert result == {
        "lock.example_door": GuardReason.lock_domain,
        "cover.example_gate": GuardReason.cover_device_class,
        "cover.example_blind": None,
    }


def test_entities_of_unsupported_domains_are_classified_by_labels_alone() -> None:
    registries = label_registries("valve.example_main", LABEL)
    assert classify_guards(["weather.example_home"], {}, Registries(), LABEL) == {"weather.example_home": None}
    assert classify_guards(["valve.example_main"], {}, registries, LABEL) == {
        "valve.example_main": GuardReason.label_on_entity
    }


def test_main_instance_data_classifies_every_entity_it_knows() -> None:
    data = instance_data(
        state("switch.example_relay", "off"),
        state("lock.example_door", "locked"),
        registries=label_registries("switch.example_relay", LABEL),
    )
    assert data.guards(LABEL) == {
        "switch.example_relay": GuardReason.label_on_entity,
        "lock.example_door": GuardReason.lock_domain,
    }
    assert set(data.snapshots()) == {"switch.example_relay", "lock.example_door"}


def test_entity_areas_fall_back_to_the_device_area() -> None:
    registries = Registries(
        entities=(
            EntityRegistryItem(entity_id="light.example_a", device_id="d1"),
            EntityRegistryItem(entity_id="light.example_b", device_id="d1", area_id="area_two"),
            EntityRegistryItem(entity_id="light.example_c"),
        ),
        devices=(DeviceRegistryItem(id="d1", area_id="area_one"),),
        areas=(AreaRegistryItem(area_id="area_one", name="One"), AreaRegistryItem(area_id="area_two", name="Two")),
        labels=(LabelRegistryItem(label_id="l1", name="First"),),
    )
    assert registries.entity_areas() == {
        "light.example_a": "area_one",
        "light.example_b": "area_two",
        "light.example_c": None,
    }
    assert registries.area_names() == {"area_one": "One", "area_two": "Two"}
    assert registries.label_names() == {"l1": "First"}


def test_registry_entries_accept_the_raw_shape_with_unknown_keys() -> None:
    item = EntityRegistryItem.model_validate(
        {"entity_id": "light.example_a", "labels": ["l1"], "platform": "example", "unique_id": "x"}
    )
    assert item.labels == {"l1"}


def test_a_configured_label_in_another_case_still_guards() -> None:
    registries = label_registries("switch.example_relay", "Gate Opener")
    assert classify_guards(["switch.example_relay"], {}, registries, "  gate opener ") == {
        "switch.example_relay": GuardReason.label_on_entity
    }


def test_has_label_matches_id_or_name_loosely_and_reports_unknown_labels() -> None:
    registries = label_registries("switch.example_relay", "Gate Opener")
    assert registries.has_label("gate opener ")
    assert registries.has_label("LABEL_GATE OPENER")
    assert not registries.has_label("gate opner")
    assert not registries.has_label("gate opener 2")
    assert not Registries().has_label("example_guarded")


def test_registry_device_class_guards_a_cover_without_a_state() -> None:
    registries = Registries(
        entities=(
            EntityRegistryItem(entity_id="cover.example_gate", original_device_class="gate"),
            EntityRegistryItem(entity_id="cover.example_garage", device_class="Garage"),
            EntityRegistryItem(entity_id="cover.example_blind", original_device_class="blind"),
        )
    )
    result = classify_guards(
        ["cover.example_gate", "cover.example_garage", "cover.example_blind"], {}, registries, None
    )
    assert result == {
        "cover.example_gate": GuardReason.cover_device_class,
        "cover.example_garage": GuardReason.cover_device_class,
        "cover.example_blind": None,
    }


def test_registry_items_tolerate_missing_device_classes() -> None:
    item = EntityRegistryItem.model_validate({"entity_id": "cover.example_blind", "unknown_key": 1})
    assert item.device_classes == frozenset()
