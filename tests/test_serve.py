"""`agent-synedrion serve`: two processes, and no model keys in the leader's (M3.5).

- the leader's environment has what it needs and nothing else: no model key, wherever it was set.
- a missing token, no models, or a port in use stops with a clear message, before any
  process is started.
- the agent host builds one card and one backend per model, at the URL the leader will ask.
"""

import socket
from pathlib import Path

import pytest
from typer.testing import CliRunner

from agent_synedrion.agent.__main__ import build_agents
from agent_synedrion.agent.backends.claude_print import ClaudePrintBackend
from agent_synedrion.agent.backends.codex_exec import CodexExecBackend
from agent_synedrion.agent.backends.litellm_sdk import LiteLLMBackend
from agent_synedrion.cli import app
from agent_synedrion.config import ExternalAgentEntry, ModelEntry, Settings
from agent_synedrion.serve import ServeError, leader_environment, run_services

CONFIG = Path(__file__).resolve().parents[1] / "config"


def test_leader_environment_has_no_model_keys(settings: Settings) -> None:
    keys = {
        "GEMINI_API_KEY": "named by a model",
        "OPENAI_API_KEY": "only exported in the shell, named by no key_env",
        "AWS_SECRET_ACCESS_KEY": "a name we have never heard of",
    }
    needed = {
        "PATH": "/bin",
        "HTTPS_PROXY": "http://proxy.example",  # external agents may only be reachable so
        "AGENT_SYNEDRION_TOKEN": "shared",
        "REMOTE_TOKEN": "remote",
    }

    result = leader_environment(
        {**keys, **needed},
        settings=settings,
        external_agents=[
            ExternalAgentEntry(id="r", card_url="https://example.invalid", token_env="REMOTE_TOKEN")  # noqa: S106
        ],
    )

    assert result == needed


def test_port_in_use_is_reported_before_starting_anything(settings: Settings) -> None:
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        settings.leader.port = other.getsockname()[1]
        settings.agent_host.port = 0  # any free port

        said: list[str] = []
        with pytest.raises(ServeError, match="already running"):
            run_services(settings, agent_host_env={}, leader_env={}, say=said.append)
    assert said == []


def _project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "config").mkdir()
    committed = (CONFIG / "agent_synedrion.yaml").read_text(encoding="utf-8")
    (tmp_path / "config" / "agent_synedrion.yaml").write_text(committed, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("AGENT_SYNEDRION_TOKEN", raising=False)


@pytest.mark.parametrize("command", ["serve", "chat"])
def test_missing_token_says_how_to_make_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    _project(tmp_path, monkeypatch)
    (tmp_path / ".env").write_text("AGENT_SYNEDRION_TOKEN=\n", encoding="utf-8")

    result = CliRunner().invoke(app, [command])

    assert result.exit_code == 1
    assert "AGENT_SYNEDRION_TOKEN is not set" in result.output


def test_no_models_says_where_to_add_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _project(tmp_path, monkeypatch)
    (tmp_path / ".env").write_text("AGENT_SYNEDRION_TOKEN=abc\n", encoding="utf-8")

    result = CliRunner().invoke(app, ["serve"])

    assert result.exit_code == 1
    assert "models.yaml" in result.output


def test_agent_host_builds_an_agent_per_model(settings: Settings) -> None:
    agents = build_agents(
        [
            ModelEntry(id="api", litellm="lm_studio/x", tier="local"),
            ModelEntry(id="cli", litellm="sonnet", backend="claude_print"),
            ModelEntry(id="codex", litellm="gpt-x", backend="codex_exec"),
        ],
        settings,
    )

    assert isinstance(agents["api"][1], LiteLLMBackend)
    assert isinstance(agents["cli"][1], ClaudePrintBackend)
    assert isinstance(agents["codex"][1], CodexExecBackend)
    assert agents["cli"][0].supported_interfaces[0].url == "http://127.0.0.1:8701/agents/cli/"
