"""What the servers keep in memory doesn't grow with every question (ADR-0001, M4.9).

- an agent forgets the conversation of a worker or a verifier once its question is over. The one
  with the user stays
- the leader says which is which
- a finished task can be fetched for a while, and is then dropped with everything in it
"""

import asyncio
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest
from a2a.client import Client, ClientConfig, ClientFactory
from a2a.types import AgentCard, GetTaskRequest
from a2a.utils.errors import TaskNotFoundError

from agent_synedrion.a2a import server
from agent_synedrion.a2a.client import run_task
from agent_synedrion.agent.backends.base import Backend, BackendMessage, BackendReply
from agent_synedrion.agent.backends.fake import DEFAULT_USAGE
from agent_synedrion.agent.card import build_agent_card
from agent_synedrion.agent.host import build_host_app
from agent_synedrion.agent.profile import build_profiles
from agent_synedrion.common.schemas import Price
from agent_synedrion.config import ModelEntry, RoleConfig, Settings
from agent_synedrion.leader.assignment import Slot
from agent_synedrion.leader.client_pool import ClientPool, ClientReply
from agent_synedrion.leader.conversation import Conversation
from agent_synedrion.leader.registry import Registry, RegistryEntry
from agent_synedrion.leader.run import QuestionRun

TOKEN = "test-token"  # noqa: S105 -- not a real secret, just this test's fixed bearer token
BASE_URL = "http://127.0.0.1:8701/agents/a/"


class _RepeatsWhatItSees(Backend):
    async def complete(self, *, role: str, messages: list[BackendMessage]) -> BackendReply:
        seen = " | ".join(message.content for message in messages if message.role == "user")
        return BackendReply(output_text=seen, usage=DEFAULT_USAGE, cost_usd=0.0)


class _NotingPool(ClientPool):
    """Notes until when each role's conversation is kept."""

    def __init__(self, registry: Registry, **options: Any) -> None:
        super().__init__(registry, **options)
        self.kept_until: dict[str, float | None] = {}

    async def send(self, agent_id: str, **call: Any) -> ClientReply:
        self.kept_until[call["role"]] = call["keep_until"]
        return await super().send(agent_id, **call)


def _host() -> tuple[AgentCard, httpx.ASGITransport]:
    price = Price(input_per_mtok=1, output_per_mtok=1)
    [profile] = build_profiles([ModelEntry(id="a", litellm="acme/x", pricing=price)])
    card = build_agent_card(profile, base_url=BASE_URL)
    host = build_host_app({"a": (card, _RepeatsWhatItSees())}, token=TOKEN)
    return card, httpx.ASGITransport(app=host)


def _pool() -> tuple[Registry, _NotingPool]:
    card, transport = _host()
    entry = RegistryEntry(id="a", base_url=BASE_URL, trust="internal", available=True, card=card)
    registry = Registry([entry])
    return registry, _NotingPool(registry, internal_token=TOKEN, transport=transport)


async def test_only_the_conversation_with_the_user_is_kept() -> None:
    _registry, pool = _pool()

    async def say(text: str, *, to: str, until: float | None) -> str:
        reply = await pool.send(
            "a", context_id=to, role="r", role_prompt="p", text=text, timeout=5, keep_until=until
        )
        return reply.output_text

    soon = time.time() + 0.3
    await say("one", to="user", until=None)
    await say("one", to="worker", until=soon)
    assert await say("two", to="worker", until=soon) == "one | two"  # its question goes on

    await asyncio.sleep(soon - time.time() + 0.01)

    assert await say("two", to="user", until=None) == "one | two"
    assert await say("three", to="worker", until=soon) == "three"


async def test_leader_says_how_long_a_conversation_is_needed(settings: Settings) -> None:
    async def ignore(_step: str) -> None:
        pass

    async def nobody_to_ask(_text: str) -> bool:
        raise AssertionError

    registry, pool = _pool()
    before = time.time()
    run = QuestionRun(
        registry=registry,
        client_pool=pool,
        settings=settings,
        conversation=Conversation("c"),
        on_progress=ignore,
        ask_user=nobody_to_ask,
    )
    for assignment in run.assign(
        [Slot(id="m", role="main", leads=True), Slot(id="w", role="worker")]
    ):
        role = RoleConfig(id=assignment.role, description="d", for_subtasks=False, prompt="p")
        await run.call(assignment, role, text="?", step="s")

    assert pool.kept_until["main"] is None
    until = pool.kept_until["worker"]
    assert until is not None
    assert until - before == pytest.approx(settings.limits.question_timeout_s, abs=1)


@asynccontextmanager
async def _client() -> AsyncIterator[tuple[AgentCard, httpx.AsyncClient, Client]]:
    card, transport = _host()
    headers = {"authorization": f"Bearer {TOKEN}"}
    async with httpx.AsyncClient(transport=transport, headers=headers) as httpx_client:
        yield (
            card,
            httpx_client,
            ClientFactory(ClientConfig(httpx_client=httpx_client)).create(card),
        )


@pytest.mark.parametrize("keep_s", [600, 0])
async def test_finished_task_is_dropped_after_a_while(
    monkeypatch: pytest.MonkeyPatch, keep_s: float
) -> None:
    monkeypatch.setattr(server, "_KEEP_ENDED_TASKS_S", keep_s)
    async with _client() as (card, httpx_client, client):
        first, _second = [
            await run_task(
                card,
                text,
                context_id="c",
                metadata={},
                httpx_client=httpx_client,
                cancel_timeout_s=1,
            )
            for text in ("one", "two")
        ]
        if keep_s:
            assert (await client.get_task(GetTaskRequest(id=first.id))).artifacts
        else:
            with pytest.raises(TaskNotFoundError):
                await client.get_task(GetTaskRequest(id=first.id))
