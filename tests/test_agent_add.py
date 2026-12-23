"""`agent-synedrion agent add <card-url>`: import an external A2A agent (M3, ADR-0008 §3-§4).

- a fetched card's name/skills/tags are shown to the user.
- entered labels are validated and written to config/registry.yaml.
- a plain http:// URL to a non-loopback host is refused before any request is made.
- JSON that is not an Agent Card is refused, and says what is missing.
- when the card itself needs a token, the user is asked where it is, and the card is fetched
  again with it. The token only goes to the server the user typed, and it is never a model's key
  or the token between our own servers.
- a failure doesn't repeat the address: it can have a password in it.
- an id that one of your agents already has is rejected.
- the user has to say which model it runs. Its price is looked up, a typo gets suggestions,
  and a model without a listed price can be priced by hand. `unknown` has to be typed.
- an invalid entered label is rejected with a clear message, not written.
"""

import shutil
from functools import partial
from pathlib import Path

import httpx
import litellm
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
from click.testing import Result
from external_agent import card_json
from typer.testing import CliRunner

import agent_synedrion.cli as cli_module
from agent_synedrion.cli import app
from agent_synedrion.leader.card_import import CardImportError, fetch_card

CONFIG = Path(__file__).resolve().parents[1] / "config"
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
def _settings(tmp_path: Path) -> None:
    (tmp_path / "config").mkdir()
    shutil.copy(CONFIG / "agent_synedrion.yaml", tmp_path / "config")


@pytest.fixture(autouse=True)
def _fake_fetch(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_fetch_card(_card_url: str) -> AgentCard:
        return _fake_card()

    monkeypatch.setattr(cli_module, "fetch_card", fake_fetch_card)


def test_fetched_card_name_and_skills_are_shown(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(
        app, ["agent", "add", CARD_URL], input="remote-researcher\nunknown\n\n\n"
    )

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
        input="remote-researcher\nunknown\nrole:researcher, tier:standard\nMY_TOKEN\n",
    )

    assert result.exit_code == 0
    registry = yaml.safe_load((tmp_path / "config" / "registry.yaml").read_text(encoding="utf-8"))
    [entry] = registry["external_agents"]
    assert entry["id"] == "remote-researcher"
    assert entry["card_url"] == CARD_URL
    assert entry["token_env"] == "MY_TOKEN"  # noqa: S105 -- an env var name, not a secret value
    assert entry["labels_add"] == ["role:researcher", "tier:standard"]


@pytest.fixture
def _price_map(monkeypatch: pytest.MonkeyPatch) -> None:
    listed = {"acme/strong": {"input_cost_per_token": 2e-6, "output_cost_per_token": 10e-6}}

    def get_model_info(model: str, **_: object) -> dict[str, object]:
        if model not in listed:
            raise litellm.exceptions.ModelNotMappedError(f"not mapped: {model}")
        return {**listed[model], "litellm_provider": "acme"}

    monkeypatch.setattr(litellm, "model_cost", listed)
    monkeypatch.setattr(litellm, "get_model_info", get_model_info)


LISTED = {"input_per_mtok": 2, "output_per_mtok": 10}


@pytest.mark.usefixtures("_price_map")
@pytest.mark.parametrize(
    ("answers", "saved"),
    [
        (["acme/strong", ""], ("acme/strong", LISTED, ["provider:acme"])),
        (["acme/strong", "provider:x"], ("acme/strong", LISTED, ["provider:x"])),
        (["", "acme/strnog", "acme/strong", ""], ("acme/strong", LISTED, ["provider:acme"])),
        (["acme/new", "", "2 10", ""], ("acme/new", LISTED, None)),
        (["acme/new", "", "", ""], ("acme/new", None, None)),
        (["acme/new", "unknown", ""], ("unknown", None, None)),
    ],
    ids=["listed", "own-provider-label", "empty-then-typo", "own-price", "no-price", "gives-up"],
)
def test_model_is_asked_and_priced(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, answers: list[str], saved: tuple[object, ...]
) -> None:
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(
        app, ["agent", "add", CARD_URL], input="\n".join(["remote", *answers, "", ""])
    )

    assert result.exit_code == 0, result.output
    not_listed = {"acme/strnog", "acme/new"} & set(answers)
    assert ("Did you mean: acme/strong" in result.output) == bool(not_listed)
    registry = yaml.safe_load((tmp_path / "config" / "registry.yaml").read_text())
    [entry] = registry["external_agents"]
    assert (entry["model"], entry.get("pricing"), entry.get("labels_add")) == saved


@pytest.mark.usefixtures("_price_map")
@pytest.mark.parametrize("price", ["cheap", "2", "-1 2", "nan 1"])
def test_price_that_is_not_two_amounts_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, price: str
) -> None:
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(
        app, ["agent", "add", CARD_URL], input=f"remote\nacme/new\n\n{price}\n\n\n"
    )

    assert result.exit_code == 1
    assert "not two prices" in result.output
    assert not (tmp_path / "config" / "registry.yaml").exists()


