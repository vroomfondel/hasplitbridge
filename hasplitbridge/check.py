"""Check the grants against the main instance (US-011, US-017; pure: no I/O, no client).

The functions take the validated configuration plus what has already been read from the main instance (state
snapshots and guard classifications) and return findings. Nothing here can call a service or write anything.

Severities decide the exit code of the ``check`` command:

* ``problem``: the grant promises something the main instance cannot do or does not have. Always fails.
* ``notice``: information the operator must see but that is not necessarily wrong (a guarded entity became
  controllable, a default action was dropped by a global block, a list cannot be verified). Fails only with
  ``--strict``. US-011 says "non-zero on every finding" and US-017 says ``check`` points out every controllable
  guarded entity; the two severities reconcile both without making every legitimate lock grant a failure.

Decisions:

* A limit that is not fully inside what the entity itself allows is a problem, whether the ranges overlap partly (the
  grant promises values the entity refuses) or not at all.
* An action the entity visibly cannot perform (cover feature bits, light colour modes) is a problem. It is only judged
  when the entity reports the data needed; an unavailable entity gets a notice instead of guesses.
* An empty ``source_list`` or ``activity_list`` is a notice (switched-off media players and many remotes report none).
  An empty select option list, fan mode list or preset mode list of an available entity is a problem, of an
  unavailable entity a notice.

* Findings about the whole configuration (not one satellite) carry the satellite ``(global)``: ``guarded_label_unknown``
  (problem: the configured label matches no label of the main instance, so nothing is guarded by label) and
  ``block_matches_nothing`` (notice, informational: a ``blocked_domains``/``blocked_services`` entry matches nothing
  any grant or free button could call, usually a typo; the entry stays in force).
* Free buttons name their targets only in the fixed data. ``entity_id`` (string, comma separated string or list), also
  below ``target``, is resolved: a missing entity is a problem (``entity_missing``) and a guarded one a notice
  (``guarded_controllable``). Targets by ``area_id``, ``device_id``, ``label_id``, ``floor_id`` or ``all`` cannot be
  resolved (``free_button_target_unresolved``, notice), and a service of the domain ``lock`` or ``cover``
  (``free_button_service_domain``, notice) may move a guarded entity whatever the data says.
* A cover without any known device class (state attribute, entity registry) is not guarded; a controllable one gets
  the notice ``cover_class_unknown``. A GUARDED cover whose ``set_position`` or ``set_tilt_position`` limits reach 0 or
  100 although ``close`` or ``open`` is not granted gets the notice ``cover_position_reaches_end``.

Codes and severities: problem: ``entity_missing``, ``source_not_offered``, ``activity_not_offered``,
``option_not_offered``, ``fan_mode_not_offered``, ``preset_mode_not_offered``, ``limit_exceeds_entity``,
``limit_disjoint``, ``action_unsupported``, ``guarded_label_unknown``. Notice: ``entity_unavailable``,
``list_not_reported``, ``guarded_controllable``, ``guarded_display_only``, ``blocked_action_dropped``,
``block_matches_nothing``, ``free_button_service_domain``, ``free_button_target_unresolved``, ``cover_class_unknown``,
``cover_position_reaches_end``.

Not covered, because no feature table exists in ``hamodel`` and none is invented here: fan ``set_percentage`` and
``set_direction``, climate ``set_temperature`` and preset support bits, light ``turn_on`` and ``turn_off``, media
player service support bits, cover ``open``/``close``/``stop`` bits, and whether a remote button command exists.
"""

import json
import re
from collections import Counter
from collections.abc import Callable
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

from pydantic import BaseModel
from pydantic import ConfigDict

