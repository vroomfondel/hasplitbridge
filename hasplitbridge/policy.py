"""Pure policy functions: guard classification and effective rights of a grant (FR-3, FR-4, FR-5, FR-12, FR-20, FR-21).

Every function takes plain typed inputs and has no side effects, so discovery mapping, command validation, the
``check`` command and the runtime reaction "label newly set" can all call it. The label only tightens: nothing here
ever adds an action that the grant file and the domain defaults do not give.
"""

from enum import StrEnum

from pydantic import BaseModel
from pydantic import ConfigDict

from hasplitbridge.grants import ACTION_SERVICES
from hasplitbridge.grants import CONTROL_PARTS
from hasplitbridge.grants import DEFAULT_ACTIONS
from hasplitbridge.grants import DISPLAY_PARTS
from hasplitbridge.grants import GUARDED_COVER_CLASSES
from hasplitbridge.grants import LIMIT_SPECS
from hasplitbridge.grants import PART_SERVICES
from hasplitbridge.grants import REMOTE_ACTIVITY_SERVICE
from hasplitbridge.grants import REMOTE_BUTTON_SERVICE
from hasplitbridge.grants import Action
from hasplitbridge.grants import Domain
from hasplitbridge.grants import EntityGrant
from hasplitbridge.grants import GlobalConfig
from hasplitbridge.grants import LimitKey
from hasplitbridge.grants import MediaPart
from hasplitbridge.grants import Mode
from hasplitbridge.grants import NumericRange
from hasplitbridge.grants import RemoteButton


class GuardReason(StrEnum):
    """Why an entity is classified as guarded (a lock or gate)."""

    lock_domain = "lock_domain"
    cover_device_class = "cover_device_class"
    label_on_entity = "label_on_entity"
    label_on_device = "label_on_device"


class AllowList(StrEnum):
    """Allow-lists a grant can carry."""

    options = "options"
    fan_modes = "fan_modes"
    preset_modes = "preset_modes"
    sources = "sources"
    activities = "activities"


class EffectiveMediaParts(BaseModel):
    """The parts of a media player that actually exist in the satellite.

    Attributes:
        controllable: Parts that call a service.
        display: Parts that only display (``title``, ``state``).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    controllable: frozenset[MediaPart]
    display: frozenset[MediaPart]


class EffectiveRemote(BaseModel):
    """The activities and buttons of a remote that actually exist in the satellite.

    Attributes:
        activities: Allowed activities in file order.
        buttons: Allowed buttons in file order.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    activities: tuple[str, ...]
    buttons: tuple[RemoteButton, ...]


def normalize_label(text: str) -> str:
    """Normalize a label id, label name or configured label for comparison.

    Args:
        text: The text.

    Returns:
        The text without surrounding whitespace, case-folded.
    """
    return text.strip().casefold()


def label_matches(configured: str, candidate: str) -> bool:
    """Tell whether a label id or name is the configured guarded label.

    The comparison ignores case and surrounding whitespace. A looser match can only classify MORE entities as guarded,
    which only tightens (FR-21).

    Args:
        configured: The configured ``guarded_label``.
        candidate: A label id or label name of the main instance.

    Returns:
        True if both are equal after normalization.
    """
    return normalize_label(configured) == normalize_label(candidate)


def classify_guard(
    domain: Domain | None,
    device_class: str | None,
    entity_labels: frozenset[str],
    device_labels: frozenset[str],
    guarded_label: str | None,
    registry_device_classes: frozenset[str] = frozenset(),
) -> GuardReason | None:
    """Classify an entity as guarded (FR-20).

    When several reasons apply the first of this order is returned: ``lock_domain``, ``cover_device_class``,
    ``label_on_entity``, ``label_on_device``. A cover is a gate if ANY known device class (state attribute, entity
    registry ``device_class`` or ``original_device_class``) is a guarded class: a disagreement tightens.

    Args:
        domain: Domain of the entity, None for a domain the bridge does not support (only labels apply).
        device_class: Device class of the entity state, if any.
        entity_labels: Label ids and names on the entity itself.
        device_labels: Label ids and names on the entity's device.
        guarded_label: The configured label (id or name, case-insensitive), or None if no label is configured.
        registry_device_classes: Device classes from the entity registry.

    Returns:
        The reason, or None if the entity is not guarded.
    """
    if domain is Domain.lock:
        return GuardReason.lock_domain
    if domain is Domain.cover:
        classes = {normalize_label(item) for item in registry_device_classes}
        if device_class is not None:
            classes.add(normalize_label(device_class))
        if classes & GUARDED_COVER_CLASSES:
            return GuardReason.cover_device_class
    if guarded_label is not None:
        if any(label_matches(guarded_label, label) for label in entity_labels):
            return GuardReason.label_on_entity
        if any(label_matches(guarded_label, label) for label in device_labels):
            return GuardReason.label_on_device
    return None


