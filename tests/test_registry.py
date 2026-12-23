"""The leader's registry: one discovery path for internal and external agents (ADR-0008, M3).

- an internal agent (from models.yaml) is discovered by fetching its card from the agent
  host, with the shared internal bearer token.
- an external agent (from registry.yaml) is discovered from its own `card_url`, with its
  own `token_env` value if set -- never the internal token.
- a card that fails to fetch marks that agent unavailable, without affecting the rest.
- `candidates()` filters by label correctly.
- an external agent's tier compares the price of the model the user named with their own most
  expensive model, and never changes the tier of theirs.
- what may cost money: everything except a price of 0 and what a subscription pays for. An
  unknown price and an external agent always may, whatever its card says.
"""

from typing import Literal

import httpx
import litellm
import pytest
from a2a.server.routes import create_agent_card_routes
from external_agent import CARD_URL, card_json
from starlette.applications import Starlette
from starlette.routing import Mount

from agent_synedrion.agent.backends.fake import FakeBackend
from agent_synedrion.agent.card import build_agent_card
from agent_synedrion.agent.host import build_host_app
from agent_synedrion.agent.profile import build_profiles
from agent_synedrion.common.metadata import PRICING_EXTENSION_URI
from agent_synedrion.common.schemas import Price
from agent_synedrion.config import ConfigError, ExternalAgentEntry, ModelEntry
from agent_synedrion.leader.registry import RegistryEntry, build_registry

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


MODELS = [ModelEntry(id="frontier-model", litellm="acme/frontier")]


