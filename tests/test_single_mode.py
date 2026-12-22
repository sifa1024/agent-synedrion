"""Single mode end to end (ADR-0005, M3.5): user -> leader -> agent -> leader -> user.

Everything goes through real A2A calls between in-process servers, with the fake backend.

- the best agent answers, and the answer carries its cost, tokens and team.
- unknown cost stays unknown; an equivalent cost stays marked as not billed.
- an agent that fails makes the question fail with a reason, and still reports the call.
- a question that takes too long is stopped; the call it was waiting for has unknown cost,
  and what earlier calls cost is still reported.
"""

import asyncio
from pathlib import Path
from uuid import uuid4

import httpx
import litellm
import pytest
from a2a.client import ClientConfig, ClientFactory
from a2a.types import Message, Part, Role, SendMessageRequest, Task, TaskState
from google.protobuf.json_format import MessageToDict

from agent_synedrion.agent.backends.base import Backend, BackendMessage, BackendReply
from agent_synedrion.agent.backends.fake import DEFAULT_USAGE, FakeBackend
from agent_synedrion.agent.card import build_agent_card
from agent_synedrion.agent.host import build_host_app
from agent_synedrion.agent.profile import build_profiles
from agent_synedrion.chat import cost_lines
from agent_synedrion.common.metadata import COST_REPORT, COST_USD, TEAM
from agent_synedrion.common.schemas import Assignment, CostReport, Price
from agent_synedrion.config import ModelEntry, Settings, load_mode, load_role
from agent_synedrion.leader.client_pool import ClientPool
from agent_synedrion.leader.modes.base import Mode
from agent_synedrion.leader.modes.single import SingleMode
from agent_synedrion.leader.registry import Registry, RegistryEntry
from agent_synedrion.leader.run import QuestionRun
from agent_synedrion.leader.server import build_leader_app, build_leader_card

TOKEN = "test-token"  # noqa: S105 -- not a real secret, just this test's fixed bearer token
CONFIG = Path(__file__).resolve().parents[1] / "config"
LEADER_URL = "http://127.0.0.1:8700"

MODELS = [
    ModelEntry(id="strong", litellm="a/x", pricing=Price(input_per_mtok=9, output_per_mtok=9)),
    ModelEntry(id="cheap", litellm="b/x", pricing=Price(input_per_mtok=1, output_per_mtok=1)),
]


@pytest.fixture(autouse=True)
def _no_price_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    def not_mapped(model: str, **_: object) -> None:
        raise litellm.exceptions.ModelNotMappedError(f"not mapped: {model}")

    monkeypatch.setattr(litellm, "get_model_info", not_mapped)


class _BrokenBackend(Backend):
    async def complete(self, *, role: str, messages: list[BackendMessage]) -> BackendReply:
        raise RuntimeError("simulated outage")


class _SlowBackend(Backend):
    async def complete(self, *, role: str, messages: list[BackendMessage]) -> BackendReply:
        await asyncio.sleep(30)
        raise AssertionError("should have been stopped")


class _SubscriptionBackend(Backend):
    async def complete(self, *, role: str, messages: list[BackendMessage]) -> BackendReply:
        return BackendReply(
            output_text="ok",
            usage=DEFAULT_USAGE,
            cost_usd=0.5,
            billed=False,
            model="m-2",
            instead_of="m-1",
        )


class _EveryAgentInTurn(Mode):
    """Asks every agent the question, one after the other."""

    async def run(self, *, question: str, run: QuestionRun) -> str:
        role = load_role(CONFIG / "roles", "answerer")
        for agent_id in ("cheap", "strong"):
            assignment = Assignment(
                slot_id=agent_id, role=role.id, agent_id=agent_id, pinned=False, score=0, terms={}
            )
            await run.call(assignment, role, text=question)
        return "done"


def _single_mode() -> Mode:
    return SingleMode(
        load_mode(CONFIG / "modes", "single"),
        {"answerer": load_role(CONFIG / "roles", "answerer")},
    )


