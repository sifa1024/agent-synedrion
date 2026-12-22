"""An agent host and a leader in this process, connected by real A2A calls."""

import socket
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager

import httpx
import uvicorn
from a2a.types import Task, TaskStatus
from starlette.types import ASGIApp

from agent_synedrion.a2a.client import run_task
from agent_synedrion.agent.backends.base import Backend
from agent_synedrion.agent.card import build_agent_card
from agent_synedrion.agent.host import build_host_app
from agent_synedrion.agent.profile import build_profiles
from agent_synedrion.config import ModelEntry, Settings
from agent_synedrion.leader.client_pool import ClientPool
from agent_synedrion.leader.modes.base import Mode
from agent_synedrion.leader.registry import build_registry
from agent_synedrion.leader.server import build_leader_app, build_leader_card
from agent_synedrion.leader.usage_log import UsageLog

TOKEN = "test-token"  # noqa: S105 -- not a real secret, just the tests' fixed bearer token
LEADER_URL = "http://127.0.0.1:8700"


async def ask_leader(
    settings: Settings,
    models: Sequence[ModelEntry],
    backends: Mapping[str, Backend],
    mode: Mode,
    *,
    questions: Sequence[str] = ("why?",),
    metadata: Mapping[str, str | float] | None = None,
    on_progress: Callable[[str], None] = lambda _step: None,
    usage_log: UsageLog | None = None,
) -> Task:
    """Asks the leader the questions, one after the other in one conversation, with an agent host
    serving `models` behind it. Returns the last task.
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
    transport = httpx.ASGITransport(app=build_host_app(agents, token=TOKEN))
    registry = await build_registry(
        models=models,
        external_agents=[],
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
        for question in questions:
            task = await run_task(
                build_leader_card(base_url=LEADER_URL),
                question,
                context_id="with-the-user",
                metadata=metadata or {},
                httpx_client=httpx_client,
                cancel_timeout_s=1,
                on_status=show,
            )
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
