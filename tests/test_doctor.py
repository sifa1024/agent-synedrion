"""`agent-synedrion doctor`: one minimal call per model, reachable? price known? labels? (M2).

- a model that answers is reported reachable, with its price-known flag and labels.
- a model whose call fails is reported not reachable, without crashing the whole command.
- a model that uses the user's login in a CLI says that its cost is an equivalent, not a bill.
  For Codex it also says when it can cost money after all, and which file of the user's it sends.
- it says which model answered. For a `claude_print` model set up with an alias, it says that
  the alias moves; for Fable, that it may cost money.
- an invalid config/models.yaml says what is wrong, without repeating the values in it.
- it shows who plays each role: the user's table, and the roles they left to the score. A role or
  an agent in it that doesn't exist stops `doctor` and `serve` before anything is called.
- without any agent it exits with a clear message instead of a traceback. External agents alone
  are enough.
"""

import shutil
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import litellm
import pytest
import yaml
from typer.testing import CliRunner

from agent_synedrion import cli
from agent_synedrion.agent.backends import factory
from agent_synedrion.agent.backends.fake import FakeBackend
from agent_synedrion.cli import app

CONFIG = Path(__file__).resolve().parents[1] / "config"
runner = CliRunner()


def _fake_response(content: str = "ok") -> SimpleNamespace:
    usage = SimpleNamespace(
        prompt_tokens=3,
        prompt_tokens_details=None,
        completion_tokens=1,
        completion_tokens_details=None,
    )
    message = SimpleNamespace(content=content)
    return SimpleNamespace(
        choices=[SimpleNamespace(message=message)], usage=usage, model="acme/model-20260101"
    )