def test_invalid_label_is_rejected_and_nothing_is_written(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(
        app, ["agent", "add", CARD_URL], input="remote-researcher\nunknown\nnot-a-label\n"
    )

    assert result.exit_code == 1
    assert "not a label" in result.output
    assert not (tmp_path / "config" / "registry.yaml").exists()


@pytest.mark.parametrize("taken_by", ["models", "registry"])
def test_id_that_is_already_used_is_rejected(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, taken_by: str
) -> None:
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "config" / f"{taken_by}.yaml"
    path.write_text(
        "models: [{id: remote-researcher, litellm: acme/x}]"
        if taken_by == "models"
        else f"external_agents: [{{id: remote-researcher, card_url: '{CARD_URL}'}}]"
    )
    before = path.read_text()

    # Accepts the id the card proposes: an external agent chooses its own name.
    result = runner.invoke(app, ["agent", "add", CARD_URL], input="\n\n\n")

    assert result.exit_code == 1
    assert "already" in result.output
    assert "remote-researcher" in result.output
    assert path.read_text() == before
    assert taken_by == "registry" or not (tmp_path / "config" / "registry.yaml").exists()


async def test_plain_http_to_non_loopback_host_is_refused_before_any_request() -> None:
    def _fail_if_called(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no request should be made for a refused URL")

    with pytest.raises(CardImportError, match="non-loopback"):
        await fetch_card(
            "http://example.internal/.well-known/agent-card.json",
            transport=httpx.MockTransport(_fail_if_called),
        )


@pytest.mark.parametrize(
    ("body", "missing"),
    [
        ({}, "name"),
        ({"hello": "world"}, "name"),
        ({"name": "x", "description": "x", "version": "1"}, "supported_interfaces"),
        (card_json(skills=[]), "skills"),
        (card_json(skills=[{"id": "a", "name": "a", "description": "a"}]), "skills[0].tags"),
    ],
)
async def test_json_that_is_not_an_agent_card_is_refused(
    body: dict[str, object], missing: str
) -> None:
    transport = httpx.MockTransport(lambda _request: httpx.Response(200, json=body))

    with pytest.raises(CardImportError) as raised:
        await fetch_card("https://agent.example/card.json", transport=transport)
    assert "not an Agent Card" in str(raised.value)
    assert missing in str(raised.value)


class _CardBehindToken:
    """Serves a card to whoever has the token. Remembers every request."""

    def __init__(self, card: dict[str, object]) -> None:
        self._card = card
        self.asked: list[tuple[str, str | None]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        token = request.headers.get("authorization")
        self.asked.append((request.url.host, token))
        if token != "Bearer the-token":  # noqa: S105 -- not a real secret
            return httpx.Response(401)
        return httpx.Response(200, json=self._card)


def _add_from(
    server: _CardBehindToken, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, answers: str
) -> Result:
    transport = httpx.MockTransport(server)
    monkeypatch.setattr(cli_module, "fetch_card", partial(fetch_card, transport=transport))
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("REMOTE_TOKEN=the-token\nOLD_TOKEN=expired\n")
    return runner.invoke(app, ["agent", "add", "https://agent.example/card.json"], input=answers)


def test_card_behind_a_token(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    server = _CardBehindToken(card_json())

    result = _add_from(server, monkeypatch, tmp_path, "REMOTE_TOKEN\nr\nunknown\n\n")

    assert result.exit_code == 0, result.output
    registry = yaml.safe_load((tmp_path / "config" / "registry.yaml").read_text())
    [entry] = registry["external_agents"]
    assert (entry["id"], entry["token_env"]) == ("r", "REMOTE_TOKEN")
    assert server.asked == [("agent.example", None), ("agent.example", "Bearer the-token")]
    assert "the-token" not in result.output


@pytest.mark.parametrize("name", ["OUR_MODEL_KEY", "AGENT_SYNEDRION_TOKEN"])
@pytest.mark.parametrize("card_needs_token", [True, False])
def test_key_of_ours_is_never_sent_to_an_external_agent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, name: str, card_needs_token: bool
) -> None:
    monkeypatch.setenv(name, "ours")
    (tmp_path / "config" / "models.yaml").write_text(
        "models: [{id: a, litellm: acme/x, key_env: OUR_MODEL_KEY}]"
    )
    server = _CardBehindToken(card_json())
    if card_needs_token:
        result = _add_from(server, monkeypatch, tmp_path, f"{name}\n")
    else:
        monkeypatch.chdir(tmp_path)
        result = runner.invoke(app, ["agent", "add", CARD_URL], input=f"r\nunknown\n\n{name}\n")

    assert result.exit_code == 1
    assert f"{name} is your own" in result.output
    assert "Bearer ours" not in {token for _host, token in server.asked}
    assert not (tmp_path / "config" / "registry.yaml").exists()


@pytest.mark.parametrize("status", [404, None])
async def test_failure_does_not_repeat_a_password_in_the_address(status: int | None) -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        if status is None:
            raise httpx.ConnectError("All connection attempts failed", request=request)
        return httpx.Response(status)

    with pytest.raises(CardImportError) as raised:
        await fetch_card(
            "https://me:pass-word@agent.example/card.json?key=pass-word",
            transport=httpx.MockTransport(answer),
        )
    reason = f"HTTP {status}" if status else "All connection attempts failed"
    assert str(raised.value).endswith(f"the card at https://agent.example: {reason}")


@pytest.mark.parametrize("name", ["OLD_TOKEN", "NOT_SET"])
def test_card_behind_a_token_we_do_not_have(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, name: str
) -> None:
    server = _CardBehindToken(card_json())

    result = _add_from(server, monkeypatch, tmp_path, f"{name}\nr\n\n")

    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert ("401" if name == "OLD_TOKEN" else "not set") in result.output
    assert not (tmp_path / "config" / "registry.yaml").exists()


def test_token_for_the_card_does_not_go_to_another_server(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    server = _CardBehindToken(card_json(url="https://elsewhere.example/a2a"))

    result = _add_from(server, monkeypatch, tmp_path, "REMOTE_TOKEN\nr\n\n")

    assert result.exit_code == 1
    assert "another server" in result.output
    assert {host for host, _token in server.asked} == {"agent.example"}
