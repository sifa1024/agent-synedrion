"""M1 (agent host + generated Agent Card).

- a card is generated per agent from models.yaml
- labels appear as skill tags; tier/provider/cap labels are derived correctly
- the card carries the model's price, and nothing at all when the price is unknown
- the card never contains a key, an env var value or a local path
- the host rejects requests without the bearer token, and non-loopback Host/Origin
"""

from uuid import uuid4

import httpx
import litellm
import pytest
from a2a.client import ClientConfig, ClientFactory
from a2a.types import Message, Part, Role, SendMessageRequest, TaskState

from agent_synedrion.agent.backends.fake import DEFAULT_COST_USD, DEFAULT_USAGE, FakeBackend
from agent_synedrion.agent.card import build_agent_card
from agent_synedrion.agent.host import build_host_app
from agent_synedrion.agent.profile import build_profiles
from agent_synedrion.common.metadata import (
    COST_USD,
    PRICING_EXTENSION_URI,
    ROLE,
    ROLE_PROMPT,
    USAGE,
)
from agent_synedrion.common.schemas import Price
from agent_synedrion.config import ModelEntry

TOKEN = "test-token"  # noqa: S105 -- not a real secret, just this test's fixed bearer token

FRONTIER_INFO = {
    "input_cost_per_token": 10e-6,
    "output_cost_per_token": 30e-6,
    "max_input_tokens": 300_000,
    "supports_function_calling": True,
    "supports_reasoning": True,
    "supports_vision": False,
    "supports_response_schema": True,
    "litellm_provider": "acme",
}


def _entries() -> list[ModelEntry]:
    return [
        ModelEntry(id="frontier-model", litellm="acme/frontier", key_env="ACME_API_KEY"),
        ModelEntry(
            id="local-model",
            litellm="ollama/made-up-local-model",
            pricing=Price(input_per_mtok=0, output_per_mtok=0),
        ),
    ]


def _base_url(agent_id: str) -> str:
    return f"http://127.0.0.1:8701/agents/{agent_id}"


@pytest.fixture(autouse=True)
def _fake_model_info(monkeypatch: pytest.MonkeyPatch) -> None:
    """LiteLLM's real price map can change between releases; pin it for these tests."""

    def fake_get_model_info(model: str, **_: object) -> dict[str, object]:
        if model == "acme/frontier":
            return dict(FRONTIER_INFO)
        raise litellm.exceptions.ModelNotMappedError(f"not mapped: {model}")

    monkeypatch.setattr(litellm, "get_model_info", fake_get_model_info)


def test_card_generated_per_model() -> None:
    profiles = build_profiles(_entries())
    cards = {p.id: build_agent_card(p, base_url=_base_url(p.id)) for p in profiles}

    assert set(cards) == {"frontier-model", "local-model"}
    for agent_id, card in cards.items():
        assert card.name == agent_id
        assert len(card.skills) == 1


def test_labels_derived_correctly() -> None:
    profiles = {p.id: p for p in build_profiles(_entries())}

    # Only one priced model, so it is the most expensive one (ADR-0004 §2).
    frontier = profiles["frontier-model"]
    assert frontier.labels() == [
        "cap:json",
        "cap:long-context",
        "cap:reasoning",
        "cap:tools",
        "provider:acme",
        "tier:frontier",
    ]

    local = profiles["local-model"]
    assert local.labels() == ["provider:ollama", "tier:local"]

    card = build_agent_card(frontier, base_url=_base_url(frontier.id))
    assert card.skills[0].tags == frontier.labels()


def test_card_carries_the_price_only_when_known() -> None:
    entries = [*_entries(), ModelEntry(id="unpriced", litellm="acme/unmapped")]
    cards = {p.id: build_agent_card(p, base_url=_base_url(p.id)) for p in build_profiles(entries)}

    [frontier] = cards["frontier-model"].capabilities.extensions
    assert frontier.uri == PRICING_EXTENSION_URI
    assert dict(frontier.params) == pytest.approx({"input_per_mtok": 10, "output_per_mtok": 30})
    [local] = cards["local-model"].capabilities.extensions
    assert dict(local.params) == {"input_per_mtok": 0, "output_per_mtok": 0}
    assert not cards["unpriced"].capabilities.extensions


def test_card_never_contains_a_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ACME_API_KEY", "sk-super-secret-value")
    profile = build_profiles([_entries()[0]])[0]

    card = build_agent_card(profile, base_url=_base_url(profile.id))

    serialized = str(card)
    assert "sk-super-secret-value" not in serialized
    assert "ACME_API_KEY" not in serialized


def _build_host(agent_id: str = "frontier-model") -> tuple[httpx.ASGITransport, object]:
    profile = build_profiles([_entries()[0]])[0]
    card = build_agent_card(profile, base_url=_base_url(agent_id))
    backend = FakeBackend(replies_by_role={"worker": "42 is the answer"})
    app = build_host_app({agent_id: (card, backend)}, token=TOKEN)
    return httpx.ASGITransport(app=app), card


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
async def test_host_card_route_auth(headers: dict[str, str], expected_status: int) -> None:
    transport, _card = _build_host()
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8701") as client:
        response = await client.get(
            "/agents/frontier-model/.well-known/agent-card.json", headers=headers
        )
    assert response.status_code == expected_status


async def test_agent_executes_task_with_fake_backend() -> None:
    transport, card = _build_host()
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
    assert artifact.parts[0].text == "42 is the answer"
    metadata = dict(artifact.metadata)
    assert metadata[COST_USD] == DEFAULT_COST_USD
    assert metadata[USAGE] == DEFAULT_USAGE.model_dump()


def test_tool_is_a_label() -> None:
    entry = ModelEntry(id="gpt", backend="codex_exec", litellm="gpt-x", tools=["web-search"])
    [profile] = build_profiles([entry])

    assert "tool:web-search" in profile.labels()
