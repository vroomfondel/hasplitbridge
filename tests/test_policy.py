"""Tests for the pure policy functions (FR-3, FR-4, FR-5, FR-12, FR-20, FR-21, US-017)."""

import pytest

from hasplitbridge.grants import Action
from hasplitbridge.grants import Domain
from hasplitbridge.grants import EntityGrant
from hasplitbridge.grants import GlobalConfig
from hasplitbridge.grants import LimitKey
from hasplitbridge.grants import MediaPart
from hasplitbridge.grants import Mode
from hasplitbridge.policy import AllowList
from hasplitbridge.policy import GuardReason
from hasplitbridge.policy import absolute_bounds
from hasplitbridge.policy import classify_guard
from hasplitbridge.policy import effective_actions
from hasplitbridge.policy import effective_allow_list
from hasplitbridge.policy import effective_limit
from hasplitbridge.policy import effective_media_parts
from hasplitbridge.policy import effective_remote
from hasplitbridge.policy import is_display_only
from hasplitbridge.policy import label_matches

NONE = GlobalConfig()
"""A global configuration without blocks."""

NO_LABELS: frozenset[str] = frozenset()
"""No labels."""

LABEL = "example_guarded"
"""The invented guard label."""


def grant(entity: str, mode: Mode = Mode.control, **fields: object) -> EntityGrant:
    """Build an entity grant for a test.

    Args:
        entity: The entity id.
        mode: The mode.
        **fields: Further grant keys.

    Returns:
        The validated grant.
    """
    return EntityGrant.model_validate({"entity": entity, "mode": mode, **fields})


def test_guard_lock_domain() -> None:
    """The lock domain is guarded.

    Raises:
        AssertionError: If the classification is wrong.
    """
    assert classify_guard(Domain.lock, None, NO_LABELS, NO_LABELS, None) is GuardReason.lock_domain


@pytest.mark.parametrize("device_class", ["gate", "garage", "door"])
def test_guard_cover_device_class(device_class: str) -> None:
    """A cover with device class gate, garage or door is guarded.

    Args:
        device_class: The device class.

    Raises:
        AssertionError: If the classification is wrong.
    """
    assert classify_guard(Domain.cover, device_class, NO_LABELS, NO_LABELS, None) is GuardReason.cover_device_class


def test_guard_label_on_entity() -> None:
    """The label on the entity guards it, whatever its domain.

    Raises:
        AssertionError: If the classification is wrong.
    """
    result = classify_guard(Domain.switch, None, frozenset({LABEL}), NO_LABELS, LABEL)
    assert result is GuardReason.label_on_entity


def test_guard_label_on_device() -> None:
    """The label on the device guards the entity.

    Raises:
        AssertionError: If the classification is wrong.
    """
    result = classify_guard(Domain.switch, None, NO_LABELS, frozenset({LABEL}), LABEL)
    assert result is GuardReason.label_on_device


def test_guard_order_is_deterministic() -> None:
    """When several reasons apply the documented order decides.

    Raises:
        AssertionError: If the order is wrong.
    """
    both = frozenset({LABEL})
    assert classify_guard(Domain.lock, "door", both, both, LABEL) is GuardReason.lock_domain
    assert classify_guard(Domain.cover, "gate", both, both, LABEL) is GuardReason.cover_device_class
    assert classify_guard(Domain.light, None, both, both, LABEL) is GuardReason.label_on_entity


@pytest.mark.parametrize(
    ("domain", "device_class", "entity_labels", "device_labels", "label"),
    [
        (Domain.cover, "shutter", NO_LABELS, NO_LABELS, LABEL),
        (Domain.cover, None, NO_LABELS, NO_LABELS, LABEL),
        (Domain.switch, "gate", NO_LABELS, NO_LABELS, None),
        (Domain.switch, None, frozenset({"other"}), frozenset({"other"}), LABEL),
        (Domain.switch, None, frozenset({LABEL}), frozenset({LABEL}), None),
        (Domain.light, None, NO_LABELS, NO_LABELS, LABEL),
    ],
)
def test_guard_negative_cases(
    domain: Domain,
    device_class: str | None,
    entity_labels: frozenset[str],
    device_labels: frozenset[str],
    label: str | None,
) -> None:
    """Entities that match no rule are not guarded, and a label is ignored when none is configured.

    Args:
        domain: The domain.
        device_class: The device class.
        entity_labels: Entity labels.
        device_labels: Device labels.
        label: Configured label.

    Raises:
        AssertionError: If the entity is classified as guarded.
    """
    assert classify_guard(domain, device_class, entity_labels, device_labels, label) is None


