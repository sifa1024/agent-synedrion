"""Stopping a question stops everybody who works on it (M4). Through real servers.

- when the user stops a question, every agent stops, nothing new starts, and what was spent is
  reported; calls that were cut off have an unknown cost.
- when the leader gives up on a call, it cancels it: an external agent doesn't know our
  deadline.
"""

import asyncio
import json
import threading
from pathlib import Path

import httpx
from a2a.helpers import new_task_from_user_message
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.server.tasks import TaskUpdater
from a2a.types import AgentCard
from external_agent import card_json
from google.protobuf.json_format import ParseDict
from in_process import TOKEN, free_port, serving

from agent_synedrion.a2a.server import build_a2a_app
from agent_synedrion.agent.backends.base import Backend, BackendMessage, BackendReply
from agent_synedrion.agent.backends.fake import DEFAULT_USAGE
from agent_synedrion.agent.card import build_agent_card
from agent_synedrion.agent.host import build_host_app
from agent_synedrion.agent.profile import build_profiles
from agent_synedrion.chat import ask, fetch_leader_card
from agent_synedrion.common.schemas import Price
from agent_synedrion.config import ModelEntry, Settings, load_mode, load_roles
from agent_synedrion.leader.client_pool import ClientPool
from agent_synedrion.leader.modes.delegate import DelegateMode
from agent_synedrion.leader.registry import Registry, RegistryEntry, build_registry
from agent_synedrion.leader.server import build_leader_app

CONFIG = Path(__file__).resolve().parents[1] / "config"


class _WorkersNeverFinish(Backend):
    """Hands out three subtasks at once. Only two workers fit at the same time."""

    def __init__(self) -> None:
        self.roles: list[str] = []
        self.stopped = 0
        self.two_are_working = threading.Event()

    async def complete(self, *, role: str, messages: list[BackendMessage]) -> BackendReply:
        self.roles.append(role)
        if role == "main":
            subtask = {"title": "t", "instructions": "i"}
            plan = f"DELEGATE:\n{json.dumps({'subtasks': [subtask] * 3})}"
            return BackendReply(output_text=plan, usage=DEFAULT_USAGE, cost_usd=0.002)
        if self.roles.count("worker") == 2:
            self.two_are_working.set()
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            self.stopped += 1
            raise
        raise AssertionError("nobody stopped this worker")


async def test_stopping_a_question_stops_every_agent(settings: Settings) -> None:
    settings.limits.max_calls_per_question = 10
    settings.limits.subtask_timeout_s = settings.limits.question_timeout_s = 50
    settings.agent_host.port, settings.leader.port = free_port(), free_port()
    price = Price(input_per_mtok=1, output_per_mtok=1)
    idle = ModelEntry(id="b", litellm="acme/x", pricing=Price(input_per_mtok=2, output_per_mtok=2))
    models = [ModelEntry(id="a", litellm="acme/x", pricing=price), idle]
    settings.assignment.pins = {"main": ["a"], "worker": ["a"]}
    backend = _WorkersNeverFinish()
    agents = {
        profile.id: (
            build_agent_card(
                profile, base_url=f"{settings.agent_host.base_url}/agents/{profile.id}/"
            ),
            backend,
        )
        for profile in build_profiles(models)
    }
    config = load_mode(CONFIG / "modes", "delegate")
    roles = load_roles(CONFIG / "roles")

    with serving(build_host_app(agents, token=TOKEN), port=settings.agent_host.port):
        registry = await build_registry(
            models=models,
            external_agents=[],
            agent_host_base_url=settings.agent_host.base_url,
            internal_token=TOKEN,
        )
        leader = build_leader_app(
            DelegateMode(config, roles),
            registry,
            ClientPool(registry, internal_token=TOKEN),
            settings,
            base_url=settings.leader.base_url,
            token=TOKEN,
        )
        headers = {"authorization": f"Bearer {TOKEN}"}
        with serving(leader, port=settings.leader.port):
            async with httpx.AsyncClient(headers=headers) as client:
                leader_card = await fetch_leader_card(client, leader_url=settings.leader.base_url)
                asking = asyncio.create_task(
                    ask(
                        "?",
                        card=leader_card,
                        httpx_client=client,
                        context_id="c",
                        asked_for={},
                        on_progress=print,
                    )
                )
                assert await asyncio.to_thread(backend.two_are_working.wait, 10)
                asking.cancel()  # what Ctrl-C does
                answer = await asking

    assert (answer.stopped, answer.text) == (True, "stopped")
    assert backend.stopped == 2
    assert backend.roles == ["main", "worker", "worker"]
    assert answer.cost is not None
    assert [call.cost_usd for call in answer.cost.calls] == [0.002, None, None]


class _KnowsNoDeadline(AgentExecutor):
    """An external agent that streams, and can be cancelled, but ignores our metadata."""

    def __init__(self) -> None:
        self.stopped = threading.Event()

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        assert context.message
        await event_queue.enqueue_event(new_task_from_user_message(context.message))
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            self.stopped.set()
            raise

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        assert context.task_id and context.context_id
        await TaskUpdater(event_queue, context.task_id, context.context_id).cancel()


async def test_giving_up_on_a_call_cancels_it() -> None:
    port = free_port()
    url = f"http://127.0.0.1:{port}/"
    card = ParseDict(card_json(url=url, capabilities={"streaming": True}), AgentCard())
    agent = _KnowsNoDeadline()
    entry = RegistryEntry(id="theirs", base_url=url, trust="external", available=True, card=card)

    with serving(build_a2a_app(card, agent), port=port):
        pool = ClientPool(Registry([entry]), internal_token=TOKEN)
        reply = await pool.send(
            "theirs", context_id="c", role="r", role_prompt="p", text="?", timeout=0.5
        )
        await pool.aclose()

        assert reply.error == "theirs did not respond within 0.5s"
        assert await asyncio.to_thread(agent.stopped.wait, 5)
