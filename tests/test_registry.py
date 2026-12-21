"""The leader's registry: one discovery path for internal and external agents (ADR-0008, M3).

- an internal agent (from models.yaml) is discovered by fetching its card from the agent
  host, with the shared internal bearer token.
- an external agent (from registry.yaml) is discovered from its own `card_url`, with its
  own `token_env` value if set -- never the internal token.
- a card that fails to fetch marks that agent unavailable, without affecting the rest.
- `candidates()` filters by label correctly.
"""

from pathlib import Path

import httpx
import litellm
import pytest
from a2a.server.routes import create_agent_card_routes
from starlette.applications import Starlette
from starlette.routing import Mount

from agent_synedrion.agent.backends.fake import FakeBackend
from agent_synedrion.agent.card import build_agent_card
from agent_synedrion.agent.host import build_host_app
from agent_synedrion.agent.profile import build_profiles
from agent_synedrion.common.settings import ModelEntry
from agent_synedrion.leader.registry import build_registry

TOKEN = "internal-test-token"  # noqa: S105 -- not a real secret, test fixture only
EXTERNAL_TOKEN = "external-test-token"  # noqa: S105


@pytest.fixture(autouse=True)
def _fake_model_info(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_get_model_info(model: str, **_: object) -> dict[str, object]:
        return {
            "input_cost_per_token": 10e-6,
            "output_cost_per_token": 30e-6,
            "litellm_provider": "acme",
        }

    monkeypatch.setattr(litellm, "get_model_info", fake_get_model_info)


def _internal_card(agent_id: str) -> object:
    entry = ModelEntry(id=agent_id, litellm="acme/frontier")
    profile = build_profiles([entry])[0]
    return build_agent_card(profile, base_url=f"http://127.0.0.1/host/agents/{agent_id}/")


def _external_card(agent_id: str) -> object:
    entry = ModelEntry(id=agent_id, litellm="acme/frontier", labels_add=["role:researcher"])
    profile = build_profiles([entry])[0]
    return build_agent_card(profile, base_url=f"http://127.0.0.1/external/{agent_id}/")


def _combined_app(
    *, internal_card: object, external_card: object, external_requires_auth: bool = False
) -> Starlette:
    internal_app = build_host_app({"frontier-model": (internal_card, FakeBackend())}, token=TOKEN)
    if external_requires_auth:
        external_app = build_host_app(
            {"remote-agent": (external_card, FakeBackend())}, token=EXTERNAL_TOKEN
        )
        external_routes = [Mount("/remote-agent", app=external_app)]
    else:
        external_routes = create_agent_card_routes(external_card)
    return Starlette(
        routes=[
            Mount("/host", app=internal_app),
            Mount("/external", app=Starlette(routes=external_routes)),
        ]
    )


def _write_models_yaml(tmp_path: Path, agent_id: str = "frontier-model") -> Path:
    path = tmp_path / "models.yaml"
    path.write_text(f"models:\n  - id: {agent_id}\n    litellm: acme/frontier\n", encoding="utf-8")
    return path


def _write_registry_yaml(tmp_path: Path, *, card_url: str, token_env: str | None = None) -> Path:
    path = tmp_path / "registry.yaml"
    token_line = f"    token_env: {token_env}\n" if token_env else ""
    path.write_text(
        f"external_agents:\n  - id: remote-agent\n    card_url: {card_url}\n{token_line}",
        encoding="utf-8",
    )
    return path


async def test_internal_and_external_agents_both_discovered(tmp_path: Path) -> None:
    internal_card = _internal_card("frontier-model")
    external_card = _external_card("remote-agent")
    app = _combined_app(internal_card=internal_card, external_card=external_card)
    transport = httpx.ASGITransport(app=app)

    models_path = _write_models_yaml(tmp_path)
    registry_path = _write_registry_yaml(
        tmp_path, card_url="http://127.0.0.1/external/.well-known/agent-card.json"
    )

    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as httpx_client:
        registry = await build_registry(
            models_path=models_path,
            registry_path=registry_path,
            agent_host_base_url="http://127.0.0.1/host",
            internal_token=TOKEN,
            httpx_client=httpx_client,
        )

    internal_entry = registry.by_id("frontier-model")
    assert internal_entry is not None
    assert internal_entry.available
    assert internal_entry.trust == "internal"

    external_entry = registry.by_id("remote-agent")
    assert external_entry is not None
    assert external_entry.available
    assert external_entry.trust == "external"
    assert "role:researcher" in external_entry.tags()


async def test_external_agent_uses_its_own_token_not_the_internal_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("REMOTE_AGENT_TOKEN", EXTERNAL_TOKEN)
    internal_card = _internal_card("frontier-model")
    external_card = _external_card("remote-agent")
    app = _combined_app(
        internal_card=internal_card, external_card=external_card, external_requires_auth=True
    )
    transport = httpx.ASGITransport(app=app)

    models_path = _write_models_yaml(tmp_path)
    registry_path = _write_registry_yaml(
        tmp_path,
        card_url=(
            "http://127.0.0.1/external/remote-agent/agents/remote-agent/.well-known/agent-card.json"
        ),
        token_env="REMOTE_AGENT_TOKEN",  # noqa: S106 -- an env var name, not a secret value
    )

    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as httpx_client:
        registry = await build_registry(
            models_path=models_path,
            registry_path=registry_path,
            agent_host_base_url="http://127.0.0.1/host",
            internal_token=TOKEN,
            httpx_client=httpx_client,
        )

    entry = registry.by_id("remote-agent")
    assert entry is not None
    assert entry.available


async def test_one_failing_card_does_not_stop_the_rest(tmp_path: Path) -> None:
    internal_card = _internal_card("frontier-model")
    app = _combined_app(internal_card=internal_card, external_card=_external_card("remote-agent"))
    transport = httpx.ASGITransport(app=app)

    models_path = _write_models_yaml(tmp_path)
    # Points at a path that serves no card at all -- the external agent is unreachable.
    registry_path = _write_registry_yaml(
        tmp_path, card_url="http://127.0.0.1/nowhere/.well-known/agent-card.json"
    )

    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as httpx_client:
        registry = await build_registry(
            models_path=models_path,
            registry_path=registry_path,
            agent_host_base_url="http://127.0.0.1/host",
            internal_token=TOKEN,
            httpx_client=httpx_client,
        )

    frontier = registry.by_id("frontier-model")
    assert frontier is not None
    assert frontier.available
    broken = registry.by_id("remote-agent")
    assert broken is not None
    assert not broken.available
    assert broken.unavailable_reason


async def test_candidates_filters_by_label(tmp_path: Path) -> None:
    internal_card = _internal_card("frontier-model")
    external_card = _external_card("remote-agent")
    app = _combined_app(internal_card=internal_card, external_card=external_card)
    transport = httpx.ASGITransport(app=app)

    models_path = _write_models_yaml(tmp_path)
    registry_path = _write_registry_yaml(
        tmp_path, card_url="http://127.0.0.1/external/.well-known/agent-card.json"
    )

    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as httpx_client:
        registry = await build_registry(
            models_path=models_path,
            registry_path=registry_path,
            agent_host_base_url="http://127.0.0.1/host",
            internal_token=TOKEN,
            httpx_client=httpx_client,
        )

    researchers = registry.candidates(["role:researcher"])
    assert [entry.id for entry in researchers] == ["remote-agent"]
    assert len(registry.candidates([])) == 2