def test_read_mode_has_no_actions() -> None:
    """Mode read yields no actions, even with a guard None.

    Raises:
        AssertionError: If actions are returned.
    """
    assert effective_actions(grant("light.example_ceiling", Mode.read), NONE, None) == frozenset()


def test_unguarded_switch_gets_defaults() -> None:
    """An unguarded switch without list gets its defaults.

    Raises:
        AssertionError: If the actions differ.
    """
    assert effective_actions(grant("switch.example_plug"), NONE, None) == {Action.turn_on, Action.turn_off}


def test_guarded_switch_without_list_is_display_only() -> None:
    """A guarded switch without list has no actions (FR-20).

    Raises:
        AssertionError: If actions are returned.
    """
    item = grant("switch.example_plug")
    for reason in (GuardReason.label_on_entity, GuardReason.label_on_device):
        assert effective_actions(item, NONE, reason) == frozenset()
        assert is_display_only(item, NONE, reason)


def test_guarded_switch_with_list_gets_exactly_the_list() -> None:
    """A guarded switch with a list gets exactly the listed actions.

    Raises:
        AssertionError: If the actions differ.
    """
    item = grant("switch.example_plug", actions=["turn_on"])
    assert effective_actions(item, NONE, GuardReason.label_on_entity) == {Action.turn_on}
    assert effective_actions(item, NONE, None) == {Action.turn_on}


def test_lock_without_list_is_display_only() -> None:
    """A lock without list has no actions.

    Raises:
        AssertionError: If actions are returned.
    """
    item = grant("lock.example_door")
    assert effective_actions(item, NONE, None) == frozenset()
    assert effective_actions(item, NONE, GuardReason.lock_domain) == frozenset()


def test_lock_with_list_gets_only_that() -> None:
    """A lock with [lock] gets only lock.

    Raises:
        AssertionError: If the actions differ.
    """
    item = grant("lock.example_door", actions=["lock"])
    assert effective_actions(item, NONE, GuardReason.lock_domain) == {Action.lock}


def test_label_set_later_flips_the_result() -> None:
    """The same grant loses its default actions once the label is seen (FR-21), and never gains any.

    Raises:
        AssertionError: If the result does not flip.
    """
    item = grant("switch.example_plug")
    before = effective_actions(item, NONE, None)
    after = effective_actions(item, NONE, GuardReason.label_on_entity)
    assert before == {Action.turn_on, Action.turn_off}
    assert after == frozenset()
    assert after <= before


def test_guard_never_adds_actions() -> None:
    """Whatever the guard, the effective actions are a subset of what the file allows.

    Raises:
        AssertionError: If an action appears that is not allowed.
    """
    item = grant("light.example_ceiling", actions=["brightness"])
    for reason in (None, *GuardReason):
        assert effective_actions(item, NONE, reason) <= item.allowed_actions


def test_blocked_default_actions_vanish_silently() -> None:
    """A default action whose service is blocked is absent, without error.

    Raises:
        AssertionError: If the action remains.
    """
    config = GlobalConfig(blocked_services=frozenset({"light.turn_off"}))
    assert effective_actions(grant("light.example_ceiling"), config, None) == {Action.turn_on}


def test_blocked_service_removes_all_actions_sharing_it() -> None:
    """Blocking light.turn_on removes turn_on, brightness, color and color_temp.

    Raises:
        AssertionError: If an action remains.
    """
    config = GlobalConfig(blocked_services=frozenset({"light.turn_on"}))
    item = grant("light.example_ceiling", actions=["turn_on", "brightness", "turn_off"])
    assert effective_actions(item, config, None) == {Action.turn_off}


