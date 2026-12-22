"""Role assignment, V1 core of ADR-0004 §6.

1. Filter candidates per slot by `requires` labels.
2. Order slots by scarcity (fewest candidates first).
3. score = Q(tier) - cost_weight * cost + diversity_weight * diversity
           + prefers_weight * prefers_matched
4. Apply user pins first; deterministic tie-break by agent id.
5. Return assignments with their score breakdown.

Deferred to V2: effort presets (tier_preferred term), conflict / reuse / capacity rules.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from agent_synedrion.common.schemas import Assignment, Price
from agent_synedrion.common.settings import AssignmentSettings
from agent_synedrion.leader.errors import AssignmentError
from agent_synedrion.leader.registry import Registry, RegistryEntry


@dataclass(frozen=True)
class Slot:
    """One place in the team, to be filled by one agent."""

    id: str
    role: str
    requires: tuple[str, ...] = ()
    prefers: tuple[str, ...] = ()


def _blended(price: Price) -> float:
    return (3 * price.input_per_mtok + price.output_per_mtok) / 4  # ADR-0004 §2


def _relative_costs(entries: Sequence[RegistryEntry]) -> dict[str, float]:
    """Each agent's price from 0 (free) to 1 (the most expensive here, or unknown)."""
    blended = {entry.id: _blended(entry.price) for entry in entries if entry.price is not None}
    highest = max(blended.values(), default=0)
    costs: dict[str, float] = {}
    for entry in entries:
        if entry.tier == "local":
            costs[entry.id] = 0
        elif entry.id not in blended:
            costs[entry.id] = 1
        else:
            costs[entry.id] = blended[entry.id] / highest if highest else 0
    return costs


def _candidates(slot: Slot, registry: Registry, pins: dict[str, str]) -> list[RegistryEntry]:
    """The agents that may fill `slot`, never empty. A pin narrows them to one."""
    available = [entry for entry in registry.all() if entry.available]
    if not available:
        reasons = "; ".join(f"{e.id}: {e.unavailable_reason}" for e in registry.all())
        raise AssignmentError(f"no agent is available ({reasons or 'none are configured'})")

    candidates = registry.candidates(list(slot.requires))
    if slot.role in pins:
        candidates = [entry for entry in candidates if entry.id == pins[slot.role]]
        if not candidates:
            raise AssignmentError(
                f"assignment.pins sends {slot.role} to {pins[slot.role]!r}, which is not "
                f"available or lacks a required label"
            )
    if not candidates:
        raise AssignmentError(
            f"the {slot.role} slot needs an agent labelled {', '.join(slot.requires)}, and no "
            "available agent has that. Add it with `labels_add` if one of yours qualifies."
        )
    return candidates


def assign(
    slots: Sequence[Slot], registry: Registry, settings: AssignmentSettings
) -> list[Assignment]:
    """One agent per slot, in the order `slots` were given."""
    candidates = {slot.id: _candidates(slot, registry, settings.pins) for slot in slots}
    costs = _relative_costs([entry for entry in registry.all() if entry.available])
    providers_used: set[str | None] = set()
    picked: dict[str, Assignment] = {}

    for slot in sorted(slots, key=lambda slot: len(candidates[slot.id])):
        scored = []
        for entry in candidates[slot.id]:
            matched = sum(label in entry.tags() for label in slot.prefers)
            terms = {
                "quality": settings.tier_quality.get(entry.tier, 0),
                "cost": -settings.cost_weight * costs[entry.id],
                "diversity": settings.diversity_weight * (entry.provider not in providers_used),
                "prefers": settings.prefers_weight * matched / max(len(slot.prefers), 1),
            }
            scored.append((-sum(terms.values()), entry.id, entry.provider, terms))
        negative_score, agent_id, provider, terms = min(scored, key=lambda item: item[:2])
        providers_used.add(provider)
        picked[slot.id] = Assignment(
            slot_id=slot.id,
            role=slot.role,
            agent_id=agent_id,
            pinned=slot.role in settings.pins,
            score=-negative_score,
            terms=terms,
        )
    return [picked[slot.id] for slot in slots]