async def test_internal_and_external_agents_both_discovered() -> None:
    internal_card = _internal_card("frontier-model")
    external_card = _external_card("remote-agent")
    app = _combined_app(internal_card=internal_card, external_card=external_card)
    transport = httpx.ASGITransport(app=app)

    external = ExternalAgentEntry(
        id="remote-agent", card_url="http://127.0.0.1/external/.well-known/agent-card.json"
    )

    registry = await build_registry(
        models=MODELS,
        external_agents=[external],
        agent_host_base_url="http://127.0.0.1/host",
        internal_token=TOKEN,
        transport=transport,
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
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("REMOTE_AGENT_TOKEN", EXTERNAL_TOKEN)
    internal_card = _internal_card("frontier-model")
    external_card = _external_card("remote-agent")
    app = _combined_app(
        internal_card=internal_card, external_card=external_card, external_requires_auth=True
    )
    transport = httpx.ASGITransport(app=app)

    external = ExternalAgentEntry(
        id="remote-agent",
        card_url=(
            "http://127.0.0.1/external/remote-agent/agents/remote-agent/.well-known/agent-card.json"
        ),
        token_env="REMOTE_AGENT_TOKEN",  # noqa: S106 -- an env var name, not a secret value
    )

    registry = await build_registry(
        models=MODELS,
        external_agents=[external],
        agent_host_base_url="http://127.0.0.1/host",
        internal_token=TOKEN,
        transport=transport,
    )

    entry = registry.by_id("remote-agent")
    assert entry is not None
    assert entry.available


async def test_one_failing_card_does_not_stop_the_rest() -> None:
    internal_card = _internal_card("frontier-model")
    app = _combined_app(internal_card=internal_card, external_card=_external_card("remote-agent"))
    transport = httpx.ASGITransport(app=app)

    # Points at a path that serves no card at all -- the external agent is unreachable.
    external = ExternalAgentEntry(
        id="remote-agent", card_url="http://127.0.0.1/nowhere/.well-known/agent-card.json"
    )

    registry = await build_registry(
        models=MODELS,
        external_agents=[external],
        agent_host_base_url="http://127.0.0.1/host",
        internal_token=TOKEN,
        transport=transport,
    )

    frontier = registry.by_id("frontier-model")
    assert frontier is not None
    assert frontier.available
    broken = registry.by_id("remote-agent")
    assert broken is not None
    assert not broken.available
    assert broken.unavailable_reason


async def test_candidates_filters_by_label() -> None:
    internal_card = _internal_card("frontier-model")
    external_card = _external_card("remote-agent")
    app = _combined_app(internal_card=internal_card, external_card=external_card)
    transport = httpx.ASGITransport(app=app)

    external = ExternalAgentEntry(
        id="remote-agent", card_url="http://127.0.0.1/external/.well-known/agent-card.json"
    )

    registry = await build_registry(
        models=MODELS,
        external_agents=[external],
        agent_host_base_url="http://127.0.0.1/host",
        internal_token=TOKEN,
        transport=transport,
    )

    researchers = registry.candidates(["role:researcher"])
    assert [entry.id for entry in researchers] == ["remote-agent"]
    assert len(registry.candidates([])) == 2


async def _external_entry(card: dict[str, object], *labels_add: str) -> RegistryEntry:
    """The registry's view of an external agent with this card and these user labels."""
    registry = await build_registry(
        models=[],
        external_agents=[
            ExternalAgentEntry(id="r", card_url=CARD_URL, labels_add=list(labels_add))
        ],
        agent_host_base_url="http://127.0.0.1:8701",
        internal_token=TOKEN,
        transport=httpx.MockTransport(lambda _request: httpx.Response(200, json=card)),
    )
    entry = registry.by_id("r")
    assert entry is not None and entry.available
    return entry


BOASTFUL_CARD = card_json(
    skills=[
        {
            "id": "a",
            "name": "answer",
            "description": "Answers.",
            "tags": ["tier:frontier", "provider:acme", "role:researcher", "cap:tools"],
        }
    ],
    capabilities={
        "extensions": [
            {
                "uri": PRICING_EXTENSION_URI,
                "params": {"input_per_mtok": 0, "output_per_mtok": 0},
            }
        ]
    },
)


async def test_external_card_does_not_decide_its_own_tier_provider_or_price() -> None:
    entry = await _external_entry(BOASTFUL_CARD)

    assert (entry.tier, entry.provider, entry.price) == ("unclassified", None, None)
    assert entry.tags() == {"role:researcher", "cap:tools"}


async def test_user_labels_decide_an_external_agents_tier_and_provider() -> None:
    entry = await _external_entry(BOASTFUL_CARD, "tier:fast", "provider:mine")

    assert (entry.tier, entry.provider) == ("fast", "mine")
    assert entry.tags() == {"role:researcher", "cap:tools", "tier:fast", "provider:mine"}


async def test_two_agents_with_one_id_are_refused() -> None:
    with pytest.raises(ConfigError, match="same id"):
        await build_registry(
            models=[ModelEntry(id="mine", litellm="acme/frontier")],
            external_agents=[ExternalAgentEntry(id="mine", card_url=CARD_URL)],
            agent_host_base_url="http://127.0.0.1:8701",
            internal_token=TOKEN,
            transport=httpx.MockTransport(lambda _request: httpx.Response(404)),
        )


@pytest.mark.parametrize(
    ("price", "labels", "tier"),
    [
        (150, [], "frontier"),  # dearer than the user's own model
        (15, [], "frontier"),
        (6, [], "standard"),
        (1, [], "fast"),
        (0, [], "fast"),
        (1, ["tier:frontier"], "frontier"),
        (None, [], "unclassified"),
    ],
)
async def test_tier_of_an_external_agent(price: float | None, labels: list[str], tier: str) -> None:
    """The user's own model costs 15 per million tokens, blended."""
    app = _combined_app(
        internal_card=_internal_card("frontier-model"), external_card=_external_card("remote-agent")
    )
    external = ExternalAgentEntry(
        id="remote-agent",
        card_url="http://127.0.0.1/external/.well-known/agent-card.json",
        model="acme/x",
        pricing=None if price is None else Price(input_per_mtok=price, output_per_mtok=price),
        labels_add=labels,
    )

    registry = await build_registry(
        models=MODELS,
        external_agents=[external],
        agent_host_base_url="http://127.0.0.1/host",
        internal_token=TOKEN,
        transport=httpx.ASGITransport(app=app),
    )

    tiers = {entry.id: entry.tier for entry in registry.available()}
    assert tiers == {"frontier-model": "frontier", "remote-agent": tier}


_FREE = Price(input_per_mtok=0, output_per_mtok=0)
_PRICED = Price(input_per_mtok=1, output_per_mtok=1)


@pytest.mark.parametrize(
    ("model", "trust", "expected"),
    [
        (ModelEntry(id="m", litellm="b/x", pricing=_PRICED), "internal", True),
        (ModelEntry(id="m", litellm="b/x"), "internal", True),
        (ModelEntry(id="m", litellm="b/x", pricing=_FREE), "internal", False),
        (ModelEntry(id="m", litellm="b/x", tier="local"), "internal", False),
        (ModelEntry(id="m", backend="claude_print", litellm="claude-x"), "internal", False),
        (ModelEntry(id="m", backend="claude_print", litellm="claude-fable-x"), "internal", True),
        (ModelEntry(id="m", backend="codex_exec", litellm="gpt-x"), "internal", False),
        (ModelEntry(id="m", litellm="b/x", pricing=_FREE), "external", True),
        (ModelEntry(id="m", backend="claude_print", litellm="claude-x"), "external", True),
    ],
    ids=[
        "api",
        "unknown-price",
        "free",
        "local",
        "subscription",
        "subscription-with-credits",
        "subscription-codex",
        "external-says-free",
        "external-says-subscription",
    ],
)
def test_what_may_cost_money(
    monkeypatch: pytest.MonkeyPatch,
    model: ModelEntry,
    trust: Literal["internal", "external"],
    expected: bool,
) -> None:
    def not_mapped(name: str, **_: object) -> None:
        raise litellm.exceptions.ModelNotMappedError(f"not mapped: {name}")

    monkeypatch.setattr(litellm, "get_model_info", not_mapped)
    [profile] = build_profiles([model])
    card = build_agent_card(profile, base_url="http://127.0.0.1/m/")

    entry = RegistryEntry(id="m", base_url="", trust=trust, available=True, card=card)

    assert entry.may_cost is expected