from hasplitbridge.commands import render_text
from hasplitbridge.grants import ACTION_SERVICES
from hasplitbridge.grants import ENTITY_ID_PATTERN
from hasplitbridge.grants import PART_SERVICES
from hasplitbridge.grants import REMOTE_ACTIVITY_SERVICE
from hasplitbridge.grants import REMOTE_BUTTON_SERVICE
from hasplitbridge.grants import Action
from hasplitbridge.grants import BridgeConfig
from hasplitbridge.grants import ButtonGrant
from hasplitbridge.grants import Domain
from hasplitbridge.grants import EntityGrant
from hasplitbridge.grants import GlobalConfig
from hasplitbridge.grants import JsonValue
from hasplitbridge.grants import Limit
from hasplitbridge.grants import LimitKey
from hasplitbridge.grants import Mode
from hasplitbridge.grants import SatelliteConfig
from hasplitbridge.hamodel import FEATURE_COVER_SET_POSITION
from hasplitbridge.hamodel import FEATURE_COVER_SET_TILT_POSITION
from hasplitbridge.hamodel import EntitySnapshot
from hasplitbridge.mapping_limits import HA_COLOR_MODES_RGB
from hasplitbridge.policy import AllowList
from hasplitbridge.policy import GuardReason
from hasplitbridge.policy import absolute_bounds
from hasplitbridge.policy import effective_actions
from hasplitbridge.policy import effective_allow_list
from hasplitbridge.policy import effective_limit
from hasplitbridge.policy import effective_media_parts
from hasplitbridge.policy import effective_remote
from hasplitbridge.policy import is_display_only


class Severity(StrEnum):
    """How serious a finding is; ``problem`` always fails the check, ``notice`` only with ``--strict``."""

    problem = "problem"
    notice = "notice"


class FindingCode(StrEnum):
    """Fixed set of finding kinds."""

    entity_missing = "entity_missing"
    entity_unavailable = "entity_unavailable"
    source_not_offered = "source_not_offered"
    activity_not_offered = "activity_not_offered"
    option_not_offered = "option_not_offered"
    fan_mode_not_offered = "fan_mode_not_offered"
    preset_mode_not_offered = "preset_mode_not_offered"
    list_not_reported = "list_not_reported"
    limit_exceeds_entity = "limit_exceeds_entity"
    limit_disjoint = "limit_disjoint"
    action_unsupported = "action_unsupported"
    guarded_controllable = "guarded_controllable"
    guarded_display_only = "guarded_display_only"
    blocked_action_dropped = "blocked_action_dropped"
    guarded_label_unknown = "guarded_label_unknown"
    block_matches_nothing = "block_matches_nothing"
    free_button_service_domain = "free_button_service_domain"
    free_button_target_unresolved = "free_button_target_unresolved"
    cover_class_unknown = "cover_class_unknown"
    cover_position_reaches_end = "cover_position_reaches_end"


SEVERITIES: dict[FindingCode, Severity] = {
    FindingCode.entity_missing: Severity.problem,
    FindingCode.entity_unavailable: Severity.notice,
    FindingCode.source_not_offered: Severity.problem,
    FindingCode.activity_not_offered: Severity.problem,
    FindingCode.option_not_offered: Severity.problem,
    FindingCode.fan_mode_not_offered: Severity.problem,
    FindingCode.preset_mode_not_offered: Severity.problem,
    FindingCode.list_not_reported: Severity.notice,
    FindingCode.limit_exceeds_entity: Severity.problem,
    FindingCode.limit_disjoint: Severity.problem,
    FindingCode.action_unsupported: Severity.problem,
    FindingCode.guarded_controllable: Severity.notice,
    FindingCode.guarded_display_only: Severity.notice,
    FindingCode.blocked_action_dropped: Severity.notice,
    FindingCode.guarded_label_unknown: Severity.problem,
    FindingCode.block_matches_nothing: Severity.notice,
    FindingCode.free_button_service_domain: Severity.notice,
    FindingCode.free_button_target_unresolved: Severity.notice,
    FindingCode.cover_class_unknown: Severity.notice,
    FindingCode.cover_position_reaches_end: Severity.notice,
}
"""The severity of every finding code."""


