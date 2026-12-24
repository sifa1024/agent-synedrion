"""An agent host and a leader in this process, connected by real A2A calls."""

import socket
import threading
import time
from collections.abc import Awaitable, Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from functools import partial

import httpx
import uvicorn
from a2a.server.agent_execution import AgentExecutor
from a2a.types import AgentCard, Task, TaskState, TaskStatus
from external_agent import CARD_URL, card_json
from google.protobuf.json_format import ParseDict
from starlette.types import ASGIApp

from agent_synedrion.a2a.client import cancel_task, run_task
from agent_synedrion.a2a.server import build_a2a_app
from agent_synedrion.agent.backends.base import Backend
from agent_synedrion.agent.card import build_agent_card
from agent_synedrion.agent.host import build_host_app
from agent_synedrion.agent.profile import build_profiles
from agent_synedrion.config import ExternalAgentEntry, ModelEntry, Settings
from agent_synedrion.leader.client_pool import ClientPool
from agent_synedrion.leader.modes.base import Mode
from agent_synedrion.leader.registry import build_registry
from agent_synedrion.leader.server import build_leader_app, build_leader_card
from agent_synedrion.leader.usage_log import UsageLog

TOKEN = "test-token"  # noqa: S105 -- not a real secret, just the tests' fixed bearer token
LEADER_URL = "http://127.0.0.1:8700"


class _Hosts(httpx.AsyncBaseTransport):
    """The user's agent host, and an external agent on its own host."""

    def __init__(self, own: ASGIApp, external: AgentExecutor) -> None:
        self._own = httpx.ASGITransport(app=own)
        card = ParseDict(card_json(), AgentCard())
        self._external = httpx.ASGITransport(app=build_a2a_app(card, external))

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == "127.0.0.1":
            return await self._own.handle_async_request(request)
        if str(request.url) != CARD_URL:
            request.url = request.url.copy_with(path="/")
        return await self._external.handle_async_request(request)


async def _never_asked(text: str) -> str:
    raise AssertionError(f"the user was asked: {text}")


async def ask_leader(
    settings: Settings,
    models: Sequence[ModelEntry],
    backends: Mapping[str, Backend],
    mode: Mode,
    *,
    questions: Sequence[str] = ("why?",),
    external: AgentExecutor | None = None,
    external_model: str = "their-model",
    on_ask: Callable[[str], Awaitable[str | None]] = _never_asked,
    metadata: Mapping[str, str | float] | None = None,
    on_progress: Callable[[str], None] = lambda _step: None,
    usage_log: UsageLog | None = None,
) -> Task:
    """Asks the leader the questions, one after the other in one conversation, with an agent host
    serving `models` behind it, and perhaps an external agent, `theirs`. Returns the last task.
    `on_ask` replies when the leader asks something back; None stops the question.
    """
    agents = {
        profile.id: (
            build_agent_card(
                profile, base_url=f"{settings.agent_host.base_url}/agents/{profile.id}/"
            ),
            backends[profile.id],
        )
        for profile in build_profiles(list(models))
    }
    host = build_host_app(agents, token=TOKEN)
    transport = _Hosts(host, external) if external else httpx.ASGITransport(app=host)
    theirs = ExternalAgentEntry(id="theirs", card_url=CARD_URL, model=external_model)
    registry = await build_registry(
        models=models,
        external_agents=[theirs] if external else [],
        agent_host_base_url=settings.agent_host.base_url,
        internal_token=TOKEN,
        transport=transport,
    )
    leader = build_leader_app(
        mode,
        registry,
        ClientPool(registry, internal_token=TOKEN, transport=transport),
        settings,
        base_url=LEADER_URL,
        token=TOKEN,
        usage_log=usage_log,
    )

    def show(status: TaskStatus) -> None:
        for part in status.message.parts:
            on_progress(part.text)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=leader), headers={"authorization": f"Bearer {TOKEN}"}
    ) as httpx_client:
        card = build_leader_card(base_url=LEADER_URL)
        send = partial(
            run_task,
            card,
            context_id="with-the-user",
            metadata=metadata or {},
            httpx_client=httpx_client,
            cancel_timeout_s=1,
            on_status=show,
        )
        for question in questions:
            task = await send(question)
            while task.status.state == TaskState.TASK_STATE_INPUT_REQUIRED:
                reply = await on_ask(task.status.message.parts[0].text)
                if reply is None:
                    task = await cancel_task(card, task.id, httpx_client=httpx_client, timeout_s=1)
                else:
                    task = await send(reply, task_id=task.id)
        return task


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
        return port


@contextmanager
def serving(app: ASGIApp, *, port: int) -> Iterator[None]:
    """`app` on a real port of this machine. `httpx.ASGITransport` holds a response back until
    it is complete, so it can't show what happens in the middle of one.
    """
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run)
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started:
            assert time.monotonic() < deadline, "the server did not start"
            time.sleep(0.02)
        yield
    finally:
        server.should_exit = True
        thread.join()
