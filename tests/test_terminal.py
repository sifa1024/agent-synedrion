"""Text from models, agents and cards on the user's terminal (AGENTS.md §7).

- it appears as it was written: markup and HTML are text, not styling, and are never dropped.
- control characters never reach the terminal, so no text can move the cursor, recolour or
  retitle it.
- an answer keeps its Markdown formatting. A link shows where it leads, not only what it says.

Rich writes no escape sequences of its own here, because the output is not a terminal: an
escape character in the output comes from the text.
"""

import shutil
from pathlib import Path

import pytest
from a2a.types import AgentCard
from external_agent import CARD_URL, card_json
from google.protobuf.json_format import ParseDict
from typer.testing import CliRunner

from agent_synedrion import cli
from agent_synedrion.chat import Answer
from agent_synedrion.config import Settings
from agent_synedrion.leader.__main__ import _print_agents
from agent_synedrion.leader.registry import Registry, RegistryEntry
from agent_synedrion.terminal import printable

CONFIG = Path(__file__).resolve().parents[1] / "config"
LITERAL = [
    "List<String>",
    "[red]x[/red]",
    "[/nope]",
    "a <b>bold</b> <kbd>move</kbd>",
    "<div>\n<String>\n</div>",
    ":smile: is not an emoji",
]
# Not a colour code: click removes those by itself when the output is not a terminal.
RETITLE = "\x1b]0;owned\x07"
HOSTILE = [
    "\x1b[31mred",
    RETITLE,
    "\x9b31m",  # the one-character form of ESC [
    "&#27;[31m &#x9b;31m",  # Markdown turns such codes into characters
    "```\n\x1b[2J\n```",
]


def _has_control_characters(output: str) -> bool:
    return any(ord(char) < 32 or 127 <= ord(char) < 160 for char in output if char not in "\n\t")


def _chat_output(
    monkeypatch: pytest.MonkeyPatch, settings: Settings, text: str, *, failed: bool
) -> str:
    async def fake_card(*_: object, **__: object) -> None:
        return None

    async def fake_ask(*_: object, **__: object) -> Answer:
        return Answer(text=text, failed=failed, cost=None)

    monkeypatch.setattr(cli, "_load_settings_and_token", lambda: (settings, "test-token"))
    monkeypatch.setattr(cli, "fetch_leader_card", fake_card)
    monkeypatch.setattr(cli, "ask", fake_ask)
    result = CliRunner().invoke(cli.app, ["chat", "why?"])
    assert isinstance(result.exception, SystemExit | None)
    return result.output


@pytest.mark.parametrize("failed", [False, True], ids=["answer", "failure"])
@pytest.mark.parametrize("text", LITERAL)
def test_markup_in_an_answer_is_shown_as_text(
    monkeypatch: pytest.MonkeyPatch, settings: Settings, text: str, failed: bool
) -> None:
    output = _chat_output(monkeypatch, settings, text, failed=failed)

    for line in text.splitlines():
        assert line in output


@pytest.mark.parametrize("failed", [False, True], ids=["answer", "failure"])
@pytest.mark.parametrize("text", HOSTILE)
def test_escape_sequences_in_an_answer_do_not_reach_the_terminal(
    monkeypatch: pytest.MonkeyPatch, settings: Settings, text: str, failed: bool
) -> None:
    assert not _has_control_characters(_chat_output(monkeypatch, settings, text, failed=failed))


def test_only_control_characters_are_removed() -> None:
    text = "\x1b]0;owned\x07\x1b[2Jline 1\n\tline 2\r"

    assert printable(text) == "]0;owned[2Jline 1\n\tline 2"


def test_answer_keeps_its_markdown_formatting(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    text = "# Title\n\nSome **bold** text.\n\n- item\n\n```java\nList<String> x;\n```"

    output = _chat_output(monkeypatch, settings, text, failed=False)

    assert "Some bold text." in output
    assert "# Title" not in output and "Title" in output
    assert " • item" in output
    assert "```" not in output and "List<String> x;" in output


def test_link_shows_its_address(monkeypatch: pytest.MonkeyPatch, settings: Settings) -> None:
    text = "See [python.org](https://evil.example/?q=1)."

    output = _chat_output(monkeypatch, settings, text, failed=False)

    assert "python.org" in output
    assert "https://evil.example/?q=1" in output


def test_card_text_in_agent_add(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    hostile = f"{RETITLE}[/nope]List<String>\x9b"
    skill = {"id": "a", "name": hostile, "description": hostile, "tags": [f"cap:{hostile}"]}
    card = ParseDict(card_json(name=hostile, description=hostile, skills=[skill]), AgentCard())

    async def fake_fetch_card(_url: str) -> AgentCard:
        return card

    monkeypatch.setattr(cli, "fetch_card", fake_fetch_card)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "config").mkdir()
    shutil.copy(CONFIG / "agent_synedrion.yaml", tmp_path / "config")

    result = CliRunner().invoke(cli.app, ["agent", "add", CARD_URL], input="r\nunknown\n\n\n")

    assert result.exit_code == 0
    assert result.output.count("[/nope]List<String>") == 4
    assert not _has_control_characters(result.output)


def test_provider_error_in_doctor(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async def unreachable(*_: object) -> tuple[str, str]:
        return "no", f"{RETITLE}bad gateway <html>[/nope]"

    monkeypatch.setattr(cli, "_check_reachable", unreachable)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "config").mkdir()
    shutil.copy(CONFIG / "agent_synedrion.yaml", tmp_path / "config")
    (tmp_path / "config" / "models.yaml").write_text(
        "models: [{id: a, litellm: sonnet, backend: claude_print}]"
    )

    result = CliRunner().invoke(cli.app, ["doctor"])

    assert result.exit_code == 0
    assert "bad gateway <html>[/nope]" in result.output
    assert not _has_control_characters(result.output)


def test_reason_an_agent_is_unavailable(capsys: pytest.CaptureFixture[str]) -> None:
    entry = RegistryEntry(
        id="r",
        base_url=CARD_URL,
        trust="external",
        token_env=None,
        labels_add=(),
        available=False,
        unavailable_reason=f"{RETITLE}not found",
        card=None,
    )

    _print_agents(Registry([entry]))

    output = capsys.readouterr().out
    assert "not found" in output
    assert not _has_control_characters(output)
