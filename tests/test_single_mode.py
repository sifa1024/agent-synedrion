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

import litellm
import pytest
from a2a.types import Task, TaskState
from google.protobuf.json_format import MessageToDict
from in_process import ask_leader

from agent_synedrion.agent.backends.base import Backend, BackendMessage, BackendReply
from agent_synedrion.agent.backends.fake import DEFAULT_USAGE, FakeBackend
from agent_synedrion.chat import cost_lines
from agent_synedrion.common.metadata import COST_REPORT, COST_USD, TEAM
from agent_synedrion.common.schemas import Assignment, CostReport, Price
from agent_synedrion.config import ModelEntry, Settings, load_mode, load_role
from agent_synedrion.leader.modes.base import Mode
from agent_synedrion.leader.modes.single import SingleMode
from agent_synedrion.leader.run import QuestionRun

CONFIG = Path(__file__).resolve().parents[1] / "config"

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
            await run.call(assignment, role, text=question, step=agent_id)
        return "done"


def _single_mode() -> Mode:
    return SingleMode(
        load_mode(CONFIG / "modes", "single"),
        {"answerer": load_role(CONFIG / "roles", "answerer")},
    )


async def _ask(
    settings: Settings, backends: dict[str, Backend], *, mode: Mode | None = None
) -> Task:
    models = [model for model in MODELS if model.id in backends]
    return await ask_leader(settings, models, backends, mode or _single_mode())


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
