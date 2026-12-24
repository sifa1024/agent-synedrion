"""Assignment: which agent fills which slot (ADR-0004 §6, M3.5).

- a required label with no candidate stops with an actionable message
- scarce slots are filled first
- the user's table (`pins`) comes before the score: one agent, or several that take turns in
  that order. An agent that failed in a slot isn't chosen for it again: the next in the table is,
  and after the last one the best score
- the table doesn't override a required label or give work to an agent that isn't available. A
  subtask then goes to the next one; a main agent the user chose is not replaced
- an answer is checked by somebody else than who wrote it, best from another provider; the writer
  itself comes last, also after the table (ADR-0009)
- an agent tagged with the role of a subtask is preferred for it
- the same inputs always produce the same team (determinism)
- with models from two providers, the team uses both (diversity). All workers come from another
  provider than the main agent, which reviews their work, unless that costs too much quality or
  the table says otherwise (ADR-0006, M4.7)
- price counts: relative to the dearest agent, 0 for local, highest for unknown
- an external agent leads like any other once the user named its model. Without that it only
  works on subtasks, unless the user pins it as the main agent. It never checks an answer.
- a price on a card that isn't a valid amount is unknown, not free
"""

from dataclasses import replace

import pytest
from a2a.types import AgentCapabilities, AgentCard, AgentExtension, AgentSkill

from agent_synedrion.common.metadata import PRICING_EXTENSION_URI
from agent_synedrion.common.schemas import Assignment
from agent_synedrion.config import Settings, SlotConfig
from agent_synedrion.leader.assignment import Slot, assign, build_slot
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
        Slot(id="strict", role="main", requires=("cap:json",)),
    ]
    agents = [
        _agent("only-json", "cap:json", "tier:standard", "provider:a", price=1),
        _agent("other", "tier:standard", "provider:b", price=1.2),
    ]
    assert _team(slots, agents, settings) == {"any": "other", "strict": "only-json"}


def test_pin_overrides_score(settings: Settings) -> None:
    settings.assignment.pins["worker"] = ["weak"]
    agents = [_agent("strong", "tier:frontier", price=1), _agent("weak", "tier:fast", price=1)]

    [assignment] = assign([Slot(id="w", role="worker")], Registry(agents), settings.assignment)

    assert assignment.agent_id == "weak"
    assert assignment.pinned


@pytest.mark.parametrize("pinned", [True, False])
def test_failed_agent_is_not_chosen_again(settings: Settings, pinned: bool) -> None:
    settings.assignment.pins = {"worker": ["strong"]} if pinned else {}
    agents = [_agent("strong", "tier:frontier", price=1), _agent("weak", "tier:fast", price=1)]
    slot = Slot(id="w", role="worker", failed=frozenset({"strong"}))

    [assignment] = assign([slot], Registry(agents), settings.assignment)

    assert (assignment.agent_id, assignment.pinned) == ("weak", False)


def test_pin_does_not_override_a_required_label(settings: Settings) -> None:
    settings.assignment.pins = {"main": ["plain"], "worker": ["plain"]}
    agents = [_agent("plain"), _agent("json", "cap:json")]
    main = Slot(id="m", role="main", requires=("cap:json",), leads=True)
    worker = Slot(id="w", role="worker", requires=("cap:json",))

    with pytest.raises(AssignmentError, match="plain"):
        _team([main], agents, settings)
    assert _team([worker], agents, settings) == {"w": "json"}


@pytest.mark.parametrize(
    ("turn", "failed", "expected"),
    [
        (0, "", "b"),
        (1, "", "a"),
        (2, "", "c"),
        (3, "", "b"),
        (0, "b", "a"),  # the next one in the list
        (3, "b", "a"),
        (2, "c", "b"),  # after the last comes the first
        (1, "ac", "b"),
        (0, "abc", "best"),  # nobody left: the score decides
    ],
)
def test_listed_agents_take_turns_and_replace_each_other(
    settings: Settings, turn: int, failed: str, expected: str
) -> None:
    settings.assignment.pins["worker"] = ["b", "a", "gone", "c"]
    agents = [_agent(name, "tier:fast", price=1) for name in "abc"]
    agents += [_agent("best", "tier:frontier", price=1), _agent("gone", available=False)]
    slot = Slot(id="w", role="worker", turn=turn, failed=frozenset(failed))

    [assignment] = assign([slot], Registry(agents), settings.assignment)

    assert (assignment.agent_id, assignment.pinned) == (expected, expected != "best")


def test_nobody_listed_is_available(settings: Settings) -> None:
    settings.assignment.pins = {"main": ["gone", "away"], "worker": ["gone", "away"]}
    agents = [_agent("gone", available=False), _agent("away", available=False), _agent("here")]

    assert _team([Slot(id="w", role="worker")], agents, settings) == {"w": "here"}
    with pytest.raises(AssignmentError, match="'gone' or 'away' as main"):
        _team([Slot(id="m", role="main", leads=True)], agents, settings)


