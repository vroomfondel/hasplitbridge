"""Suggest grant entries in mode ``read`` (US-015; pure: no I/O).

The output is a YAML list fragment meant to be pasted under ``grants:``. It contains only ``entity`` and
``mode: read``: actions, limits and mode ``control`` are for the operator to add deliberately.

Decisions:

* The friendly name of the main instance is a trailing YAML comment, never a ``name:`` key (``name`` changes the
  behaviour in the satellite). It comes from a foreign system, so it is escaped with
  :func:`hasplitbridge.commands.render_text` (every control and line-break character, including U+2028 and U+0085,
  becomes an escape sequence; a backslash is doubled; the length is capped), which makes a comment that cannot end
  early. ``#``, ``:``, quotes and ``{{`` are harmless inside a comment and stay as they are.
* Entities that cannot be suggested become comment lines with the reason: unsupported domain, already granted in the
  named satellite (skipped, since the loader rejects duplicates), unknown entity, or an area entity without a state.
* All lines are sorted by entity id, so the output is stable.
* An entity of a globally blocked domain still gets an entry (mode ``read`` is allowed) with a note that control is
  impossible.
"""

import re
from collections.abc import Collection
from collections.abc import Mapping
from collections.abc import Sequence
from enum import StrEnum

from pydantic import BaseModel
from pydantic import ConfigDict

from hasplitbridge.commands import render_text
from hasplitbridge.grants import ENTITY_ID_PATTERN
from hasplitbridge.grants import Domain
from hasplitbridge.grants import GlobalConfig
from hasplitbridge.hamodel import EntitySnapshot

_ENTITY_ID = re.compile(ENTITY_ID_PATTERN)
_SUPPORTED_DOMAINS: frozenset[str] = frozenset(member.value for member in Domain)


class SuggestionKind(StrEnum):
    """What became of one requested entity."""

    entry = "entry"
    unsupported_domain = "unsupported_domain"
    already_granted = "already_granted"
    unknown_entity = "unknown_entity"
    no_state = "no_state"


class AreaLookupError(ValueError):
    """The ``--area`` value matches no area or more than one."""


class Suggestion(BaseModel):
    """The outcome for one entity id.

    Attributes:
        entity_id: The requested id as given (not necessarily valid).
        kind: What became of it.
        detail: Reason or friendly name, raw; escaped when rendered.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    entity_id: str
    kind: SuggestionKind
    detail: str | None = None


def resolve_area(area: str, entity_areas: Mapping[str, str | None], area_names: Mapping[str, str]) -> tuple[str, ...]:
    """Find the entities of an area given by id or by name.

    Args:
        area: An area id (exact match wins) or an area name (case-insensitive).
        entity_areas: Entity id to area id, where the area is the entity's own or else its device's; None or absent
            means no area.
        area_names: Area id to area name.

    Returns:
        The entity ids of the area, sorted; possibly empty.

    Raises:
        AreaLookupError: If no area matches, or several areas have that name.
    """
    if area in area_names:
        area_id = area
    else:
        matches = sorted(key for key, name in area_names.items() if name.casefold() == area.casefold())
        if not matches:
            raise AreaLookupError(f"no area '{render_text(area)}'")
        if len(matches) > 1:
            raise AreaLookupError(f"area name '{render_text(area)}' is ambiguous, use one of the ids: {matches}")
        area_id = matches[0]
    return tuple(sorted(entity for entity, owner in entity_areas.items() if owner == area_id))


def suggest(
    explicit_ids: Sequence[str],
    area_ids: Sequence[str],
    snapshots: Mapping[str, EntitySnapshot],
    granted: Collection[str] = (),
) -> tuple[Suggestion, ...]:
    """Decide what to do with every requested entity.

    Args:
        explicit_ids: Entity ids given on the command line; an unknown one is an error.
        area_ids: Entity ids resolved from an area; one without a state (disabled) is only noted.
        snapshots: States of the main instance by entity id.
        granted: Entities already granted in the satellite to compare with, if any.

    Returns:
        One suggestion per distinct id, sorted by entity id.
    """
    explicit = set(explicit_ids)
    result: dict[str, Suggestion] = {}
    for entity_id in sorted(explicit | set(area_ids)):
        result[entity_id] = _decide(entity_id, entity_id in explicit, snapshots.get(entity_id), set(granted))
    return tuple(result.values())


def _decide(entity_id: str, explicit: bool, snapshot: EntitySnapshot | None, granted: Collection[str]) -> Suggestion:
    """Decide for one entity id.

    Args:
        entity_id: The id.
        explicit: Whether it was named on the command line.
        snapshot: Its state, if the main instance has one.
        granted: Entities already granted.

    Returns:
        The suggestion.
    """
    if _ENTITY_ID.fullmatch(entity_id) is None:
        return Suggestion(entity_id=entity_id, kind=SuggestionKind.unknown_entity, detail="not a valid entity id")
    domain = entity_id.partition(".")[0]
    if domain not in _SUPPORTED_DOMAINS:
        return Suggestion(entity_id=entity_id, kind=SuggestionKind.unsupported_domain, detail=f"domain '{domain}'")
    if entity_id in granted:
        return Suggestion(entity_id=entity_id, kind=SuggestionKind.already_granted)
    if snapshot is None:
        kind = SuggestionKind.unknown_entity if explicit else SuggestionKind.no_state
        return Suggestion(entity_id=entity_id, kind=kind, detail="no such entity or no state on the main instance")
    return Suggestion(entity_id=entity_id, kind=SuggestionKind.entry, detail=snapshot.friendly_name)


def has_unknown(suggestions: Sequence[Suggestion]) -> bool:
    """Tell whether a requested entity does not exist (the command then exits non-zero).

    Args:
        suggestions: The suggestions.

    Returns:
        True if any has the kind ``unknown_entity``.
    """
    return any(s.kind is SuggestionKind.unknown_entity for s in suggestions)


def render_suggestions(
    suggestions: Sequence[Suggestion], global_config: GlobalConfig, satellite: str | None = None
) -> str:
    """Render the suggestions as a YAML list fragment.

    Args:
        suggestions: The suggestions, in the order to print.
        global_config: Used to note entries of a globally blocked domain.
        satellite: Name of the satellite the already-granted check was made against, for the comment text.

    Returns:
        Lines of ``- entity: ...`` plus ``mode: read`` and comment lines, ending with a newline; the fragment is
        accepted by the loader under ``grants:``.
    """
    lines: list[str] = ["# Suggested grants in mode read: paste under 'grants:' and add control deliberately."]
    for item in suggestions:
        shown = render_text(item.entity_id)
        detail = render_text(item.detail) if item.detail is not None else None
        match item.kind:
            case SuggestionKind.entry:
                blocked = global_config.blocks_domain(item.entity_id.partition(".")[0])
                note = "domain blocked globally, control impossible" if blocked else None
                notes = [part for part in (detail, note) if part]
                lines.append(f"- entity: {item.entity_id}" + (f"  # {'; '.join(notes)}" if notes else ""))
                lines.append("  mode: read")
            case SuggestionKind.unsupported_domain:
                lines.append(f"# skipped {shown}: unsupported {detail}")
            case SuggestionKind.already_granted:
                where = f" in satellite '{render_text(satellite)}'" if satellite is not None else ""
                lines.append(f"# skipped {shown}: already granted{where}")
            case SuggestionKind.unknown_entity:
                lines.append(f"# UNKNOWN {shown}: {detail}")
            case SuggestionKind.no_state:
                lines.append(f"# skipped {shown}: {detail}")
    return "\n".join(lines) + "\n"
