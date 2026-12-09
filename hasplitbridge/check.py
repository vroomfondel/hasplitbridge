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

Not covered, because no feature table exists in ``hamodel`` and none is invented here: fan ``set_percentage`` and
``set_direction``, climate ``set_temperature`` and preset support bits, light ``turn_on`` and ``turn_off``, media
player service support bits, cover ``open``/``close``/``stop`` bits, and whether a remote button command exists.
"""

import json
from collections import Counter
from collections.abc import Callable
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

from pydantic import BaseModel
from pydantic import ConfigDict

from hasplitbridge.commands import render_text
from hasplitbridge.grants import Action
from hasplitbridge.grants import BridgeConfig
from hasplitbridge.grants import Domain
from hasplitbridge.grants import EntityGrant
from hasplitbridge.grants import GlobalConfig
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
from hasplitbridge.policy import effective_actions
from hasplitbridge.policy import effective_allow_list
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
        self.findings.append(
            Finding(
                satellite=self.satellite,
                grant=self.grant.grant_id,
                entity=self.grant.entity,
                severity=SEVERITIES[code],
                code=code,
                message=message,
            )
        )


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


def check_grant(
    satellite: str,
    grant: EntityGrant,
    global_config: GlobalConfig,
    snapshot: EntitySnapshot | None,
    guard: GuardReason | None,
) -> tuple[Finding, ...]:
    """Check one entity grant.

    Args:
        satellite: Satellite name.
        grant: The grant.
        global_config: The global configuration.
        snapshot: The entity's state, None if the main instance has no such entity.
        guard: The guard classification of the entity.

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
    decomposed = grant.domain in {Domain.media_player, Domain.remote}
    _check_guard(out, global_config, guard, decomposed, is_display_only(grant, global_config, guard))
    return tuple(out.findings)


def check_satellite(
    satellite: SatelliteConfig,
    global_config: GlobalConfig,
    snapshots: Mapping[str, EntitySnapshot],
    guards: Mapping[str, GuardReason | None],
) -> tuple[Finding, ...]:
    """Check all grants of one satellite; free buttons name no entity and are not checked.

    Args:
        satellite: The satellite configuration.
        global_config: The global configuration.
        snapshots: States of the main instance by entity id.
        guards: Guard classification by entity id; a missing entry means not guarded.

    Returns:
        The findings in grant order.
    """
    findings: list[Finding] = []
    for grant in satellite.grants:
        if isinstance(grant, EntityGrant):
            findings.extend(
                check_grant(
                    satellite.satellite, grant, global_config, snapshots.get(grant.entity), guards.get(grant.entity)
                )
            )
    return tuple(findings)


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
    config: BridgeConfig, snapshots: Mapping[str, EntitySnapshot], guards: Mapping[str, GuardReason | None]
) -> tuple[Finding, ...]:
    """Check a whole configuration against the main instance data.

    Args:
        config: The validated configuration directory.
        snapshots: States of the main instance by entity id.
        guards: Guard classification by entity id; a missing entry means not guarded.

    Returns:
        All findings, sorted (see :func:`sort_findings`).
    """
    return sort_findings(
        [
            finding
            for satellite in config.satellites
            for finding in check_satellite(satellite, config.global_config, snapshots, guards)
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
    for name in sorted(satellites):
        mine = [f for f in findings if f.satellite == name]
        lines.append(f"satellite {name}: {'ok' if not mine else _summary(mine)}")
        lines.extend(f"  {f.severity.value:<7} {f.code.value:<24} {f.entity}: {f.message}" for f in mine)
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
