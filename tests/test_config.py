"""Config files: the committed defaults load, and unsafe values are refused.

- `config/agent_synedrion.yaml`, every mode and every role it ships with are valid.
- a role is a file: its id is the name of the file, and a mode's own roles must be there.
- models.yaml and registry.yaml may be missing or list nothing.
- a server can't be configured to listen beyond this machine (AGENTS.md §7).
- a provider's CLI gets one call at a time by default, other models two.
- IPv6 is refused with a message that says what to use: `serve` can't handle it.
- a limit can't be zero, negative or infinite, which would switch it off.
- a wrong file is explained by file, line and field, never by its content: a key pasted in
  the wrong place must not end up on screen.
- two agents can't have the same id: one would silently answer for the other.
- `.env` is read the way other tools read it: quotes, `export`, comments, the last line wins.
  A value is never expanded, because a key can contain `$`; `doctor` gets the same values.
"""

import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError
from typer.testing import CliRunner

from agent_synedrion.cli import app
from agent_synedrion.config import (
    ConfigError,
    ModelEntry,
    Settings,
    load_external_agents,
    load_mode,
    load_model_entries,
    load_roles,
    load_settings,
    read_dotenv,
    with_budget,
)
from agent_synedrion.leader.__main__ import build_mode

CONFIG = Path(__file__).resolve().parents[1] / "config"


def test_committed_config_is_valid() -> None:
    load_settings(CONFIG / "agent_synedrion.yaml")

    roles = load_roles(CONFIG / "roles")
    subtask_roles = {role.id for role in roles.values() if role.for_subtasks}
    assert subtask_roles == {"worker", "programmer", "researcher"}
    modes = {path.stem for path in (CONFIG / "modes").glob("*.yaml")}
    assert modes == {"single", "delegate"}  # `auto` chooses between these two
    for mode_id in modes:
        slots = load_mode(CONFIG / "modes", mode_id).slots
        assert slots
        assert all(slot.role in roles for slot in slots)


@pytest.mark.parametrize("content", [None, "", "models:\nexternal_agents:\n"])
def test_no_models_and_no_external_agents_is_valid(tmp_path: Path, content: str | None) -> None:
    path = tmp_path / "some.yaml"
    if content is not None:
        path.write_text(content, encoding="utf-8")

    assert load_model_entries(path) == []
    assert load_external_agents(path) == []


def test_cli_answers_one_call_at_a_time_unless_the_user_says_so() -> None:
    entries = [
        ModelEntry(id="a", litellm="acme/x"),
        ModelEntry(id="b", litellm="sonnet", backend="claude_print"),
        ModelEntry(id="c", litellm="sonnet", backend="claude_print", max_concurrent=3),
        ModelEntry(id="d", litellm="gpt-x", backend="codex_exec"),
    ]
    assert [entry.max_concurrent for entry in entries] == [2, 1, 3, 1]


@pytest.mark.parametrize("address", ["0.0.0.0", "192.168.1.10", "::"])  # noqa: S104
def test_only_loopback_addresses_are_allowed(settings: Settings, address: str) -> None:
    raw = settings.model_dump()
    raw["leader"]["bind"] = address
    with pytest.raises(ValidationError, match="loopback"):
        Settings.model_validate(raw)


def test_ipv6_is_refused_with_a_clear_message(settings: Settings) -> None:
    raw = settings.model_dump()
    raw["leader"]["bind"] = "::1"
    with pytest.raises(ValidationError, match=r"IPv6 is not supported, use 127\.0\.0\.1"):
        Settings.model_validate(raw)


@pytest.mark.parametrize(
    ("limit", "value"),
    [
        ("budget_cap_usd", 0),
        ("budget_cap_usd", float("inf")),
        ("max_calls_per_question", 0),
        ("question_timeout_s", -1),
    ],
)
def test_limits_cannot_be_switched_off(settings: Settings, limit: str, value: Any) -> None:
    raw = settings.model_dump()
    raw["limits"][limit] = value
    with pytest.raises(ValidationError):
        Settings.model_validate(raw)


def test_a_budget_is_the_users_choice(settings: Settings) -> None:
    assert load_settings(CONFIG / "agent_synedrion.yaml").limits.budget_cap_usd is None
    assert with_budget(settings, 3).limits.budget_cap_usd == 3


@pytest.mark.parametrize("budget", [None, 0, float("nan"), float("inf"), "a lot"])
def test_one_question_cannot_switch_the_budget_off(settings: Settings, budget: object) -> None:
    with pytest.raises(ConfigError, match="the budget of a question"):
        with_budget(settings, budget)


SECRET = "sk-secret-value"  # noqa: S105 -- not a real key
_SETTINGS = (CONFIG / "agent_synedrion.yaml").read_text(encoding="utf-8")
_REGISTRY_SAME = "  - id: same\n    card_url: https://agent.example/card.json\n"
_REGISTRY = "external_agents:\n  - id: r\n    card_url: https://agent.example/card.json\n"


