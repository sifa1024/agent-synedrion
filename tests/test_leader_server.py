"""The leader as an A2A server (M3).

- a real A2A `message/send` to the leader runs the injected `Mode` and completes the
  task with its answer as the artifact text.
- the leader's card route and task route enforce bearer/loopback auth exactly like the
  agent host's (tests/test_agent_card.py's parametrize table).
"""

from uuid import uuid4

import httpx
import pytest
from a2a.client import A2ACardResolver, ClientConfig, ClientFactory
from a2a.types import Message, Part, Role, SendMessageRequest, TaskState

from agent_synedrion.common.settings import Settings
from agent_synedrion.leader.client_pool import ClientPool
from agent_synedrion.leader.modes.base import Mode
from agent_synedrion.leader.registry import Registry
from agent_synedrion.leader.run import QuestionRun
from agent_synedrion.leader.server import build_leader_app

TOKEN = "test-token"  # noqa: S105 -- not a real secret, just this test's fixed bearer token
BASE_URL = "http://127.0.0.1:8700"


class _CannedMode(Mode):
    """Test double: calls no agent, returns a fixed answer."""

    def __init__(self, answer: str) -> None:
        self._answer = answer

    async def run(self, *, question: str, run: QuestionRun) -> str:
        return self._answer


def _build_transport(settings: Settings, answer: str = "42 is the answer") -> httpx.ASGITransport:
    app = build_leader_app(
        _CannedMode(answer),
        Registry([]),
        ClientPool(Registry([]), internal_token=TOKEN),
        settings,
        base_url=BASE_URL,
        token=TOKEN,
    )
    return httpx.ASGITransport(app=app)


@pytest.mark.parametrize(
    ("headers", "expected_status"),
    [
        ({}, 401),
        ({"authorization": "Bearer wrong-token"}, 401),
        ({"authorization": f"Bearer {TOKEN}", "host": "evil.example.com"}, 403),
        ({"authorization": f"Bearer {TOKEN}", "origin": "https://evil.example.com"}, 403),
        ({"authorization": f"Bearer {TOKEN}"}, 200),
    ],
)
async def test_leader_card_route_auth(
    settings: Settings, headers: dict[str, str], expected_status: int
) -> None:
    transport = _build_transport(settings)
    async with httpx.AsyncClient(transport=transport, base_url=BASE_URL) as client:
        response = await client.get("/.well-known/agent-card.json", headers=headers)
    assert response.status_code == expected_status


async def test_leader_runs_injected_mode_and_completes_task(settings: Settings) -> None:
    transport = _build_transport(settings, "the team's answer")
    async with httpx.AsyncClient(
        transport=transport, base_url=BASE_URL, headers={"authorization": f"Bearer {TOKEN}"}
    ) as httpx_client:
        resolver_card_url = f"{BASE_URL}/.well-known/agent-card.json"
        card = await A2ACardResolver(
            httpx_client, base_url=resolver_card_url, agent_card_path=""
        ).get_agent_card()

        config = ClientConfig(streaming=False, httpx_client=httpx_client)
        async with ClientFactory(config).create(card) as client:
            message = Message(
                message_id=str(uuid4()),
                role=Role.ROLE_USER,
                parts=[Part(text="what should the team do?")],
            )
            request = SendMessageRequest(message=message)
            responses = [response async for response in client.send_message(request)]

    task = responses[-1].task
    assert task.status.state == TaskState.TASK_STATE_COMPLETED
    [artifact] = task.artifacts
    assert artifact.parts[0].text == "the team's answer"