async def _ask(
    settings: Settings, backends: dict[str, Backend], *, mode: Mode | None = None
) -> Task:
    """Asks the leader one question, with an agent host serving `backends` behind it."""
    cards = {
        profile.id: build_agent_card(
            profile, base_url=f"{settings.agent_host.base_url}/agents/{profile.id}/"
        )
        for profile in build_profiles([model for model in MODELS if model.id in backends])
    }
    host = build_host_app({name: (cards[name], backends[name]) for name in backends}, token=TOKEN)
    registry = Registry(
        [
            RegistryEntry(
                id=name,
                base_url=card.supported_interfaces[0].url,
                trust="internal",
                token_env=None,
                labels_add=(),
                available=True,
                unavailable_reason=None,
                card=card,
            )
            for name, card in cards.items()
        ]
    )
    leader = build_leader_app(
        mode or _single_mode(),
        registry,
        ClientPool(registry, internal_token=TOKEN, transport=httpx.ASGITransport(app=host)),
        settings,
        base_url=LEADER_URL,
        token=TOKEN,
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=leader), headers={"authorization": f"Bearer {TOKEN}"}
    ) as httpx_client:
        config = ClientConfig(streaming=False, httpx_client=httpx_client)
        card = build_leader_card(base_url=LEADER_URL)
        async with ClientFactory(config).create(card) as client:
            message = Message(
                message_id=str(uuid4()), role=Role.ROLE_USER, parts=[Part(text="why?")]
            )
            request = SendMessageRequest(message=message)
            responses = [response async for response in client.send_message(request)]
    return responses[-1].task


async def test_best_agent_answers_with_cost_and_team(settings: Settings) -> None:
    task = await _ask(
        settings,
        {
            "strong": FakeBackend({"answerer": "because"}, cost_usd=0.002),
            "cheap": FakeBackend({"answerer": "dunno"}, cost_usd=0.001),
        },
    )

    assert task.status.state == TaskState.TASK_STATE_COMPLETED
    [artifact] = task.artifacts
    assert artifact.parts[0].text == "because"

    metadata = MessageToDict(artifact.metadata)
    report = CostReport.model_validate(metadata[COST_REPORT])
    [call] = report.calls
    assert metadata[COST_USD] == report.total_usd == 0.002
    assert (call.agent_id, call.role, call.usage, call.billed) == (
        "strong",
        "answerer",
        DEFAULT_USAGE,
        True,
    )
    [member] = metadata[TEAM]
    assert member["agent_id"] == "strong"
    assert member["terms"].keys() == {"quality", "cost", "diversity", "prefers"}


async def test_unknown_cost_stays_unknown(settings: Settings) -> None:
    task = await _ask(settings, {"strong": FakeBackend(cost_usd=None)})

    metadata = MessageToDict(task.artifacts[0].metadata)
    assert metadata[COST_USD] is None
    assert CostReport.model_validate(metadata[COST_REPORT]).total_usd is None


async def test_equivalent_cost_is_marked_not_billed(settings: Settings) -> None:
    task = await _ask(settings, {"strong": _SubscriptionBackend()})

    metadata = MessageToDict(task.artifacts[0].metadata)
    [call] = CostReport.model_validate(metadata[COST_REPORT]).calls
    assert (call.cost_usd, call.billed) == (0.5, False)
    assert (call.model, call.instead_of) == ("m-2", "m-1")


async def test_failing_agent_fails_the_question_with_a_reason(settings: Settings) -> None:
    task = await _ask(settings, {"strong": _BrokenBackend()})

    assert task.status.state == TaskState.TASK_STATE_FAILED
    reason = task.status.message.parts[0].text
    assert "strong" in reason
    assert "simulated outage" in reason
    metadata = MessageToDict(task.status.message.metadata)
    [call] = CostReport.model_validate(metadata[COST_REPORT]).calls
    assert call.cost_usd is None


async def test_question_timeout_stops_the_question(settings: Settings) -> None:
    settings.limits.question_timeout_s = 0.2
    task = await _ask(settings, {"strong": _SlowBackend()})

    assert task.status.state == TaskState.TASK_STATE_FAILED
    assert "question_timeout_s" in task.status.message.parts[0].text
    report = CostReport.model_validate(MessageToDict(task.status.message.metadata)[COST_REPORT])
    [call] = report.calls
    assert (call.agent_id, call.cost_usd, report.total_usd) == ("strong", None, None)
    assert cost_lines(report)[0] == "Cost: unknown"


async def test_interrupted_call_does_not_hide_what_others_cost(settings: Settings) -> None:
    settings.limits.question_timeout_s = 1
    backends = {"cheap": FakeBackend(cost_usd=0.002), "strong": _SlowBackend()}
    task = await _ask(settings, backends, mode=_EveryAgentInTurn())

    report = CostReport.model_validate(MessageToDict(task.status.message.metadata)[COST_REPORT])
    assert [call.cost_usd for call in report.calls] == [0.002, None]
    assert cost_lines(report)[0] == "Cost: $0.0020 + unknown"
