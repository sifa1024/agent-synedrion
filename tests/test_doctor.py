"""`agent-synedrion doctor`: one minimal call per model, reachable? price known? labels? (M2).

- a model that answers is reported reachable, with its price-known flag and labels.
- a model whose call fails is reported not reachable, without crashing the whole command.
- a `claude_print` model says that its cost is an equivalent, not a bill.
- it says which model answered. For a `claude_print` model set up with an alias, it says that
  the alias moves; for Fable, that it may cost money.
- an invalid config/models.yaml says what is wrong, without repeating the values in it.
- missing config/models.yaml exits with a clear message instead of a traceback.
"""

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import litellm
import pytest
from typer.testing import CliRunner

from agent_synedrion.agent.backends import factory
from agent_synedrion.agent.backends.fake import FakeBackend
from agent_synedrion.cli import app

runner = CliRunner()


def _fake_response(content: str = "ok") -> SimpleNamespace:
    usage = SimpleNamespace(prompt_tokens=3, completion_tokens=1, completion_tokens_details=None)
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


def _write_models_yaml(tmp_path: Path) -> None:
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "models.yaml").write_text(
        "models:\n  - id: reachable-model\n    litellm: acme/good\n"
        "  - id: broken-model\n    litellm: acme/bad\n",
        encoding="utf-8",
    )


def test_doctor_reports_reachable_and_unreachable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    _write_models_yaml(tmp_path)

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


def test_doctor_says_claude_print_cost_is_not_a_bill(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(factory, "build_backend_for_entry", lambda *_, **__: FakeBackend())
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "models.yaml").write_text(
        "models:\n  - {id: on-login, litellm: claude-sonnet-5-5, backend: claude_print}\n",
        encoding="utf-8",
    )

    result = runner.invoke(app, ["doctor"])

    assert result.exit_code == 0
    [on_login] = [line for line in result.output.splitlines() if "on-login: calls" in line]
    assert "not a bill" in on_login


@pytest.mark.parametrize(
    ("entry", "expected"),
    [
        (
            "{id: c, litellm: sonnet, backend: claude_print, key_env: secret-value}",
            "takes no key_env",
        ),
        ("{id: c, litellm: acme/x, api_key: secret-value}", "api_key: Extra inputs"),
    ],
    ids=["key-for-claude-print", "unknown-field"],
)
def test_invalid_models_file_is_explained_without_its_values(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, entry: str, expected: str
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "models.yaml").write_text(f"models:\n  - {entry}\n", encoding="utf-8")

    result = runner.invoke(app, ["doctor"])

    assert result.exit_code == 1
    assert expected in result.output
    assert "secret-value" not in result.output


def test_doctor_without_models_file_exits_cleanly(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["doctor"])

    assert result.exit_code == 1
    assert "models.yaml" in result.output


def _models_command(
    command: list[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    model: str,
    backend: str = "claude_print",
) -> str:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("COLUMNS", "200")
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "models.yaml").write_text(
        f"models:\n  - {{id: a, litellm: {model}, backend: {backend}}}\n", encoding="utf-8"
    )
    result = runner.invoke(app, command)
    assert result.exit_code == 0, result.output
    return result.output


@pytest.mark.parametrize("command", [["agent", "list"], ["doctor"]])
@pytest.mark.parametrize(
    ("model", "backend", "shown", "alias_note"),
    [
        ("claude-sonnet-5-5", "claude_print", "claude-sonnet-5-5 (Claude Code)", False),
        ("sonnet", "claude_print", "sonnet (Claude Code)", True),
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