def test_blocked_domain_removes_everything() -> None:
    """A blocked domain leaves no action.

    Raises:
        AssertionError: If an action remains.
    """
    config = GlobalConfig(blocked_domains=frozenset({"light"}))
    assert effective_actions(grant("light.example_ceiling"), config, None) == frozenset()
    assert effective_actions(grant("scene.example_evening"), config, None) == {Action.activate}


def test_defaults_of_other_domains() -> None:
    """Spot checks of the default sets (FR-4).

    Raises:
        AssertionError: If a default differs.
    """
    assert effective_actions(grant("cover.example_blind"), NONE, None) == {Action.open, Action.close, Action.stop}
    assert effective_actions(grant("climate.example_room"), NONE, None) == {Action.set_temperature}
    assert effective_actions(grant("script.example_run"), NONE, None) == {Action.start}
    assert effective_actions(grant("button.example_bell"), NONE, None) == {Action.press}
    assert effective_actions(grant("number.example_level"), NONE, None) == {Action.set_value}


def test_guarded_script_without_list_is_display_only() -> None:
    """Guarding also silences scripts, scenes and buttons without a list.

    Raises:
        AssertionError: If actions are returned.
    """
    for entity in ("script.example_run", "scene.example_evening", "button.example_bell", "number.example_level"):
        assert effective_actions(grant(entity), NONE, GuardReason.label_on_entity) == frozenset()


def test_empty_explicit_list_is_display_only() -> None:
    """Control mode with an empty list allows nothing.

    Raises:
        AssertionError: If actions are returned.
    """
    assert effective_actions(grant("light.example_ceiling", actions=[]), NONE, None) == frozenset()


def test_media_parts_explicit_and_not_removed_by_guard() -> None:
    """The parts list is explicit, so a guard does not remove parts.

    Raises:
        AssertionError: If the parts differ.
    """
    item = grant("media_player.example_tv", parts=["power", "title"])
    for reason in (None, GuardReason.label_on_entity):
        result = effective_media_parts(item, NONE, reason)
        assert result.controllable == {MediaPart.power}
        assert result.display == {MediaPart.title}


def test_media_parts_read_mode_defaults_to_state() -> None:
    """In read mode only display parts exist, defaulting to state.

    Raises:
        AssertionError: If the parts differ.
    """
    default = effective_media_parts(grant("media_player.example_tv", Mode.read), NONE, None)
    assert (default.controllable, default.display) == (frozenset(), frozenset({MediaPart.state}))
    titled = effective_media_parts(grant("media_player.example_tv", Mode.read, parts=["title"]), NONE, None)
    assert titled.display == {MediaPart.title}


def test_media_parts_blocked_service_drops_part() -> None:
    """A part whose service is blocked is dropped from the effective parts.

    Raises:
        AssertionError: If the part remains.
    """
    config = GlobalConfig(blocked_services=frozenset({"media_player.turn_off"}))
    item = grant("media_player.example_tv", parts=["power", "volume", "state"])
    result = effective_media_parts(item, config, None)
    assert result.controllable == {MediaPart.volume}
    assert result.display == {MediaPart.state}
    assert is_display_only(grant("media_player.example_tv", parts=["power"]), config, None)


def test_remote_effective_lists() -> None:
    """Remote lists are explicit and survive guarding; blocks and read mode empty them.

    Raises:
        AssertionError: If the lists differ.
    """
    item = grant("remote.example_hub", activities=["Watch TV"], buttons={"up": {"command": "UP"}})
    result = effective_remote(item, NONE, GuardReason.label_on_device)
    assert result.activities == ("Watch TV",)
    assert [button.key for button in result.buttons] == ["up"]
    blocked = GlobalConfig(blocked_services=frozenset({"remote.send_command"}))
    result = effective_remote(item, blocked, None)
    assert (result.activities, result.buttons) == (("Watch TV",), ())
    read = effective_remote(grant("remote.example_hub", Mode.read), NONE, None)
    assert (read.activities, read.buttons) == ((), ())
    assert is_display_only(grant("remote.example_hub"), NONE, None)
    assert not is_display_only(item, NONE, None)


