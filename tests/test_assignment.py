"""Assignment: which agent fills which slot (ADR-0004 §6, M3.5).

- a required label with no candidate stops with an actionable message
- scarce slots are filled first
- pins override scoring, but not a required label
- an agent that failed in a slot isn't chosen for it again, pinned or not
- the same inputs always produce the same team (determinism)
- with models from two providers, the team uses both (diversity)
- price counts: relative to the dearest agent, 0 for local, highest for unknown
- an external agent leads like any other once the user named its model. Without that it only
  works on subtasks, unless the user pins it.
- a price on a card that isn't a valid amount is unknown, not free
"""

from dataclasses import replace

import pytest
from a2a.types import AgentCapabilities, AgentCard, AgentExtension, AgentSkill

from agent_synedrion.common.metadata import PRICING_EXTENSION_URI
from agent_synedrion.config import Settings
from agent_synedrion.leader.assignment import Slot, assign
from agent_synedrion.leader.errors import AssignmentError
from agent_synedrion.leader.registry import Registry, RegistryEntry


def _agent(
    agent_id: str,
    *tags: str,
    price: float | None = None,
    available: bool = True,
    labels_add: tuple[str, ...] = (),
) -> RegistryEntry:
    extensions = []
    if price is not None:
        params = {"input_per_mtok": price, "output_per_mtok": price}
        extensions.append(AgentExtension(uri=PRICING_EXTENSION_URI, params=params))
    card = AgentCard(
        name=agent_id,
        skills=[AgentSkill(id=agent_id, tags=list(tags))],
        capabilities=AgentCapabilities(extensions=extensions),
    )
    return RegistryEntry(
        id=agent_id,
        base_url="http://127.0.0.1/",
        trust="internal",
        token_env=None,
        labels_add=labels_add,
        available=available,
        unavailable_reason=None if available else "connection refused",
        card=card if available else None,
    )


def _team(slots: list[Slot], agents: list[RegistryEntry], settings: Settings) -> dict[str, str]:
    team = assign(slots, Registry(agents), settings.assignment)
    assert [assignment.slot_id for assignment in team] == [slot.id for slot in slots]
    return {assignment.slot_id: assignment.agent_id for assignment in team}


def test_missing_required_label_is_actionable(settings: Settings) -> None:
    slot = Slot(id="expert-1", role="expert", requires=("tool:web-search",))
    with pytest.raises(AssignmentError, match="expert slot needs an agent labelled tool:web-sea"):
        _team([slot], [_agent("a", "tier:frontier")], settings)


def test_no_available_agent_says_why(settings: Settings) -> None:
    with pytest.raises(AssignmentError, match="a: connection refused"):
        _team([Slot(id="w", role="worker")], [_agent("a", available=False)], settings)


def test_scarce_slot_is_filled_first(settings: Settings) -> None:
    """Both slots score `only-json` best through diversity. The slot that can use nothing
    else must get it; the other slot then prefers the provider not used yet.
    """
    slots = [
        Slot(id="any", role="worker"),
        Slot(id="strict", role="planner", requires=("cap:json",)),
    ]
    agents = [
        _agent("only-json", "cap:json", "tier:standard", "provider:a", price=1),
        _agent("other", "tier:standard", "provider:b", price=1.2),
    ]
    assert _team(slots, agents, settings) == {"any": "other", "strict": "only-json"}


def test_pin_overrides_score(settings: Settings) -> None:
    settings.assignment.pins["worker"] = "weak"
    agents = [_agent("strong", "tier:frontier", price=1), _agent("weak", "tier:fast", price=1)]

    [assignment] = assign([Slot(id="w", role="worker")], Registry(agents), settings.assignment)

    assert assignment.agent_id == "weak"
    assert assignment.pinned


@pytest.mark.parametrize("pinned", [True, False])
def test_failed_agent_is_not_chosen_again(settings: Settings, pinned: bool) -> None:
    settings.assignment.pins = {"worker": "strong"} if pinned else {}
    agents = [_agent("strong", "tier:frontier", price=1), _agent("weak", "tier:fast", price=1)]
    slot = Slot(id="w", role="worker", failed=frozenset({"strong"}))

    [assignment] = assign([slot], Registry(agents), settings.assignment)

    assert (assignment.agent_id, assignment.pinned) == ("weak", False)


def test_pin_does_not_override_a_required_label(settings: Settings) -> None:
    settings.assignment.pins["planner"] = "plain"
    slot = Slot(id="p", role="planner", requires=("cap:json",))
    with pytest.raises(AssignmentError, match="plain"):
        _team([slot], [_agent("plain"), _agent("json", "cap:json")], settings)


def test_same_inputs_same_team(settings: Settings) -> None:
    agents = [_agent(name, "tier:standard", price=1) for name in ("c", "a", "b")]
    slot = Slot(id="w", role="worker")

    assert _team([slot], agents, settings) == {"w": "a"}
    assert _team([slot], agents[::-1], settings) == {"w": "a"}


def test_team_spreads_across_providers(settings: Settings) -> None:
    slots = [Slot(id="w1", role="worker"), Slot(id="w2", role="worker")]
    agents = [
        _agent("a1", "tier:standard", "provider:a", price=1),
        _agent("a2", "tier:standard", "provider:a", price=1),
        _agent("b1", "tier:standard", "provider:b", price=1.2),
    ]
    assert _team(slots, agents, settings) == {"w1": "a1", "w2": "b1"}


@pytest.mark.parametrize(
    ("agent", "expected"),
    [
        (_agent("x", "tier:standard", price=5), -0.25),
        (_agent("x", "tier:local"), 0),
        (_agent("x", "tier:standard", labels_add=("tier:local",)), 0),
        (_agent("x", "tier:standard"), -0.5),
        (_agent("x", "tier:standard", price=-5), -0.5),
    ],
    ids=["half-the-dearest", "local", "labelled-local-by-user", "unknown", "invalid"],
)
def test_cost_term(settings: Settings, agent: RegistryEntry, expected: float) -> None:
    settings.assignment.pins["worker"] = "x"
    registry = Registry([agent, _agent("dearest", "tier:frontier", price=10)])

    [assignment] = assign([Slot(id="w", role="worker")], registry, settings.assignment)

    assert assignment.terms["cost"] == pytest.approx(expected)
    assert assignment.score == pytest.approx(sum(assignment.terms.values()))


def _external(agent_id: str, *, model: str | None) -> RegistryEntry:
    agent = _agent(agent_id, labels_add=("tier:frontier", "provider:x"))
    return replace(agent, trust="external", named_model=model)


def test_external_agent_leads_once_its_model_is_named(settings: Settings) -> None:
    own = _agent("own", "tier:fast", price=1)
    slots = [Slot(id="p", role="planner", leads=True), Slot(id="w", role="worker")]

    assert _team(slots, [own, _external("theirs", model="m")], settings)["p"] == "theirs"
    unknown = _external("theirs", model=None)
    assert _team(slots, [own, unknown], settings) == {"p": "own", "w": "theirs"}

    settings.assignment.pins = {"planner": "theirs"}
    assert _team(slots, [own, unknown], settings)["p"] == "theirs"


def test_nobody_can_lead_says_what_to_do(settings: Settings) -> None:
    with pytest.raises(AssignmentError, match=r"config/registry\.yaml.*--main"):
        _team(
            [Slot(id="p", role="planner", leads=True)], [_external("theirs", model=None)], settings
        )
