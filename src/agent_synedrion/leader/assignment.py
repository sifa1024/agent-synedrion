"""Role assignment, V1 core of ADR-0004 §6.

1. Filter candidates per slot by `requires` labels.
2. Order slots by scarcity (fewest candidates first).
3. score = Q(tier) - cost_weight * cost + diversity_weight * diversity
           + prefers_weight * prefers_matched
   Q(tier) is left out for an easy subtask.
4. Apply user pins first; deterministic tie-break by agent id.
5. Return assignments with their score breakdown.

Deferred to V2: effort presets (tier_preferred term), conflict / reuse / capacity rules.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from agent_synedrion.common.schemas import Assignment
from agent_synedrion.config import AssignmentSettings, SlotConfig
from agent_synedrion.leader.errors import AssignmentError
from agent_synedrion.leader.registry import Registry, RegistryEntry


@dataclass(frozen=True)
class Slot:
    """One place in the team, to be filled by one agent."""

    id: str
    role: str
    requires: tuple[str, ...] = ()
    prefers: tuple[str, ...] = ()
    easy: bool = False  # quality doesn't count, so a cheap agent wins (ADR-0004, M4)
    leads: bool = False  # plans, merges or answers alone: what the main agent does (ADR-0001)
    with_user: bool = False  # works in the conversation with the user, not in one of its own
    failed: frozenset[str] = frozenset()  # agents that could not do it


def build_slot(
    config: SlotConfig,
    number: int = 1,
    *,
    easy: bool = False,
    leads: bool = False,
    with_user: bool = False,
    requires: Sequence[str] = (),
) -> Slot:
    """The `number`th place for `config`'s role. Whoever leads works in the conversation with
    the user.
    """
    return Slot(
        id=f"{config.role}-{number}",
        role=config.role,
        requires=(*config.requires, *requires),
        prefers=tuple(config.prefers),
        easy=easy,
        leads=leads,
        with_user=with_user or leads,
    )


def _relative_costs(entries: Sequence[RegistryEntry]) -> dict[str, float]:
    """Each agent's price from 0 (free) to 1 (the most expensive here, or unknown)."""
    blended = {entry.id: entry.price.blended_per_mtok for entry in entries if entry.price}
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


def _candidates(slot: Slot, registry: Registry, pinned: str | None) -> list[RegistryEntry]:
    """The agents that may fill `slot`, never empty. A pin narrows them to one."""
    if not registry.available():
        reasons = "; ".join(f"{e.id}: {e.unavailable_reason}" for e in registry.all())
        raise AssignmentError(f"no agent is available ({reasons or 'none are configured'})")

    candidates = [e for e in registry.candidates(list(slot.requires)) if e.id not in slot.failed]
    if pinned is not None:
        candidates = [entry for entry in candidates if entry.id == pinned]
        if not candidates:
            raise AssignmentError(
                f"you chose {pinned!r} as {slot.role} (`--main` or assignment.pins), but it is "
                "not available or lacks a required label"
            )
    elif slot.leads and candidates:
        candidates = [entry for entry in candidates if entry.can_lead]
        if not candidates:
            raise AssignmentError(
                f"nobody can be {slot.role}: no agent's model is known. Say which one yours "
                "runs (`model:` in config/registry.yaml), or choose it anyway with `--main`"
            )
    if not candidates:
        raise AssignmentError(
            f"the {slot.role} slot needs an agent labelled {', '.join(slot.requires)}, and no "
            "available agent has that. Add it with `labels_add` if one of yours qualifies."
        )
    return candidates


def assign(
    slots: Sequence[Slot],
    registry: Registry,
    settings: AssignmentSettings,
    *,
    team: Sequence[Assignment] = (),
    main_agent: str | None = None,
) -> list[Assignment]:
    """One agent per slot, in the order `slots` were given. `team` is who was picked for this
    question before; `main_agent` fills every slot that leads, whatever the settings say. An
    agent that failed in a slot isn't chosen for it again, not even if the user chose it.
    """
    pins: dict[str, str | None] = {}
    for slot in slots:
        pin = main_agent if slot.leads and main_agent else settings.pins.get(slot.role)
        pins[slot.id] = None if pin in slot.failed else pin
    candidates = {slot.id: _candidates(slot, registry, pins[slot.id]) for slot in slots}
    costs = _relative_costs(registry.available())
    providers_used = {
        entry.provider for member in team if (entry := registry.by_id(member.agent_id))
    }
    picked: dict[str, Assignment] = {}

    for slot in sorted(slots, key=lambda slot: len(candidates[slot.id])):
        scored = []
        for entry in candidates[slot.id]:
            matched = sum(label in entry.tags() for label in slot.prefers)
            terms = {
                "quality": 0 if slot.easy else settings.tier_quality.get(entry.tier, 0),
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
            pinned=pins[slot.id] is not None,
            score=-negative_score,
            terms=terms,
        )
    return [picked[slot.id] for slot in slots]