def _project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **files: str) -> None:
    """A project folder with a token, one model, and `files` (name without .yaml: content)."""
    models = "models:\n  - {id: a, litellm: sonnet, backend: claude_print}\n"
    (tmp_path / "config").mkdir()
    for name, content in {"agent_synedrion": _SETTINGS, "models": models, **files}.items():
        (tmp_path / "config" / f"{name}.yaml").write_text(content, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("AGENT_SYNEDRION_TOKEN", "test-token")


@pytest.mark.parametrize(
    ("command", "name", "content", "where"),
    [
        (
            ["serve"],
            "registry",
            f"{_REGISTRY}    token: {SECRET}\n",
            "line 4: external_agents.0.token",
        ),
        (
            ["serve"],
            "registry",
            f"{_REGISTRY}    trust: {SECRET}\n",
            "line 4: external_agents.0.trust",
        ),
        (
            ["serve"],
            "registry",
            f"{_REGISTRY}    labels_add: [{SECRET}]\n",
            "external_agents.0.labels_add",
        ),
        (
            ["serve"],
            "registry",
            f"{_REGISTRY}    labels_add: [{SECRET}:x]\n",
            "external_agents.0.labels_add",
        ),
        (["serve"], "registry", f"{_REGISTRY}    {SECRET}: x\n", "line 4: external_agents.0.?"),
        (["serve"], "registry", f"{_REGISTRY}  bad: [{SECRET}\n", "registry.yaml, line"),
        (["serve"], "registry", f"- {SECRET}\n", "registry.yaml, line 1: the whole file"),
        (
            ["agent", "add", "http://127.0.0.1:9/card.json"],
            "registry",
            f"a: b: {SECRET}\n",
            "line 1",
        ),
        (
            ["serve"],
            "models",
            f"models:\n  - id: a\n    litellm: [{SECRET}]\n",
            "line 3: models.0.litellm",
        ),
        (
            ["doctor"],
            "models",
            f"models:\n  - &x {{id: a}}\n  - *{SECRET}\n",
            "models.yaml, line 3",
        ),
        (
            ["agent", "list"],
            "models",
            f"models:\n- {{id: a, litellm: b, labels_add: [{SECRET}]}}\n",
            "line 2",
        ),
        (["chat"], "agent_synedrion", _SETTINGS.replace("127.0.0.1", SECRET), "leader.bind"),
    ],
)
def test_wrong_file_is_explained_without_its_content(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    command: list[str],
    name: str,
    content: str,
    where: str,
) -> None:
    _project(tmp_path, monkeypatch, **{name: content})

    result = CliRunner().invoke(app, command)

    assert isinstance(result.exception, SystemExit), "a traceback, which shows the value"
    assert result.exit_code == 1
    assert f"{name}.yaml, line" in result.output
    assert where in result.output
    assert SECRET not in result.output


def test_leader_explains_a_wrong_role_file_without_its_content(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _project(tmp_path, monkeypatch)
    for folder, name in [("modes", "single"), ("roles", "answerer")]:
        (tmp_path / "config" / folder).mkdir()
        content = yaml.safe_load((CONFIG / folder / f"{name}.yaml").read_text(encoding="utf-8"))
        if folder == "roles":
            content["key"] = SECRET
        (tmp_path / "config" / folder / f"{name}.yaml").write_text(yaml.safe_dump(content))

    leader = subprocess.run(
        [sys.executable, "-m", "agent_synedrion.leader"],
        capture_output=True,
        text=True,
        check=False,
    )

    assert leader.returncode == 1
    assert "answerer.yaml, line" in leader.stderr
    assert "Traceback" not in leader.stderr
    assert SECRET not in leader.stderr


def test_unreadable_character_is_a_config_error(tmp_path: Path) -> None:
    path = tmp_path / "models.yaml"
    path.write_text(f"models: {SECRET}\0", encoding="utf-8")

    with pytest.raises(ConfigError) as raised:
        load_model_entries(path)
    assert str(raised.value) == f"{path}: not valid YAML"


_MODEL = "{id: same, litellm: sonnet, backend: claude_print}"


@pytest.mark.parametrize("command", [["serve"], ["doctor"], ["agent", "list"]])
def test_two_models_with_one_id_are_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, command: list[str]
) -> None:
    monkeypatch.setattr("agent_synedrion.cli.run_services", lambda *_, **__: None)
    monkeypatch.setattr("agent_synedrion.cli._check_reachable", _reachable)
    _project(tmp_path, monkeypatch, models=f"models:\n  - {_MODEL}\n  - {_MODEL}\n")

    result = CliRunner().invoke(app, command)

    assert result.exit_code == 1
    assert "models.1 in config/models.yaml has the same id as models.0" in result.output


async def _reachable(*_: object) -> tuple[str, str]:
    return "yes", ""


@pytest.mark.parametrize("command", [["serve"], ["doctor"], ["agent", "list"]])
def test_external_agent_with_the_id_of_a_model_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, command: list[str]
) -> None:
    monkeypatch.setattr("agent_synedrion.cli.run_services", lambda *_, **__: None)
    monkeypatch.setattr("agent_synedrion.cli._check_reachable", _reachable)
    _project(
        tmp_path,
        monkeypatch,
        models=f"models:\n  - {_MODEL}\n",
        registry=_REGISTRY + _REGISTRY_SAME,
    )

    result = CliRunner().invoke(app, command)

    assert result.exit_code == 1
    assert "external_agents.1 in config/registry.yaml has the same id as models.0" in result.output


