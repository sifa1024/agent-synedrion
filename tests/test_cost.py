"""Cost reporting (ADR-0002 §5).

M2 (this file, via `LiteLLMBackend`):

- a real backend's cost appears in `agent_synedrion.cost_usd` task metadata, through a
  real A2A call, not just the backend unit tests in test_litellm_backend.py.
- an unmapped model's cost is reported as `None`, shown as "unknown", never coerced to 0.

The leader's side, summing costs per answer, is in test_budget.py and test_single_mode.py.
"""

from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import httpx
import litellm
import pytest
from a2a.client import ClientConfig, ClientFactory
from a2a.types import Message, Part, Role, SendMessageRequest, TaskState
from litellm.exceptions import ModelNotMappedError

from agent_synedrion.agent.backends.litellm_sdk import LiteLLMBackend
from agent_synedrion.agent.card import build_agent_card
from agent_synedrion.agent.host import build_host_app
from agent_synedrion.agent.profile import build_profiles
from agent_synedrion.common.metadata import COST_USD, ROLE, ROLE_PROMPT
from agent_synedrion.config import ModelEntry

TOKEN = "test-token"  # noqa: S105 -- not a real secret, just this test's fixed bearer token
AGENT_ID = "frontier-model"
BASE_URL = f"http://127.0.0.1:8701/agents/{AGENT_ID}"


@pytest.fixture(autouse=True)
def _fake_model_info(monkeypatch: pytest.MonkeyPatch) -> None:
    """LiteLLM's real price map can change between releases; pin it for this test."""

    def fake_get_model_info(model: str, **_: object) -> dict[str, object]:
        return {
            "input_cost_per_token": 10e-6,
            "output_cost_per_token": 30e-6,
            "litellm_provider": "acme",
        }

    monkeypatch.setattr(litellm, "get_model_info", fake_get_model_info)


def _fake_response(content: str) -> SimpleNamespace:
    usage = SimpleNamespace(
        prompt_tokens=10,
        prompt_tokens_details=None,
        completion_tokens=4,
        completion_tokens_details=None,
    )
    message = SimpleNamespace(content=content)
    return SimpleNamespace(
        choices=[SimpleNamespace(message=message)], usage=usage, model="frontier-20260101"
    )


async def _send_and_get_metadata(backend: LiteLLMBackend) -> dict[str, Any]:
    entry = ModelEntry(id=AGENT_ID, litellm="acme/frontier", key_env=None)
    profile = build_profiles([entry])[0]
    card = build_agent_card(profile, base_url=BASE_URL)
    app = build_host_app({AGENT_ID: (card, backend)}, token=TOKEN)
    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://127.0.0.1:8701",
        headers={"authorization": f"Bearer {TOKEN}"},
    ) as httpx_client:
        config = ClientConfig(streaming=False, httpx_client=httpx_client)
        async with ClientFactory(config).create(card) as client:
            message = Message(
                message_id=str(uuid4()),
                role=Role.ROLE_USER,
                parts=[Part(text="what is the answer?")],
                metadata={ROLE: "worker", ROLE_PROMPT: "Complete the subtask."},
            )
            request = SendMessageRequest(message=message)
            responses = [response async for response in client.send_message(request)]

    task = responses[-1].task
    assert task.status.state == TaskState.TASK_STATE_COMPLETED
    [artifact] = task.artifacts
    return dict(artifact.metadata)


async def test_real_backend_cost_reaches_task_metadata(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_acompletion(**_: Any) -> SimpleNamespace:
        return _fake_response("42 is the answer")

    monkeypatch.setattr(litellm, "acompletion", fake_acompletion)
    monkeypatch.setattr(litellm, "completion_cost", lambda **_: 0.0042)

    backend = LiteLLMBackend(model="acme/frontier", key_env=None, supports_reasoning=False)
    metadata = await _send_and_get_metadata(backend)

    assert metadata[COST_USD] == 0.0042


async def test_unmapped_model_cost_is_unknown_not_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_acompletion(**_: Any) -> SimpleNamespace:
        return _fake_response("42 is the answer")

    def raise_not_mapped(**_: Any) -> float:
        raise ModelNotMappedError("not mapped")

    monkeypatch.setattr(litellm, "acompletion", fake_acompletion)
    monkeypatch.setattr(litellm, "completion_cost", raise_not_mapped)

    backend = LiteLLMBackend(model="acme/frontier", key_env=None, supports_reasoning=False)
    metadata = await _send_and_get_metadata(backend)

    assert metadata[COST_USD] is None