@pytest.fixture(autouse=True)
def _fake_model_info(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_get_model_info(model: str, **_: object) -> dict[str, object]:
        return {
            "input_cost_per_token": 10e-6,
            "output_cost_per_token": 30e-6,
            "litellm_provider": "acme",
        }

    monkeypatch.setattr(litellm, "get_model_info", fake_get_model_info)
    monkeypatch.setattr(litellm, "completion_cost", lambda **_: 0.001)


def _project(monkeypatch: pytest.MonkeyPatch, folder: Path, models: str, pins: str = "") -> None:
    """A project folder with these models, the committed roles, and the user's table `pins`."""
    monkeypatch.chdir(folder)
    monkeypatch.setenv("COLUMNS", "200")
    shutil.copytree(CONFIG / "roles", folder / "config" / "roles")
    settings = yaml.safe_load((CONFIG / "agent_synedrion.yaml").read_text(encoding="utf-8"))
    settings["assignment"]["pins"] = yaml.safe_load(f"{{{pins}}}")
    (folder / "config" / "agent_synedrion.yaml").write_text(yaml.safe_dump(settings))
    (folder / "config" / "models.yaml").write_text(f"models:\n{models}", encoding="utf-8")


def test_doctor_reports_reachable_and_unreachable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _project(
        monkeypatch,
        tmp_path,
        "  - {id: reachable-model, litellm: acme/good}\n"
        "  - {id: broken-model, litellm: acme/bad}\n",
    )

    async def fake_acompletion(model: str, **_: Any) -> SimpleNamespace:
        if model == "acme/bad":
            raise RuntimeError("simulated provider outage")
        return _fake_response()

    monkeypatch.setattr(litellm, "acompletion", fake_acompletion)

    result = runner.invoke(app, ["doctor"])

    assert result.exit_code == 0
    assert "reachable-model" in result.output
    assert "broken-model" in result.output
    assert "simulated provider outage" in result.output


@pytest.mark.parametrize(
    ("model", "backend", "warns_of_credits"),
    [("claude-sonnet-5-5", "claude_print", False), ("gpt-6.2-sol", "codex_exec", True)],
)
def test_doctor_says_cost_of_a_cli_is_not_a_bill(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    model: str,
    backend: str,
    warns_of_credits: bool,
) -> None:
    monkeypatch.setattr(factory, "build_backend_for_entry", lambda *_, **__: FakeBackend())
    _project(
        monkeypatch,
        tmp_path,
        f"  - {{id: on-login, litellm: {model}, backend: {backend}}}\n",
    )

    result = runner.invoke(app, ["doctor"])

    assert result.exit_code == 0
    [on_login] = [line for line in result.output.splitlines() if "on-login: calls" in line]
    assert "not a bill" in on_login
    assert ("goes on with credits" in result.output) is warns_of_credits
    assert ("your own ~/.codex/AGENTS.md" in result.output) is (backend == "codex_exec")


@pytest.mark.parametrize(
    ("entry", "expected"),
    [
        (
            "{id: c, litellm: sonnet, backend: claude_print, key_env: secret-value}",
            "takes no key_env",
        ),
        (
            "{id: c, litellm: gpt-x, backend: codex_exec, key_env: secret-value}",
            "uses your Codex login, so it takes no key_env",
        ),
        (
            "{id: c, litellm: openai/gpt-x, tools: [web-search]}",
            "works with Claude Code and Codex only",
        ),
        ("{id: c, litellm: acme/x, api_key: secret-value}", "api_key: Extra inputs"),
    ],
    ids=["key-for-claude-print", "key-for-codex-exec", "tool", "unknown-field"],
)
def test_invalid_models_file_is_explained_without_its_values(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, entry: str, expected: str
) -> None:
    _project(monkeypatch, tmp_path, f"  - {entry}\n")

    result = runner.invoke(app, ["doctor"])

    assert result.exit_code == 1
    assert expected in result.output
    assert "secret-value" not in result.output


def test_doctor_without_models_file_exits_cleanly(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _project(monkeypatch, tmp_path, "")
    (tmp_path / "config" / "models.yaml").unlink()

    result = runner.invoke(app, ["doctor"])

    assert result.exit_code == 1
    assert "models.yaml" in result.output


def test_doctor_with_external_agents_only_shows_the_roles(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _project(monkeypatch, tmp_path, "", pins="main: theirs")
    (tmp_path / "config" / "models.yaml").unlink()
    (tmp_path / "config" / "registry.yaml").write_text(
        "external_agents: [{id: theirs, card_url: 'https://agent.example/card.json'}]"
    )

    result = runner.invoke(app, ["doctor"])

    assert result.exit_code == 0, result.output
    [main] = [line for line in result.output.splitlines() if "main" in line]
    assert "theirs" in main


def _models_command(
    command: list[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    model: str,
    backend: str = "claude_print",
) -> str:
    _project(monkeypatch, tmp_path, f"  - {{id: a, litellm: {model}, backend: {backend}}}\n")
    result = runner.invoke(app, command)
    assert result.exit_code == 0, result.output
    return result.output


@pytest.mark.parametrize("command", [["agent", "list"], ["doctor"]])
@pytest.mark.parametrize(
    ("model", "backend", "shown", "alias_note"),
    [
        ("claude-sonnet-5-5", "claude_print", "claude-sonnet-5-5 (Claude Code)", False),
        ("sonnet", "claude_print", "sonnet (Claude Code)", True),
        ("gpt-6.2-sol", "codex_exec", "gpt-6.2-sol (Codex)", False),
        ("acme/frontier", "litellm", "acme/frontier", False),
    ],
)
def test_configured_model_is_shown(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    command: list[str],
    model: str,
    backend: str,
    shown: str,
    alias_note: bool,
) -> None:
    monkeypatch.setattr(factory, "build_backend_for_entry", lambda *_, **__: FakeBackend())

    output = _models_command(command, monkeypatch, tmp_path, model=model, backend=backend)

    assert shown in output
    assert ("always means the newest" in output) == alias_note


@pytest.mark.parametrize("command", [["agent", "list"], ["doctor"]])
def test_fable_comes_with_a_warning_about_usage_credits(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, command: list[str]
) -> None:
    monkeypatch.setattr(factory, "build_backend_for_entry", lambda *_, **__: FakeBackend())

    output = _models_command(command, monkeypatch, tmp_path, model="claude-fable-5-2")

    assert "usage credits" in output
    assert "not a bill" not in output


def test_doctor_says_which_model_answered(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    backend = FakeBackend(model="claude-opus-4-8", instead_of="claude-opus-5-6")
    monkeypatch.setattr(factory, "build_backend_for_entry", lambda *_, **__: backend)

    output = _models_command(["doctor"], monkeypatch, tmp_path, model="claude-opus-5-6")

    assert "answered by claude-opus-4-8 instead of claude-opus-5-6" in output


TWO_MODELS = "  - {id: my-opus, litellm: acme/x}\n  - {id: my-gpt, litellm: acme/y}\n"


def test_doctor_shows_who_plays_each_role(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(factory, "build_backend_for_entry", lambda *_, **__: FakeBackend())
    _project(monkeypatch, tmp_path, TWO_MODELS, "programmer: [my-gpt, my-opus], main: my-opus")

    result = runner.invoke(app, ["doctor"])

    assert result.exit_code == 0
    rows = [line.strip("│ ").split("│") for line in result.output.splitlines() if "│" in line]
    shown = {row[0].strip(): row[1].strip() for row in rows if len(row) == 2}
    assert shown == {
        "answerer": "best score",
        "main": "my-opus",
        "programmer": "my-gpt, my-opus",
        "researcher": "best score",
        "verifier": "best score",
        "worker": "best score",
    }


@pytest.mark.parametrize("command", ["doctor", "serve"])
@pytest.mark.parametrize(
    ("pins", "expected"),
    [
        ("programer: my-opus", "assignment.pins.programer: there is no such role. Roles: answerer"),
        ("programmer: [my-opus, sk-1]", "assignment.pins.programmer.1: there is no agent with"),
        ("main: sk-1", "Yours: my-opus, my-gpt"),
        ("main: []", "assignment.pins.main: "),
    ],
)
def test_unknown_name_in_the_table_is_a_config_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, command: str, pins: str, expected: str
) -> None:
    def nobody_is_called(*_: object, **__: object) -> None:
        raise AssertionError("a call before the config was checked")

    monkeypatch.setenv("AGENT_SYNEDRION_TOKEN", "test-token")
    monkeypatch.setattr(factory, "build_backend_for_entry", nobody_is_called)
    monkeypatch.setattr(cli, "run_services", nobody_is_called)
    _project(monkeypatch, tmp_path, TWO_MODELS, pins)

    result = runner.invoke(app, [command])

    assert result.exit_code == 1, result.output
    assert expected in result.output
    assert "agent_synedrion.yaml" in result.output
    assert "sk-1" not in result.output