@pytest.mark.parametrize("command", ["serve", "doctor"])
@pytest.mark.parametrize("name", ["OUR_MODEL_KEY", "AGENT_SYNEDRION_TOKEN"])
def test_external_agent_never_gets_a_key_of_ours(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, command: str, name: str
) -> None:
    """The leader would hold it, and send it to that agent's server as its token."""
    monkeypatch.setattr("agent_synedrion.cli.run_services", lambda *_, **__: None)
    monkeypatch.setattr("agent_synedrion.cli._check_reachable", _reachable)
    _project(
        tmp_path,
        monkeypatch,
        models="models:\n  - {id: a, litellm: acme/x, key_env: OUR_MODEL_KEY}\n",
        registry=f"{_REGISTRY}    token_env: {name}\n",
    )

    result = CliRunner().invoke(app, [command])

    assert result.exit_code == 1
    assert "external_agents.0.token_env in config/registry.yaml names a key" in result.output


@pytest.mark.parametrize(
    ("line", "value"),
    [
        ("KEY=plain", "plain"),
        ('KEY="quoted"', "quoted"),
        ("KEY='single # quoted'", "single # quoted"),
        ("export KEY=exported", "exported"),
        ("KEY=value # a comment", "value"),
        ("KEY=no#comment", "no#comment"),
        ("KEY=\nKEY=filled in further down", "filled in further down"),
        ("KEY=a$b${HOME}c", "a$b${HOME}c"),
        ("KEY=", ""),
        ("KEY", None),
        ("# KEY=commented out", None),
    ],
)
def test_dotenv_line(tmp_path: Path, line: str, value: str | None) -> None:
    path = tmp_path / ".env"
    path.write_text(f"BEFORE=1\n{line}\nAFTER=2\n", encoding="utf-8")

    values = read_dotenv(path)

    assert values.get("KEY") == value
    assert (values["BEFORE"], values["AFTER"]) == ("1", "2")


def test_no_dotenv_file_means_no_values(tmp_path: Path) -> None:
    assert read_dotenv(tmp_path / ".env") == {}


def test_doctor_reads_dotenv_before_litellm_does(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """LiteLLM loads `.env` itself while being imported, and expands `${...}` in it."""
    _project(tmp_path, monkeypatch)
    shutil.copytree(CONFIG / "roles", tmp_path / "config" / "roles")
    (tmp_path / ".env").write_text("SOME_KEY=a${HOME}b\n")
    code = """
import os, sys
class StopAtLiteLLM:
    def find_spec(self, name, *_):
        if name == "litellm":
            print(os.environ.get("SOME_KEY"), flush=True)
            os._exit(0)
sys.meta_path.insert(0, StopAtLiteLLM())
from agent_synedrion.cli import main
sys.argv = ["agent-synedrion", "doctor"]
main()
"""
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-c", code], cwd=tmp_path, capture_output=True, text=True, check=True
    )
    assert result.stdout == "a${HOME}b\n"


def test_role_id_is_the_name_of_its_file(tmp_path: Path) -> None:
    role = yaml.safe_load((CONFIG / "roles" / "worker.yaml").read_text(encoding="utf-8"))
    (tmp_path / "critic.yaml").write_text(yaml.safe_dump(role), encoding="utf-8")

    with pytest.raises(ConfigError, match=r"critic\.yaml: id: must be the same"):
        load_roles(tmp_path)


@pytest.mark.parametrize("missing", ["worker", "answerer"])
def test_mode_without_its_role_is_a_config_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, missing: str
) -> None:
    for folder in ("modes", "roles"):
        shutil.copytree(CONFIG / folder, tmp_path / "config" / folder)
    (tmp_path / "config" / "roles" / f"{missing}.yaml").unlink()
    monkeypatch.chdir(tmp_path)

    with pytest.raises(ConfigError, match=rf"no {missing}\.yaml"):
        build_mode("auto")