def test_agent_tagged_with_the_role_is_preferred(settings: Settings) -> None:
    config = SlotConfig(role="worker", requires=[], prefers=[])
    agents = [_agent("a"), _agent("b", "role:researcher")]

    assert _team([build_slot(config, role="researcher")], agents, settings) == {"worker-1": "b"}
    assert _team([build_slot(config, role="programmer")], agents, settings) == {"worker-1": "a"}


@pytest.mark.parametrize(
    ("pins", "failed", "expected"),
    [
        ([], "", "other"),  # another provider, though `same` is as good and `writer` better
        (["same"], "", "same"),  # the user's table comes first
        (["writer", "same"], "", "same"),  # but whoever wrote it comes last there too
        (["writer"], "", "other"),
        ([], "other", "same"),
        ([], "other same", "writer"),  # better than no check
    ],
)
def test_answer_is_checked_by_somebody_else(
    settings: Settings, pins: list[str], failed: str, expected: str
) -> None:
    settings.assignment.pins = {"verifier": pins} if pins else {}
    agents = [
        _agent("writer", "tier:frontier", "provider:a", price=1),
        _agent("same", "tier:standard", "provider:a", price=1),
        _agent("other", "tier:standard", "provider:b", price=1),
    ]
    slot = Slot(id="v", role="verifier", checks="writer", failed=frozenset(failed.split()))
    team = [
        Assignment(slot_id="m", role="main", agent_id="writer", pinned=False, score=0, terms={})
    ]
    team += [
        team[0].model_copy(update={"slot_id": "w", "agent_id": "other"})
    ]  # it worked on it too

    [assignment] = assign([slot], Registry(agents), settings.assignment, team=team)

    assert assignment.agent_id == expected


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
    ("tier", "pins", "expected"),
    [
        ("tier:standard", [], "other"),
        ("tier:standard", ["main"], "main"),
        ("tier:unclassified", [], "main"),  # too weak for a hard subtask
    ],
)
def test_workers_come_from_another_provider_than_the_main_agent(
    settings: Settings, tier: str, pins: list[str], expected: str
) -> None:
    settings.assignment.pins = {"worker": pins} if pins else {}
    config = SlotConfig(role="worker", requires=[], prefers=[])
    slots = [build_slot(config, number, reviewed_by="main") for number in (1, 2)]
    agents = [
        _agent("main", "tier:standard", "provider:a", price=1),
        _agent("other", tier, "provider:b", price=1.2),
    ]

    assert _team(slots, agents, settings) == {"worker-1": expected, "worker-2": expected}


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
    settings.assignment.pins["worker"] = ["x"]
    registry = Registry([agent, _agent("dearest", "tier:frontier", price=10)])

    [assignment] = assign([Slot(id="w", role="worker")], registry, settings.assignment)

    assert assignment.terms["cost"] == pytest.approx(expected)
    assert assignment.score == pytest.approx(sum(assignment.terms.values()))


def _external(agent_id: str, *, model: str | None) -> RegistryEntry:
    agent = _agent(agent_id, labels_add=("tier:frontier", "provider:x"))
    return replace(agent, trust="external", named_model=model)


def test_external_agent_leads_once_its_model_is_named(settings: Settings) -> None:
    own = _agent("own", "tier:fast", price=1)
    slots = [Slot(id="p", role="main", leads=True), Slot(id="w", role="worker")]

    assert _team(slots, [own, _external("theirs", model="m")], settings)["p"] == "theirs"
    unknown = _external("theirs", model=None)
    assert _team(slots, [own, unknown], settings) == {"p": "own", "w": "theirs"}

    settings.assignment.pins = {"main": ["theirs"]}
    assert _team(slots, [own, unknown], settings)["p"] == "theirs"


def test_unknown_model_checks_no_answer(settings: Settings) -> None:
    slot = Slot(id="v", role="verifier", checks="own")
    agents = [_agent("own"), _agent("other", "tier:fast", price=1), _external("theirs", model=None)]

    assert _team([slot], agents, settings) == {"v": "other"}
    settings.assignment.pins = {"verifier": ["theirs"]}
    assert _team([slot], agents, settings) == {"v": "other"}
    with pytest.raises(AssignmentError, match="nobody is left who can be verifier"):
        _team([Slot(id="v", role="verifier", checks="theirs")], agents[2:], settings)


def test_nobody_can_lead_says_what_to_do(settings: Settings) -> None:
    with pytest.raises(AssignmentError, match=r"config/registry\.yaml.*--main"):
        _team([Slot(id="p", role="main", leads=True)], [_external("theirs", model=None)], settings)
