"""No paid request starts after the leader has stopped waiting for it (ADR-0003).

- an agent stops retrying when the leader gives up on the call.
- a call still queued behind another one at that point never starts.
- when the question's own time runs out first, that is what counts.
"""

import asyncio
from collections.abc import Callable

import httpx
import pytest

from agent_synedrion.agent.backends.base import Backend, BackendMessage, BackendReply
from agent_synedrion.agent.backends.fake import DEFAULT_USAGE
from agent_synedrion.agent.card import build_agent_card
from agent_synedrion.agent.host import build_host_app
from agent_synedrion.agent.profile import build_profiles
from agent_synedrion.common.schemas import Assignment, Price
from agent_synedrion.config import ModelEntry, RoleConfig, Settings
from agent_synedrion.leader.client_pool import ClientPool
from agent_synedrion.leader.registry import Registry, RegistryEntry
from agent_synedrion.leader.run import QuestionRun

TOKEN = "test-token"  # noqa: S105 -- not a real secret, just this test's fixed bearer token
BASE_URL = "http://127.0.0.1:8701/agents/a/"


class _KeepsRetrying(Backend):
    """A provider that keeps failing, and a client that keeps trying again."""

    def __init__(self) -> None:
        self.paid_requests = 0

    async def complete(self, *, role: str, messages: list[BackendMessage]) -> BackendReply:
        while True:
            self.paid_requests += 1
            await asyncio.sleep(0.05)


class _OneAtATime(Backend):
    """Answers slowly, one call after the other, like `claude_print`."""

    def __init__(self) -> None:
        self.paid_requests = 0
        self.started = asyncio.Event()
        self._semaphore = asyncio.Semaphore(1)

    async def complete(self, *, role: str, messages: list[BackendMessage]) -> BackendReply:
        async with self._semaphore:
            self.paid_requests += 1
            self.started.set()
            await asyncio.sleep(0.6)
        return BackendReply(output_text="late", usage=DEFAULT_USAGE, cost_usd=0.01)


def _agent(backend: Backend) -> tuple[Registry, ClientPool]:
    price = Price(input_per_mtok=1, output_per_mtok=1)
    [profile] = build_profiles([ModelEntry(id="a", litellm="acme/x", pricing=price)])
    card = build_agent_card(profile, base_url=BASE_URL)
    entry = RegistryEntry(
        id="a",
        base_url=BASE_URL,
        trust="internal",
        token_env=None,
        labels_add=(),
        available=True,
        unavailable_reason=None,
        card=card,
    )
    registry = Registry([entry])
    host = build_host_app({"a": (card, backend)}, token=TOKEN)
    transport = httpx.ASGITransport(app=host)
    return registry, ClientPool(registry, internal_token=TOKEN, transport=transport)


async def _requests_after(count: Callable[[], int]) -> int:
    """How many more paid requests start in the time a few retries would take."""
    before = count()
    await asyncio.sleep(0.8)
    return count() - before


async def test_retries_stop_when_the_leader_gives_up() -> None:
    backend = _KeepsRetrying()
    _registry, pool = _agent(backend)

    reply = await pool.send("a", role="r", role_prompt="p", text="?", timeout=1)

    assert not reply.succeeded
    assert backend.paid_requests > 1
    assert await _requests_after(lambda: backend.paid_requests) == 0


async def test_queued_call_never_starts_after_the_leader_gave_up() -> None:
    backend = _OneAtATime()
    _registry, pool = _agent(backend)

    running = asyncio.create_task(pool.send("a", role="r", role_prompt="p", text="?", timeout=5))
    await backend.started.wait()
    # Its time is over long before the first call ends and makes room.
    await pool.send("a", role="r", role_prompt="p", text="?", timeout=0.1)

    assert (await running).succeeded
    assert await _requests_after(lambda: backend.paid_requests) == 0
    assert backend.paid_requests == 1


async def test_question_timeout_also_stops_the_agent(settings: Settings) -> None:
    settings.limits.question_timeout_s = 0.3  # much less than the 5s a call may take
    backend = _KeepsRetrying()
    registry, pool = _agent(backend)
    run = QuestionRun(registry=registry, client_pool=pool, settings=settings)
    assignment = Assignment(slot_id="s", role="r", agent_id="a", pinned=False, score=0, terms={})
    role = RoleConfig(id="r", function="f", description="d", prompt="p")

    with pytest.raises(TimeoutError):  # as `leader/executor.py` stops a question
        async with asyncio.timeout(settings.limits.question_timeout_s):
            await run.call(assignment, role, text="?")

    assert await _requests_after(lambda: backend.paid_requests) == 0