def test_limits_and_allow_lists() -> None:
    """The grant's limit and allow-lists are returned, None when unrestricted.

    Raises:
        AssertionError: If a value differs.
    """
    item = grant("climate.example_room", actions=["set_temperature", "set_fan_mode"], limits={"temperature": [18, 23]})
    limit = effective_limit(item, LimitKey.temperature)
    assert limit is not None
    assert (limit.low, limit.high) == (18, 23)
    assert limit.contains(23)
    assert not limit.contains(23.5)
    assert effective_limit(item, LimitKey.value) is None
    assert effective_limit(grant("climate.example_room"), LimitKey.temperature) is None
    assert effective_allow_list(item, AllowList.fan_modes) is None
    modes = grant(
        "climate.example_room",
        actions=["set_fan_mode", "set_preset_mode"],
        fan_modes=["auto", "low"],
        preset_modes=["eco"],
    )
    assert effective_allow_list(modes, AllowList.fan_modes) == ("auto", "low")
    assert effective_allow_list(modes, AllowList.preset_modes) == ("eco",)
    select = grant("select.example_mode", options=["a", "b"])
    assert effective_allow_list(select, AllowList.options) == ("a", "b")
    media = grant("media_player.example_tv", parts=["source"], sources=["HDMI 1"])
    assert effective_allow_list(media, AllowList.sources) == ("HDMI 1",)
    remote = grant("remote.example_hub", activities=["Music"])
    assert effective_allow_list(remote, AllowList.activities) == ("Music",)


def test_absolute_bounds() -> None:
    """Absolute bounds come from the vocabulary table.

    Raises:
        AssertionError: If a bound differs.
    """
    brightness = absolute_bounds(Domain.light, LimitKey.brightness)
    assert brightness is not None
    assert (brightness.low, brightness.high) == (0, 255)
    assert absolute_bounds(Domain.climate, LimitKey.temperature) is None
    assert absolute_bounds(Domain.cover, LimitKey.temperature) is None


@pytest.mark.parametrize(
    ("configured", "label"),
    [
        ("gate opener", "Gate Opener"),
        ("Gate Opener", "gate opener"),
        ("  gate opener ", "Gate Opener"),
        ("GATE OPENER", " gate opener\t"),
        ("Straße", "STRASSE"),
    ],
)
def test_label_matching_ignores_case_and_surrounding_whitespace(configured: str, label: str) -> None:
    assert label_matches(configured, label)
    result = classify_guard(Domain.switch, None, frozenset({label}), NO_LABELS, configured)
    assert result is GuardReason.label_on_entity


@pytest.mark.parametrize("label", ["gate_opener", "Gate  Opener", "gate opene", "", "gateopener"])
def test_label_matching_does_not_equate_different_text(label: str) -> None:
    assert not label_matches("gate opener", label)
    assert classify_guard(Domain.switch, None, frozenset({label}), NO_LABELS, "gate opener") is None


def test_registry_device_classes_make_a_cover_a_gate() -> None:
    gate = frozenset({"Gate"})
    assert classify_guard(Domain.cover, None, NO_LABELS, NO_LABELS, None, gate) is GuardReason.cover_device_class
    assert classify_guard(Domain.cover, "blind", NO_LABELS, NO_LABELS, None, gate) is GuardReason.cover_device_class
    assert classify_guard(Domain.cover, None, NO_LABELS, NO_LABELS, None, frozenset({"blind"})) is None
    assert classify_guard(Domain.switch, None, NO_LABELS, NO_LABELS, None, gate) is None


def test_unsupported_domain_is_guarded_by_label_only() -> None:
    assert classify_guard(None, None, frozenset({LABEL}), NO_LABELS, LABEL) is GuardReason.label_on_entity
    assert classify_guard(None, "gate", NO_LABELS, NO_LABELS, LABEL) is None