class Finding(BaseModel):
    """One result of the check.

    Attributes:
        satellite: Satellite name.
        grant: Grant id within the satellite.
        entity: Entity id on the main instance.
        severity: ``problem`` or ``notice``.
        code: The kind of finding.
        message: Human-readable explanation, one line.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    satellite: str
    grant: str
    entity: str
    severity: Severity
    code: FindingCode
    message: str


GLOBAL_SCOPE = "(global)"
"""Satellite name of findings about the whole configuration; no real satellite name can look like this."""


def _finding(satellite: str, grant: str, entity: str, code: FindingCode, message: str) -> Finding:
    """Build a finding with the severity of its code.

    Args:
        satellite: Satellite name or :data:`GLOBAL_SCOPE`.
        grant: Grant id, empty for global findings.
        entity: Entity id or the configuration entry the finding is about.
        code: The finding code.
        message: The explanation.

    Returns:
        The finding.
    """
    return Finding(
        satellite=satellite, grant=grant, entity=entity, severity=SEVERITIES[code], code=code, message=message
    )


class _Collector:
    """Collects the findings of one grant."""

    def __init__(self, satellite: str, grant: EntityGrant) -> None:
        """Create the collector.

        Args:
            satellite: Satellite name.
            grant: The grant the findings are about.
        """
        self.satellite = satellite
        self.grant = grant
        self.findings: list[Finding] = []

    def add(self, code: FindingCode, message: str) -> None:
        """Record a finding.

        Args:
            code: The finding code; the severity follows from :data:`SEVERITIES`.
            message: The explanation.
        """
        self.findings.append(_finding(self.satellite, self.grant.grant_id, self.grant.entity, code, message))


def _quote(items: Sequence[str]) -> str:
    """Render untrusted strings for a message.

    Args:
        items: The strings.

    Returns:
        The escaped strings in quotes, separated by commas.
    """
    return ", ".join(f"'{render_text(item)}'" for item in items)


def _names(items: Sequence[StrEnum]) -> str:
    """Render enum members sorted by value.

    Args:
        items: The members.

    Returns:
        The values separated by commas, ``none`` if empty.
    """
    return ", ".join(sorted(item.value for item in items)) or "none"


@dataclass(frozen=True)
class _ListSpec:
    """How one allow-list of a grant is compared with what the entity offers.

    Attributes:
        kind: Which allow-list.
        label: Name used in messages.
        code: Finding for entries the entity does not offer.
        offered: Reads the entity's own list from the snapshot.
        empty_is_notice: Whether an empty entity list is only a notice even for an available entity.
    """

    kind: AllowList
    label: str
    code: FindingCode
    offered: Callable[[EntitySnapshot], tuple[str, ...]]
    empty_is_notice: bool


_LIST_SPECS: tuple[_ListSpec, ...] = (
    _ListSpec(
        kind=AllowList.sources,
        label="sources",
        code=FindingCode.source_not_offered,
        offered=lambda snapshot: snapshot.source_list,
        empty_is_notice=True,
    ),
    _ListSpec(
        kind=AllowList.activities,
        label="activities",
        code=FindingCode.activity_not_offered,
        offered=lambda snapshot: snapshot.activity_list,
        empty_is_notice=True,
    ),
    _ListSpec(
        kind=AllowList.options,
        label="options",
        code=FindingCode.option_not_offered,
        offered=lambda snapshot: snapshot.options,
        empty_is_notice=False,
    ),
    _ListSpec(
        kind=AllowList.fan_modes,
        label="fan_modes",
        code=FindingCode.fan_mode_not_offered,
        offered=lambda snapshot: snapshot.fan_modes,
        empty_is_notice=False,
    ),
    _ListSpec(
        kind=AllowList.preset_modes,
        label="preset_modes",
        code=FindingCode.preset_mode_not_offered,
        offered=lambda snapshot: snapshot.preset_modes,
        empty_is_notice=False,
    ),
)


def _check_lists(out: _Collector, snapshot: EntitySnapshot) -> None:
    """Compare the allow-lists of the grant with the entity's own lists.

    Args:
        out: The collector of the grant.
        snapshot: The entity's state.
    """
    for spec in _LIST_SPECS:
        wanted = effective_allow_list(out.grant, spec.kind)
        if not wanted:
            continue
        offered = spec.offered(snapshot)
        if not offered:
            if spec.empty_is_notice or snapshot.is_unavailable:
                out.add(
                    FindingCode.list_not_reported,
                    f"the entity reports no {spec.label} (state '{render_text(snapshot.state)}'), so the grant's "
                    f"{spec.label} {_quote(wanted)} cannot be verified",
                )
                continue
        missing = [item for item in wanted if item not in offered]
        if missing:
            out.add(spec.code, f"{spec.label} not offered by the entity: {_quote(missing)}")


def _entity_range(key: LimitKey, snapshot: EntitySnapshot) -> tuple[float | None, float | None]:
    """Read the range the entity itself allows for a limit key.

    Args:
        key: The limit key.
        snapshot: The entity's state.

    Returns:
        ``(low, high)``, each None where the entity reports no bound or the key has no entity range.
    """
    match key:
        case LimitKey.value:
            return snapshot.range_min, snapshot.range_max
        case LimitKey.temperature:
            return snapshot.min_temp, snapshot.max_temp
        case LimitKey.color_temp_kelvin:
            low, high = snapshot.min_color_temp_kelvin, snapshot.max_color_temp_kelvin
            return (None if low is None else float(low)), (None if high is None else float(high))
        case _:
            return None, None


def _check_limit(out: _Collector, limit: Limit, snapshot: EntitySnapshot) -> None:
    """Compare one limit of the grant with the entity's own range.

    Args:
        out: The collector of the grant.
        limit: The grant's limit.
        snapshot: The entity's state.
    """
    low, high = _entity_range(limit.key, snapshot)
    if low is None and high is None:
        return
    mine = f"{limit.bounds.low:g} to {limit.bounds.high:g}"
    theirs = f"{'-inf' if low is None else format(low, 'g')} to {'+inf' if high is None else format(high, 'g')}"
    disjoint = (high is not None and limit.bounds.low > high) or (low is not None and limit.bounds.high < low)
    if disjoint:
        out.add(
            FindingCode.limit_disjoint,
            f"limit {limit.key} {mine} does not overlap what the entity allows ({theirs}): every value is refused",
        )
    elif (low is not None and limit.bounds.low < low) or (high is not None and limit.bounds.high > high):
        out.add(
            FindingCode.limit_exceeds_entity,
            f"limit {limit.key} {mine} reaches outside what the entity allows ({theirs}): "
            "the grant promises values the entity refuses",
        )


def _unsupported_actions(grant: EntityGrant, snapshot: EntitySnapshot) -> list[tuple[Action, str]]:
    """Find actions of the grant that the entity visibly cannot perform.

    Args:
        grant: The grant.
        snapshot: The entity's state, available (not ``unavailable``).

    Returns:
        Pairs of the action and the reason, empty if nothing is detectable.
    """
    wanted = grant.allowed_actions
    found: list[tuple[Action, str]] = []
    if grant.domain is Domain.cover and "supported_features" in snapshot.attributes:
        features = snapshot.supported_features
        for action, bit in (
            (Action.set_position, FEATURE_COVER_SET_POSITION),
            (Action.set_tilt_position, FEATURE_COVER_SET_TILT_POSITION),
        ):
            if action in wanted and not features & bit:
                found.append((action, f"supported_features {features} lacks bit {bit}"))
    if grant.domain is Domain.light and snapshot.supported_color_modes:
        modes = snapshot.supported_color_modes
        needs: tuple[tuple[Action, bool, str], ...] = (
            (Action.brightness, bool(modes - {"onoff", "unknown"}), "a mode other than onoff"),
            (Action.color, bool(modes & HA_COLOR_MODES_RGB), "a colour mode (hs, xy, rgb, rgbw or rgbww)"),
            (Action.color_temp, "color_temp" in modes, "the mode color_temp"),
        )
        for action, supported, need in needs:
            if action in wanted and not supported:
                found.append((action, f"supported_color_modes {sorted(modes)} lacks {need}"))
    return found


def _check_actions(out: _Collector, snapshot: EntitySnapshot) -> None:
    """Report actions the entity cannot perform.

    Args:
        out: The collector of the grant.
        snapshot: The entity's state.
    """
    for action, reason in _unsupported_actions(out.grant, snapshot):
        out.add(FindingCode.action_unsupported, f"action '{action}' is allowed but the entity cannot do it: {reason}")


def _dropped_by_blocks(grant: EntityGrant, global_config: GlobalConfig, guard: GuardReason | None) -> frozenset[Action]:
    """Find the actions of a standard-domain grant that a global block silently removed.

    Args:
        grant: The grant.
        global_config: The global configuration.
        guard: The guard classification.

    Returns:
        The actions the grant (or its domain default for an unguarded entity) names but that are not effective.
    """
    if grant.mode is not Mode.control or grant.domain in {Domain.media_player, Domain.remote}:
        return frozenset()
    chosen = grant.allowed_actions if guard is None or grant.actions is not None else frozenset[Action]()
    return chosen - effective_actions(grant, global_config, guard)


def _check_guard(
    out: _Collector, global_config: GlobalConfig, guard: GuardReason | None, decomposed: bool, display_only: bool
) -> None:
    """Report guarded entities that are controllable or display-only (US-017).

    Args:
        out: The collector of the grant.
        global_config: The global configuration.
        guard: The guard classification.
        decomposed: Whether the grant is a media player or remote (no ``actions`` key).
        display_only: Whether nothing of the grant can be controlled.
    """
    grant = out.grant
    if guard is None or grant.mode is not Mode.control:
        return
    if not display_only:
        if grant.domain is Domain.media_player:
            parts = effective_media_parts(grant, global_config, guard).controllable
            what = f"parts {_names(sorted(parts))}"
        elif grant.domain is Domain.remote:
            remote = effective_remote(grant, global_config, guard)
            what = f"{len(remote.activities)} activities and {len(remote.buttons)} buttons"
        else:
            what = f"actions {_names(sorted(effective_actions(grant, global_config, guard)))}"
        out.add(
            FindingCode.guarded_controllable,
            f"guarded entity (reason {guard}) is made controllable: {what}",
        )
    elif not decomposed and grant.actions is None:
        out.add(
            FindingCode.guarded_display_only,
            f"guarded entity (reason {guard}) in mode control without an actions list is display-only: "
            "guarded entities have no default actions",
        )


def _check_cover(
    out: _Collector,
    snapshot: EntitySnapshot,
    global_config: GlobalConfig,
    guard: GuardReason | None,
    registry_classes: frozenset[str],
) -> None:
    """Report covers with an unknown device class and guarded covers whose position limits reach an end.

    Args:
        out: The collector of the grant.
        snapshot: The entity's state.
        global_config: The global configuration.
        guard: The guard classification.
        registry_classes: Device classes of the entity registry entry.
    """
    grant = out.grant
    if grant.domain is not Domain.cover or grant.mode is not Mode.control:
        return
    effective = effective_actions(grant, global_config, guard)
    if not effective:
        return
    if guard is None:
        if snapshot.device_class is None and not registry_classes and not snapshot.is_unavailable:
            out.add(
                FindingCode.cover_class_unknown,
                "controllable cover without a known device class (state or entity registry): it is not treated as a "
                "gate; set the device class or the guarded label if it moves a gate, garage or door",
            )
        return
    for action, key in ((Action.set_position, LimitKey.position), (Action.set_tilt_position, LimitKey.tilt_position)):
        bounds = effective_limit(grant, key) or absolute_bounds(Domain.cover, key)
        if action not in effective or bounds is None:
            continue
        ends = [
            text
            for text, value, needed in (("closed (0)", 0, Action.close), ("open (100)", 100, Action.open))
            if bounds.contains(value) and needed not in effective
        ]
        if ends:
            out.add(
                FindingCode.cover_position_reaches_end,
                f"guarded entity (reason {guard}): '{action}' can drive it fully {' and '.join(ends)} although "
                f"'close'/'open' is not granted; narrow limits.{key}",
            )


def check_grant(
    satellite: str,
    grant: EntityGrant,
    global_config: GlobalConfig,
    snapshot: EntitySnapshot | None,
    guard: GuardReason | None,
    registry_classes: frozenset[str] = frozenset(),
) -> tuple[Finding, ...]:
    """Check one entity grant.

    Args:
        satellite: Satellite name.
        grant: The grant.
        global_config: The global configuration.
        snapshot: The entity's state, None if the main instance has no such entity.
        guard: The guard classification of the entity.
        registry_classes: Device classes of the entity's registry entry (empty if unknown).

    Returns:
        The findings in detection order.
    """
    out = _Collector(satellite, grant)
    if snapshot is None:
        out.add(FindingCode.entity_missing, "the entity does not exist on the main instance")
        return tuple(out.findings)
    if snapshot.is_unavailable:
        out.add(FindingCode.entity_unavailable, "the entity is currently unavailable, attribute checks are limited")
    _check_lists(out, snapshot)
    for limit in grant.limits:
        _check_limit(out, limit, snapshot)
    if not snapshot.is_unavailable:
        _check_actions(out, snapshot)
    dropped = _dropped_by_blocks(grant, global_config, guard)
    if dropped:
        out.add(
            FindingCode.blocked_action_dropped,
            f"actions silently dropped by a global block: {_names(sorted(dropped))}",
        )
    _check_cover(out, snapshot, global_config, guard, registry_classes)
    decomposed = grant.domain in {Domain.media_player, Domain.remote}
    _check_guard(out, global_config, guard, decomposed, is_display_only(grant, global_config, guard))
    return tuple(out.findings)


_TARGET_KEYS = ("area_id", "device_id", "label_id", "floor_id")
_ENTITY_ID = re.compile(ENTITY_ID_PATTERN)
_BUTTON_SERVICE_DOMAINS = frozenset({Domain.lock.value, Domain.cover.value})


def _entity_targets(value: JsonValue) -> tuple[list[str], list[str]]:
    """Split the ``entity_id`` value of a service call into entity ids and what cannot be resolved.

    Args:
        value: A string (possibly comma separated), a list of strings or anything else.

    Returns:
        The entity ids (lower case) and descriptions of the parts that are no entity id.
    """
    entities: list[str] = []
    unresolved: list[str] = []
    items = value if isinstance(value, tuple) else (value,)
    for item in items:
        for part in item.split(",") if isinstance(item, str) else [item]:
            text = part.strip().lower() if isinstance(part, str) else ""
            if _ENTITY_ID.fullmatch(text):
                entities.append(text)
            else:
                unresolved.append(f"entity_id {_quote([str(part)])}")
    return entities, unresolved


def _button_targets(data: Mapping[str, JsonValue]) -> tuple[list[str], list[str]]:
    """Extract the entities a free button's fixed data targets, and the targets that cannot be resolved.

    Args:
        data: The fixed service data of the button.

    Returns:
        The entity ids and the descriptions of unresolvable targets (areas, devices, labels, floors, ``all``, odd ids).
    """
    entities: list[str] = []
    unresolved: list[str] = []
    scopes: list[Mapping[str, JsonValue]] = [data]
    nested = data.get("target")
    if isinstance(nested, Mapping):
        scopes.append(nested)
    for scope in scopes:
        if "entity_id" in scope:
            found, odd = _entity_targets(scope["entity_id"])
            entities.extend(found)
            unresolved.extend(odd)
        unresolved.extend(key for key in _TARGET_KEYS if scope.get(key) not in (None, "", ()))
    return list(dict.fromkeys(entities)), unresolved


def check_button(
    satellite: str,
    grant: ButtonGrant,
    snapshots: Mapping[str, EntitySnapshot],
    guards: Mapping[str, GuardReason | None],
) -> tuple[Finding, ...]:
    """Check one free button: what its fixed data targets and whether that is guarded (US-017).

    Args:
        satellite: Satellite name.
        grant: The free button.
        snapshots: States of the main instance by entity id.
        guards: Guard classification by entity id; a missing entry means not guarded.

    Returns:
        The findings in detection order.
    """
    found: list[Finding] = []
    domain = grant.service.partition(".")[0]
    if domain in _BUTTON_SERVICE_DOMAINS:
        found.append(
            _finding(
                satellite,
                grant.grant_id,
                grant.service,
                FindingCode.free_button_service_domain,
                f"the service domain '{domain}' moves locks, gates or covers; the targets in the data cannot rule "
                "that out, review the button",
            )
        )
    entities, unresolved = _button_targets(grant.data)
    if unresolved:
        found.append(
            _finding(
                satellite,
                grant.grant_id,
                grant.service,
                FindingCode.free_button_target_unresolved,
                f"the data targets {', '.join(unresolved)}, which cannot be resolved to entities here; "
                "a guarded entity among them is not detected",
            )
        )
    for entity in entities:
        if entity not in snapshots:
            found.append(
                _finding(
                    satellite,
                    grant.grant_id,
                    entity,
                    FindingCode.entity_missing,
                    f"the entity targeted by service '{grant.service}' does not exist on the main instance",
                )
            )
        elif (guard := guards.get(entity)) is not None:
            found.append(
                _finding(
                    satellite,
                    grant.grant_id,
                    entity,
                    FindingCode.guarded_controllable,
                    f"guarded entity (reason {guard}) is made controllable by the free button service "
                    f"'{grant.service}'",
                )
            )
    return tuple(found)


def check_satellite(
    satellite: SatelliteConfig,
    global_config: GlobalConfig,
    snapshots: Mapping[str, EntitySnapshot],
    guards: Mapping[str, GuardReason | None],
    device_classes: Mapping[str, frozenset[str]] | None = None,
) -> tuple[Finding, ...]:
    """Check all grants of one satellite: entity grants and free buttons.

    Args:
        satellite: The satellite configuration.
        global_config: The global configuration.
        snapshots: States of the main instance by entity id.
        guards: Guard classification by entity id; a missing entry means not guarded.
        device_classes: Device classes of the entity registry by entity id, None if unknown.

    Returns:
        The findings in grant order.
    """
    classes = device_classes or {}
    findings: list[Finding] = []
    for grant in satellite.grants:
        if isinstance(grant, EntityGrant):
            findings.extend(
                check_grant(
                    satellite.satellite,
                    grant,
                    global_config,
                    snapshots.get(grant.entity),
                    guards.get(grant.entity),
                    classes.get(grant.entity, frozenset()),
                )
            )
        else:
            findings.extend(check_button(satellite.satellite, grant, snapshots, guards))
    return tuple(findings)


def _possible_services(config: BridgeConfig) -> frozenset[str]:
    """Collect every service any grant or free button of the configuration could call, ignoring global blocks.

    Args:
        config: The configuration.

    Returns:
        The services as ``domain.service``.
    """
    services: set[str] = set()
    for satellite in config.satellites:
        for grant in satellite.grants:
            if isinstance(grant, ButtonGrant):
                services.add(grant.service)
            elif grant.mode is Mode.control and grant.domain is Domain.media_player:
                services.update(service for part in grant.parts or () for service in PART_SERVICES[part])
            elif grant.mode is Mode.control and grant.domain is Domain.remote:
                services.update({REMOTE_ACTIVITY_SERVICE} if grant.activities else set())
                services.update({REMOTE_BUTTON_SERVICE} if grant.buttons else set())
            else:
                services.update(ACTION_SERVICES.get(grant.domain, {})[action] for action in grant.allowed_actions)
    return frozenset(services)


def check_blocks(config: BridgeConfig) -> tuple[Finding, ...]:
    """Report global blocks that match nothing the configuration could call (informational, usually a typo).

    Args:
        config: The configuration.

    Returns:
        One notice per ``blocked_domains`` or ``blocked_services`` entry that matches no possible service.
    """
    services = _possible_services(config)
    domains = {service.partition(".")[0] for service in services}
    found: list[Finding] = []
    for key, entry in sorted(
        [("blocked_domains", item) for item in config.global_config.blocked_domains if item not in domains]
        + [("blocked_services", item) for item in config.global_config.blocked_services if item not in services]
    ):
        found.append(
            _finding(
                GLOBAL_SCOPE,
                "",
                entry,
                FindingCode.block_matches_nothing,
                f"{key} entry '{entry}' matches no service any grant or free button could call; informational, the "
                "block stays in force, but a typo would block nothing",
            )
        )
    return tuple(found)


def check_guarded_label(global_config: GlobalConfig, label_known: bool) -> tuple[Finding, ...]:
    """Report a configured guarded label that matches no label of the main instance.

    Args:
        global_config: The global configuration.
        label_known: Whether the label text matches a label id or name of the main instance (ignoring case and
            surrounding whitespace); see :meth:`hasplitbridge.registry.Registries.has_label`.

    Returns:
        A problem if a label is configured and unknown, otherwise nothing.
    """
    label = global_config.guarded_label
    if label is None or label_known:
        return ()
    return (
        _finding(
            GLOBAL_SCOPE,
            "",
            label,
            FindingCode.guarded_label_unknown,
            f"guarded_label {_quote([label])} matches no label id or name on the main instance, so no entity is "
            "guarded by label (typo, renamed or deleted label?)",
        ),
    )


def sort_findings(findings: Sequence[Finding]) -> tuple[Finding, ...]:
    """Sort findings stably: satellite, grant, problems first, code, message.

    Args:
        findings: The findings.

    Returns:
        The sorted findings.
    """
    return tuple(
        sorted(
            findings,
            key=lambda f: (f.satellite, f.grant, f.severity is not Severity.problem, f.code.value, f.message),
        )
    )


def check_config(
    config: BridgeConfig,
    snapshots: Mapping[str, EntitySnapshot],
    guards: Mapping[str, GuardReason | None],
    *,
    guarded_label_known: bool = True,
    device_classes: Mapping[str, frozenset[str]] | None = None,
) -> tuple[Finding, ...]:
    """Check a whole configuration against the main instance data.

    Args:
        config: The validated configuration directory.
        snapshots: States of the main instance by entity id.
        guards: Guard classification by entity id; a missing entry means not guarded.
        guarded_label_known: Whether the configured ``guarded_label`` matches a label of the main instance.
        device_classes: Device classes of the entity registry by entity id, None if unknown.

    Returns:
        All findings, sorted (see :func:`sort_findings`).
    """
    return sort_findings(
        [
            *check_guarded_label(config.global_config, guarded_label_known),
            *check_blocks(config),
            *(
                finding
                for satellite in config.satellites
                for finding in check_satellite(satellite, config.global_config, snapshots, guards, device_classes)
            ),
        ]
    )


def exit_code(findings: Sequence[Finding], strict: bool) -> int:
    """Map findings to the exit code of the command.

    Args:
        findings: The findings.
        strict: Whether notices fail as well.

    Returns:
        1 if there is a problem, or a notice with ``strict``; else 0.
    """
    if any(f.severity is Severity.problem for f in findings):
        return 1
    return 1 if strict and findings else 0


def _summary(findings: Sequence[Finding]) -> str:
    """Build the summary line.

    Args:
        findings: The findings.

    Returns:
        For example ``2 problems, 1 notice``.
    """
    counts = Counter(f.severity for f in findings)
    problems, notices = counts[Severity.problem], counts[Severity.notice]
    return f"{problems} problem{'' if problems == 1 else 's'}, {notices} notice{'' if notices == 1 else 's'}"


def render_report(findings: Sequence[Finding], satellites: Sequence[str]) -> str:
    """Render the findings as text: grouped by satellite, one line per finding, a summary line.

    Args:
        findings: The findings, sorted.
        satellites: Names of all checked satellites, so that clean ones appear too.

    Returns:
        The report ending with a newline.
    """
    lines: list[str] = []
    for name in [GLOBAL_SCOPE, *sorted(satellites)]:
        if name == GLOBAL_SCOPE and not any(f.satellite == GLOBAL_SCOPE for f in findings):
            continue
        mine = [f for f in findings if f.satellite == name]
        what = "global configuration" if name == GLOBAL_SCOPE else f"satellite {name}"
        lines.append(f"{what}: {'ok' if not mine else _summary(mine)}")
        lines.extend(f"  {f.severity.value:<7} {f.code.value:<30} {f.entity}: {f.message}" for f in mine)
    lines.append(f"summary: {_summary(findings)} in {len(satellites)} satellite{'' if len(satellites) == 1 else 's'}")
    return "\n".join(lines) + "\n"


def render_json(findings: Sequence[Finding], satellites: Sequence[str]) -> str:
    """Render the findings as JSON.

    Args:
        findings: The findings, sorted.
        satellites: Names of all checked satellites.

    Returns:
        A JSON object with ``satellites``, ``findings`` and ``summary`` (counts), ending with a newline.
    """
    counts = Counter(f.severity for f in findings)
    document = {
        "satellites": sorted(satellites),
        "findings": [f.model_dump(mode="json") for f in findings],
        "summary": {"problems": counts[Severity.problem], "notices": counts[Severity.notice]},
    }
    return json.dumps(document, indent=2, sort_keys=True) + "\n"
