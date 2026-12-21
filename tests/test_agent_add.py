"""`agent-synedrion agent add <card-url>`: import an external A2A agent (M3, ADR-0008 §3-§4).

- a fetched card's name/skills/tags are shown to the user.
- entered labels are validated and written to config/registry.yaml.
- a plain http:// URL to a non-loopback host is refused before any request is made.
- an invalid entered label is rejected with a clear message, not written.
"""

from pathlib import Path

import httpx
import pytest
import yaml
from a2a.types import (
    AgentCapabilities,
    AgentCard,
    AgentInterface,
    AgentSkill,
    HTTPAuthSecurityScheme,
    SecurityRequirement,
    SecurityScheme,
    StringList,
)
from a2a.utils.constants import PROTOCOL_VERSION_CURRENT, TransportProtocol
from typer.testing import CliRunner

import agent_synedrion.cli as cli_module
from agent_synedrion.cli import app
from agent_synedrion.leader.card_import import CardImportError, fetch_card_for_import

runner = CliRunner()
CARD_URL = "https://example.internal/.well-known/agent-card.json"


def _fake_card() -> AgentCard:
    skill = AgentSkill(
        id="research",
        name="research",
        description="Researches a topic.",
        tags=["role:researcher"],
        input_modes=["text/plain"],
        output_modes=["text/plain"],
    )
    return AgentCard(
        name="remote-researcher",
        description="A remote research agent.",
        version="1.0.0",
        supported_interfaces=[
            AgentInterface(
                url=CARD_URL,
                protocol_binding=TransportProtocol.JSONRPC.value,
                protocol_version=PROTOCOL_VERSION_CURRENT,
            )
        ],
        capabilities=AgentCapabilities(streaming=False, push_notifications=False),
        default_input_modes=["text/plain"],
        default_output_modes=["text/plain"],
        skills=[skill],
        security_schemes={
            "bearer": SecurityScheme(
                http_auth_security_scheme=HTTPAuthSecurityScheme(scheme="bearer")
            ),
        },
        security_requirements=[SecurityRequirement(schemes={"bearer": StringList(list=[])})],
    )


@pytest.fixture(autouse=True)
def _fake_fetch(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_fetch_card_for_import(
        card_url: str, *, httpx_client: httpx.AsyncClient
    ) -> AgentCard:
        return _fake_card()

    monkeypatch.setattr(cli_module, "fetch_card_for_import", fake_fetch_card_for_import)


def test_fetched_card_name_and_skills_are_shown(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["agent", "add", CARD_URL], input="remote-researcher\n\n\n")

    assert result.exit_code == 0
    assert "remote-researcher" in result.output
    assert "research" in result.output
    assert "role:researcher" in result.output


def test_entered_labels_are_validated_and_written(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(
        app,
        ["agent", "add", CARD_URL],
        input="remote-researcher\nrole:researcher, tier:standard\nMY_TOKEN\n",
    )

    assert result.exit_code == 0
    registry = yaml.safe_load((tmp_path / "config" / "registry.yaml").read_text(encoding="utf-8"))
    [entry] = registry["external_agents"]
    assert entry["id"] == "remote-researcher"
    assert entry["card_url"] == CARD_URL
    assert entry["token_env"] == "MY_TOKEN"  # noqa: S105 -- an env var name, not a secret value
    assert entry["labels_add"] == ["role:researcher", "tier:standard"]


def test_invalid_label_is_rejected_and_nothing_is_written(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(
        app, ["agent", "add", CARD_URL], input="remote-researcher\nnot-a-label\n"
    )

    assert result.exit_code == 1
    assert "not a label" in result.output
    assert not (tmp_path / "config" / "registry.yaml").exists()


async def test_plain_http_to_non_loopback_host_is_refused_before_any_request() -> None:
    def _fail_if_called(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no request should be made for a refused URL")

    transport = httpx.MockTransport(_fail_if_called)
    async with httpx.AsyncClient(transport=transport) as httpx_client:
        with pytest.raises(CardImportError, match="non-loopback"):
            await fetch_card_for_import(
                "http://example.internal/.well-known/agent-card.json", httpx_client=httpx_client
            )
