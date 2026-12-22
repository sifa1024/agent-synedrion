"""An agent host and a leader in this process, connected by real A2A calls."""

from collections.abc import Mapping, Sequence
from uuid import uuid4

import httpx
from a2a.client import ClientConfig, ClientFactory
from a2a.types import Message, Part, Role, SendMessageRequest, Task

from agent_synedrion.agent.backends.base import Backend
from agent_synedrion.agent.card import build_agent_card
from agent_synedrion.agent.host import build_host_app
from agent_synedrion.agent.profile import build_profiles
from agent_synedrion.config import ModelEntry, Settings
from agent_synedrion.leader.client_pool import ClientPool
from agent_synedrion.leader.modes.base import Mode
from agent_synedrion.leader.registry import build_registry
from agent_synedrion.leader.server import build_leader_app, build_leader_card

TOKEN = "test-token"  # noqa: S105 -- not a real secret, just the tests' fixed bearer token
LEADER_URL = "http://127.0.0.1:8700"


async def ask_leader(
    settings: Settings,
    models: Sequence[ModelEntry],
    backends: Mapping[str, Backend],
    mode: Mode,
    *,
    metadata: Mapping[str, str] | None = None,
) -> Task:
    """Asks the leader "why?", with an agent host serving `models` behind it."""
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
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=leader), headers={"authorization": f"Bearer {TOKEN}"}
    ) as httpx_client:
        config = ClientConfig(streaming=False, httpx_client=httpx_client)
        card = build_leader_card(base_url=LEADER_URL)
        async with ClientFactory(config).create(card) as client:
            message = Message(
                message_id=str(uuid4()),
                role=Role.ROLE_USER,
                parts=[Part(text="why?")],
                metadata=metadata,
            )
            request = SendMessageRequest(message=message)
            responses = [response async for response in client.send_message(request)]
    return responses[-1].task
