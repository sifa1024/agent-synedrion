"""Role assignment, V1 core of ADR-0004 §6.

1. Filter candidates per slot by `requires` labels.
2. Order slots by scarcity (fewest candidates first).
3. score = Q(tier) - cost_weight * cost + diversity_weight * diversity
           + prefers_weight * prefers_matched
   Q(tier) is left out for an easy subtask.
4. The user's table (`pins`) comes before the score; deterministic tie-break by agent id.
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
    leads: bool = False  # the main agent's: in the conversation with the user (ADR-0001)
    turn: int = 0  # how many slots of this role were filled before it: who is next in the table
    failed: frozenset[str] = frozenset()  # agents that could not do it
    checks: str | None = None  # the agent whose answer it checks, best done by another (ADR-0009)
    reviewed_by: str | None = None  # best an agent of another provider than this one (ADR-0006)


def build_slot(
    config: SlotConfig,
    number: int = 1,
    *,
    role: str | None = None,
    easy: bool = False,
    leads: bool = False,
    requires: Sequence[str] = (),
    checks: str | None = None,
    reviewed_by: str | None = None,
) -> Slot:
    """The `number`th place for `config`'s role. A subtask names its own `role`; an agent
    labelled with that is preferred (ADR-0004 §3).
    """
    return Slot(
        id=f"{config.role}-{number}",  # not `role`: a subtask's could be the main agent's
        role=role or config.role,
        requires=(*config.requires, *requires),
        prefers=(*config.prefers, *([f"role:{role}"] if role else [])),
        easy=easy,
        leads=leads,
        checks=checks,
        reviewed_by=reviewed_by,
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


def listed_agents(
    slot: Slot, settings: AssignmentSettings, main_agent: str | None
) -> Sequence[str]:
    """The agents the user wants in `slot`, in order. Empty if they left it open."""
    return [main_agent] if slot.leads and main_agent else settings.pins.get(slot.role, [])


def _candidates(slot: Slot, registry: Registry, listed: Sequence[str]) -> list[RegistryEntry]:
    """The agents that may fill `slot`, never empty. Only one if the user `listed` any that can:
    the one whose turn it is, or the next after it that hasn't failed.
    """
    if not registry.available():
        reasons = "; ".join(f"{e.id}: {e.unavailable_reason}" for e in registry.all())
        raise AssignmentError(f"no agent is available ({reasons or 'none are configured'})")

    # Nobody can be told that an unknown model checked their answer, whatever the table says.
    able = {
        entry.id: entry
        for entry in registry.candidates(slot.requires, known_model=slot.checks is not None)
    }
    usable = [able[agent_id] for agent_id in listed if agent_id in able]
    for offset in range(len(usable)):
        entry = usable[(slot.turn + offset) % len(usable)]
        if entry.id not in {*slot.failed, slot.checks}:
            return [entry]
    if slot.leads and listed and not usable:
        raise AssignmentError(
            f"you chose {' or '.join(map(repr, listed))} as {slot.role} (`--main` or "
            "assignment.pins), but it is not available or lacks a required label"
        )

    candidates = [entry for entry in able.values() if entry.id not in slot.failed]
    if slot.leads and candidates:
        candidates = [entry for entry in candidates if entry.can_lead]
        if not candidates:
            raise AssignmentError(
                f"nobody can be {slot.role}: no agent's model is known. Say which one yours "
                "runs (`model:` in config/registry.yaml), or choose it anyway with `--main`"
            )
    if slot.checks is not None:  # whoever wrote the answer comes last, also after the table
        candidates = [entry for entry in candidates if entry.id != slot.checks] or candidates
    if not candidates and not slot.requires:
        raise AssignmentError(f"nobody is left who can be {slot.role}")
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
    listed = {slot.id: listed_agents(slot, settings, main_agent) for slot in slots}
    candidates = {slot.id: _candidates(slot, registry, listed[slot.id]) for slot in slots}
    costs = _relative_costs(registry.available())
    providers = {entry.id: entry.provider for entry in registry.all()}
    providers_used = {providers.get(member.agent_id) for member in team}
    picked: dict[str, Assignment] = {}

    for slot in sorted(slots, key=lambda slot: len(candidates[slot.id])):
        scored = []
        other = slot.checks or slot.reviewed_by
        others = {providers.get(other)} if other else providers_used
        for entry in candidates[slot.id]:
            matched = sum(label in entry.tags() for label in slot.prefers)
            terms = {
                "quality": 0 if slot.easy else settings.tier_quality.get(entry.tier, 0),
                "cost": -settings.cost_weight * costs[entry.id],
                "diversity": settings.diversity_weight * (entry.provider not in others),
                "prefers": settings.prefers_weight * matched / max(len(slot.prefers), 1),
            }
            scored.append((-sum(terms.values()), entry.id, entry.provider, terms))
        negative_score, agent_id, provider, terms = min(scored, key=lambda item: item[:2])
        providers_used.add(provider)
        picked[slot.id] = Assignment(
            slot_id=slot.id,
            role=slot.role,
            agent_id=agent_id,
            pinned=agent_id in listed[slot.id],
            score=-negative_score,
            terms=terms,
        )
    return [picked[slot.id] for slot in slots]
