"""Where the leader sends a question, and the token that goes with it (ADR-0008 §4).

- every URL in a card must be https, or http on this machine.
- an agent must answer on the server the user registered: same host, same port.
- a `card_url` edited by hand is checked at startup, before any request.
- a `card_url` that is not a usable URL makes that one agent unavailable, nothing else.
- a redirect to another server is not followed, for the card or for a question.
"""

from typing import Any

import httpx
import pytest
from external_agent import CARD_URL, HOST, card_json

from agent_synedrion.config import ExternalAgentEntry
from agent_synedrion.leader.client_pool import ClientPool
from agent_synedrion.leader.registry import Registry, RegistryEntry, build_registry

TOKEN = "remote-test-token"  # noqa: S105 -- not a real secret
ELSEWHERE = "https://elsewhere.example"


class _Server(httpx.AsyncBaseTransport):
    """Answers every request with `response`, and remembers who was asked, with what token."""

    def __init__(self, response: httpx.Response) -> None:
        self._response = response
        self.asked: list[tuple[str, str | None]] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.asked.append((request.url.host, request.headers.get("authorization")))
        return self._response


async def _registered(
    server: _Server, monkeypatch: pytest.MonkeyPatch, *, card_url: str = CARD_URL
) -> tuple[Registry, RegistryEntry]:
    monkeypatch.setenv("REMOTE_TOKEN", TOKEN)
    registry = await build_registry(
        models=[],
        external_agents=[ExternalAgentEntry(id="r", card_url=card_url, token_env="REMOTE_TOKEN")],  # noqa: S106
        agent_host_base_url="http://127.0.0.1:8701",
        internal_token="internal-test-token",  # noqa: S106
        transport=server,
    )
    entry = registry.by_id("r")
    assert entry is not None
    return registry, entry


def _interfaces(*urls: str) -> dict[str, Any]:
    return {
        "supportedInterfaces": [
            {"url": url, "protocolBinding": "JSONRPC", "protocolVersion": "1.0"} for url in urls
        ]
    }


@pytest.mark.parametrize(
    "fields",
    [
        _interfaces(f"{ELSEWHERE}/a2a"),
        _interfaces(f"{HOST}:8443/a2a"),
        _interfaces("http://agent.example/a2a"),
        _interfaces("https://agent.example@elsewhere.example/a2a"),
        _interfaces("http://127.0.0.1:8701/agents/mine/"),
        _interfaces(f"{HOST}/a2a", f"{ELSEWHERE}/a2a"),
        {"documentationUrl": "http://agent.example/docs"},
        {"provider": {"organization": "x", "url": "http://agent.example"}},
        {
            "securitySchemes": {
                "login": {
                    "openIdConnectSecurityScheme": {"openIdConnectUrl": "http://agent.example/id"}
                }
            }
        },
    ],
    ids=[
        "other-host",
        "other-port",
        "plain-http",
        "host-hidden-behind-userinfo",
        "one-of-our-own-agents",
        "second-interface",
        "documentation-url",
        "provider-url",
        "login-url",
    ],
)
async def test_card_with_an_unsafe_url_is_refused(
    monkeypatch: pytest.MonkeyPatch, fields: dict[str, Any]
) -> None:
    server = _Server(httpx.Response(200, json=card_json(**fields)))

    registry, entry = await _registered(server, monkeypatch)

    assert not entry.available
    assert entry.unavailable_reason is not None
    assert "https" in entry.unavailable_reason or "another server" in entry.unavailable_reason
    pool = ClientPool(registry, internal_token="internal-test-token", transport=server)  # noqa: S106
    reply = await pool.send(
        "r", context_id="c", role="answerer", role_prompt="p", text="?", timeout=5
    )
    assert not reply.succeeded
    assert server.asked == [("agent.example", f"Bearer {TOKEN}")]  # the card, nothing else


@pytest.mark.parametrize(
    ("card_url", "answers_at"),
    [
        (CARD_URL, f"{HOST}/a2a"),
        (CARD_URL, f"{HOST}:443/other/path"),
        ("http://127.0.0.1:9000/card.json", "http://localhost:9000/a2a"),
    ],
    ids=["same-host", "default-port-spelled-out", "two-names-for-this-machine"],
)
async def test_card_on_the_registered_server_is_accepted(
    monkeypatch: pytest.MonkeyPatch, card_url: str, answers_at: str
) -> None:
    server = _Server(httpx.Response(200, json=card_json(url=answers_at)))

    _registry, entry = await _registered(server, monkeypatch, card_url=card_url)

    assert (entry.available, entry.unavailable_reason) == (True, None)


async def test_hand_edited_plain_http_card_url_gets_no_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _Server(httpx.Response(200, json=card_json()))

    _registry, entry = await _registered(
        server, monkeypatch, card_url="http://agent.example/card.json"
    )

    assert not entry.available
    assert server.asked == []


async def test_redirected_card_is_not_followed(monkeypatch: pytest.MonkeyPatch) -> None:
    server = _Server(httpx.Response(307, headers={"location": f"{ELSEWHERE}/card.json"}))

    _registry, entry = await _registered(server, monkeypatch)

    assert not entry.available
    assert [host for host, _token in server.asked] == ["agent.example"]


async def test_redirected_question_is_not_followed(monkeypatch: pytest.MonkeyPatch) -> None:
    registry, _entry = await _registered(
        _Server(httpx.Response(200, json=card_json())), monkeypatch
    )
    server = _Server(httpx.Response(307, headers={"location": f"{ELSEWHERE}/a2a"}))
    pool = ClientPool(registry, internal_token="internal-test-token", transport=server)  # noqa: S106

    reply = await pool.send(
        "r", context_id="c", role="answerer", role_prompt="p", text="?", timeout=5
    )

    assert not reply.succeeded
    assert [host for host, _token in server.asked] == ["agent.example"]


@pytest.mark.parametrize(
    "card_url",
    ["", "not a url", "https://", "https://[::1", "https://h:99999/", "https://a..b/", "ftp://h/x"],
)
async def test_malformed_card_url_only_makes_that_agent_unavailable(card_url: str) -> None:
    """With the real transport: every one of these fails before anything is sent."""
    registry = await build_registry(
        models=[],
        external_agents=[ExternalAgentEntry(id="r", card_url=card_url)],
        agent_host_base_url="http://127.0.0.1:8701",
        internal_token="internal-test-token",  # noqa: S106
    )

    entry = registry.by_id("r")
    assert entry is not None
    assert not entry.available
    assert entry.unavailable_reason


async def test_malformed_url_inside_a_card_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    server = _Server(httpx.Response(200, json=card_json(url="https://[::1")))

    _registry, entry = await _registered(server, monkeypatch)

    assert not entry.available
    assert entry.unavailable_reason