def effective_actions(grant: EntityGrant, global_config: GlobalConfig, guard: GuardReason | None) -> frozenset[Action]:
    """Compute the actions that may actually be executed for a standard-domain grant.

    Mode ``read`` gives nothing. Mode ``control`` with an explicit list gives exactly that list. Without a list the
    domain defaults apply, except that a guarded entity gets none (FR-20). Finally every action whose service or
    service domain is blocked globally is removed (FR-12). Media players and remotes have no actions; see
    :func:`effective_media_parts` and :func:`effective_remote`.

    Args:
        grant: The entity grant.
        global_config: The global configuration.
        guard: The guard classification of the entity, None if not guarded.

    Returns:
        The set of allowed actions, possibly empty (display only).
    """
    domain = grant.domain
    if grant.mode is not Mode.control or global_config.blocks_domain(domain.value):
        return frozenset()
    if grant.actions is not None:
        chosen = frozenset(grant.actions)
    elif guard is None:
        chosen = DEFAULT_ACTIONS.get(domain, frozenset())
    else:
        return frozenset()
    services = ACTION_SERVICES.get(domain, {})
    return frozenset(action for action in chosen if not global_config.blocks_service(services[action]))


def effective_media_parts(
    grant: EntityGrant, global_config: GlobalConfig, guard: GuardReason | None
) -> EffectiveMediaParts:
    """Compute the parts of a media player that exist in the satellite.

    The ``parts`` list is explicit by nature, so guarding does not remove parts; the argument keeps the signature
    uniform. Read mode yields only display parts (default ``state``). Controllable parts needing a blocked service are
    dropped.

    Args:
        grant: A grant of a ``media_player`` entity.
        global_config: The global configuration.
        guard: The guard classification of the entity.

    Returns:
        The controllable and the display parts.
    """
    del guard
    chosen = frozenset(grant.parts) if grant.parts is not None else frozenset()
    if grant.mode is not Mode.control or global_config.blocks_domain(Domain.media_player.value):
        return EffectiveMediaParts(
            controllable=frozenset(), display=(chosen & DISPLAY_PARTS) or frozenset({MediaPart.state})
        )
    controllable = frozenset(
        part
        for part in chosen & CONTROL_PARTS
        if not any(global_config.blocks_service(service) for service in PART_SERVICES[part])
    )
    return EffectiveMediaParts(controllable=controllable, display=chosen & DISPLAY_PARTS)


def effective_remote(grant: EntityGrant, global_config: GlobalConfig, guard: GuardReason | None) -> EffectiveRemote:
    """Compute the activities and buttons of a remote that exist in the satellite.

    The lists are explicit by nature, so guarding does not remove entries. Read mode and blocked services yield
    empty lists.

    Args:
        grant: A grant of a ``remote`` entity.
        global_config: The global configuration.
        guard: The guard classification of the entity.

    Returns:
        The allowed activities and buttons.
    """
    del guard
    if grant.mode is not Mode.control or global_config.blocks_domain(Domain.remote.value):
        return EffectiveRemote(activities=(), buttons=())
    activities = () if global_config.blocks_service(REMOTE_ACTIVITY_SERVICE) else tuple(grant.activities or ())
    buttons = () if global_config.blocks_service(REMOTE_BUTTON_SERVICE) else tuple(grant.buttons or ())
    return EffectiveRemote(activities=activities, buttons=buttons)


def is_display_only(grant: EntityGrant, global_config: GlobalConfig, guard: GuardReason | None) -> bool:
    """Tell whether nothing of a grant can be controlled.

    Args:
        grant: The entity grant.
        global_config: The global configuration.
        guard: The guard classification of the entity.

    Returns:
        True if no action, controllable part, activity or button remains.
    """
    if grant.domain is Domain.media_player:
        return not effective_media_parts(grant, global_config, guard).controllable
    if grant.domain is Domain.remote:
        remote = effective_remote(grant, global_config, guard)
        return not remote.activities and not remote.buttons
    return not effective_actions(grant, global_config, guard)


def effective_limit(grant: EntityGrant, key: LimitKey) -> NumericRange | None:
    """Return the range the grant sets for a limit key.

    The absolute bounds of the key are already enforced when the file is loaded; see :func:`absolute_bounds`.

    Args:
        grant: The entity grant.
        key: The limit key.

    Returns:
        The grant's range, or None when the grant does not restrict the value further.
    """
    for limit in grant.limits:
        if limit.key is key:
            return limit.bounds
    return None


def absolute_bounds(domain: Domain, key: LimitKey) -> NumericRange | None:
    """Return the absolute bounds of a limit key of a domain.

    Args:
        domain: The domain.
        key: The limit key.

    Returns:
        The bounds, or None if the key has no finite absolute bounds (or does not exist for the domain).
    """
    spec = LIMIT_SPECS.get(domain, {}).get(key)
    if spec is None or spec.low is None or spec.high is None:
        return None
    return NumericRange(low=spec.low, high=spec.high)


def effective_allow_list(grant: EntityGrant, kind: AllowList) -> tuple[str, ...] | None:
    """Return an allow-list of the grant.

    Args:
        grant: The entity grant.
        kind: Which list.

    Returns:
        The allowed strings in file order, or None when the grant does not restrict the value (list absent).
    """
    values: tuple[str, ...] | None
    match kind:
        case AllowList.options:
            values = grant.options
        case AllowList.fan_modes:
            values = grant.fan_modes
        case AllowList.preset_modes:
            values = grant.preset_modes
        case AllowList.sources:
            values = grant.sources
        case AllowList.activities:
            values = grant.activities
    return values
