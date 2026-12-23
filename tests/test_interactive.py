"""`chat` without a question: an interactive chat with commands (ADR-0010, M4.5).

- Enter sends; `\\` and Enter, or Esc and Enter, starts another line, and pasted text keeps its
  lines. Commands and their values are completed
- an empty line does nothing; `/exit` and Ctrl-D leave
- a line is a command if it starts with `/` and letters; an unknown one is not sent to anybody
- `/model`, `/mode` and `/check` count from the next question on, for this chat only; what `chat`
  was started with counts until then
- `/new` starts another conversation; `/cost` adds up the one that goes on
- a leader that can't be reached for one question doesn't end the chat
- `/usage` asks only the CLIs the user's models use; one that fails is no crash
- `/model add` offers what each login and key has. Any other name can be typed, also if there is no
  list. The new line in `models.yaml` leaves the rest as it is, or nothing is written
- text from a CLI or a provider's list is shown as it is, never as markup
"""

import io
from collections.abc import Callable, Mapping
from pathlib import Path

import pytest
from prompt_toolkit.application import create_app_session
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput
from rich.console import Console
from rich.text import TextType

from agent_synedrion import interactive, model_picker
from agent_synedrion.chat import Answer, ChatError
from agent_synedrion.common.metadata import BUDGET, CHECK, MAIN_AGENT, MODE
from agent_synedrion.common.schemas import CallCost, CostReport
from agent_synedrion.config import (
    ConfigError,
    ExternalAgentEntry,
    ModelEntry,
    Settings,
    add_model_entry,
    load_model_entries,
)
from agent_synedrion.interactive import InteractiveChat

CLAUDE = ModelEntry(id="my-claude", litellm="claude-x", backend="claude_print")
GPT = ModelEntry(id="my-gpt", litellm="gpt-x", backend="codex_exec")
THEIRS = ExternalAgentEntry(id="theirs", card_url="https://agent.example/card", model="m")

_ENTER = "\r"
_ESC_ENTER = "\x1b\r"
_CTRL_D = "\x04"


class _Chat:
    """A chat in which the user types `typed`. Remembers what was asked, and what was shown."""

    def __init__(
        self,
        settings: Settings,
        typed: str,
        *,
        answer: Callable[[], Answer] | None = None,
        **asked_for: str | float,
    ) -> None:
        self.asked: list[tuple[str, str, dict[str, str | float]]] = []
        self.added = 0
        shown = io.StringIO()

        def answer_to(
            question: str, conversation: str, asked_for: Mapping[str, str | float]
        ) -> Answer:
            self.asked.append((question, conversation, dict(asked_for)))
            return answer() if answer else Answer(text="ok", failed=False, cost=None)

        def add_model() -> None:
            self.added += 1

        InteractiveChat(
            answer_to,
            settings=settings,
            models=[CLAUDE, GPT],
            external_agents=[THEIRS],
            asked_for=asked_for,
            add_model=add_model,
            console=_typing(typed, shown),
        ).run()
        self.shown = shown.getvalue()

    @property
    def questions(self) -> list[str]:
        return [question for question, _conversation, _asked_for in self.asked]


def _typing(typed: str, shown: io.StringIO) -> Console:
    """A console where the user types `typed`, line by line, and then Ctrl-D."""
    console = Console(file=shown, width=200)
    lines = iter(typed.splitlines())

    def read(prompt: TextType = "") -> str:
        console.print(prompt)
        line = next(lines, None)
        if line is None:
            raise EOFError
        return line

    console.input = read  # type: ignore[assignment,method-assign]
    return console


@pytest.fixture
def press(monkeypatch: pytest.MonkeyPatch) -> Callable[[str, int], list[str]]:
    """What the prompt of a real terminal reads, for these keys."""

    def reads(keys: str, questions: int) -> list[str]:
        monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)
        console = Console(file=io.StringIO(), force_terminal=True)
        with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
            pipe.send_text(keys)
            read = interactive._question_reader({}, console)
            return [read() for _ in range(questions)]

    return reads


@pytest.mark.parametrize(
    ("keys", "expected"),
    [
        (f"why?{_ENTER}", ["why?"]),
        (f"one\\{_ENTER}two{_ENTER}", ["one\ntwo"]),
        (f"one{_ESC_ENTER}two{_ENTER}", ["one\ntwo"]),
        (f"\x1b[200~one\ntwo\x1b[201~{_ENTER}", ["one\ntwo"]),  # what a terminal sends for a paste
        (f"one{_ENTER}two{_ENTER}", ["one", "two"]),
    ],
)
def test_keys(press: Callable[[str, int], list[str]], keys: str, expected: list[str]) -> None:
    assert press(keys, len(expected)) == expected


@pytest.mark.parametrize(
    ("typed", "expected"),
    [
        ("/mod", ["/model", "/mode"]),
        ("/model ", ["my-claude", "my-gpt"]),
        ("/model my-g", ["my-gpt"]),
        ("/cost ", []),
        ("why? /mod", []),
        ("mod", []),
    ],
)
def test_completion(typed: str, expected: list[str]) -> None:
    commands = {"/model": ["my-claude", "my-gpt"], "/mode": ["auto"], "/cost": []}

    offered = interactive._CommandCompleter(commands).get_completions(
        Document(typed), CompleteEvent()
    )

    assert [completion.text for completion in offered] == expected


def test_ctrl_d_at_the_prompt_ends_the_chat(press: Callable[[str, int], list[str]]) -> None:
    with pytest.raises(EOFError):
        press(_CTRL_D, 1)


def test_empty_line_asks_nothing_and_exit_leaves(settings: Settings) -> None:
    chat = _Chat(settings, "\n  \nwhy?\n/exit\nnever asked")

    assert chat.questions == ["why?"]


def test_only_a_slash_and_letters_is_a_command(settings: Settings) -> None:
    chat = _Chat(settings, "/etc/hosts: what is it?\n/nonsense\n/help")

    assert chat.questions == ["/etc/hosts: what is it?"]
    assert "There is no command /nonsense" in chat.shown
    assert "/usage" in chat.shown


def test_choices_count_from_the_next_question_on(settings: Settings) -> None:
    typed = "a\n/model my-gpt\n/mode single\nb\n/check on\nc\n/check auto\n/mode auto\nd"
    chat = _Chat(settings, typed, **{BUDGET: 2.0, MAIN_AGENT: "my-claude"})

    first, second, third, last = (asked_for for _question, _conversation, asked_for in chat.asked)
    assert first == {BUDGET: 2.0, MAIN_AGENT: "my-claude"}
    assert second == {BUDGET: 2.0, MAIN_AGENT: "my-gpt", MODE: "single"}
    assert third == {**second, CHECK: True}
    assert last == {**second, MODE: "auto"}
    assert len({conversation for _question, conversation, _asked_for in chat.asked}) == 1


def test_wrong_choices_change_nothing(settings: Settings) -> None:
    chat = _Chat(settings, "/model gone\n/mode debate\n/check maybe\nwhy?")

    assert chat.asked[0][2] == {}
    assert "no agent called 'gone'" in chat.shown
    assert "no mode 'debate'" in chat.shown
    assert "on, off or auto" in chat.shown


def test_model_is_picked_from_a_list(settings: Settings) -> None:
    chat = _Chat(settings, "/model\n2\na\n/model\ntheirs\nb\n/model\n\nc\n/model\nadd\n/model add")

    assert [asked_for[MAIN_AGENT] for _question, _conversation, asked_for in chat.asked] == [
        "my-gpt",
        "theirs",
        "theirs",
    ]
    assert "2  my-gpt  gpt-x (Codex)  <- main agent" in chat.shown
    assert chat.added == 2


def test_leaving_a_list_does_not_leave_the_chat(settings: Settings) -> None:
    chat = _Chat(settings, "/model")  # and then Ctrl-D, twice

    assert chat.asked == []
    assert "Main agent (Enter: no change" in chat.shown


def test_new_conversation(settings: Settings) -> None:
    chat = _Chat(settings, "a\n/new\nb", answer=_costing(0.01))

    assert chat.asked[0][1] != chat.asked[1][1]


def _costing(cost_usd: float | None) -> Callable[[], Answer]:
    calls = [
        CallCost(agent_id="my-claude", role="main", usage=None, cost_usd=cost_usd, billed=False),
        CallCost(agent_id="my-gpt", role="verifier", usage=None, cost_usd=0.5),
    ]
    report = CostReport(calls=calls, total_usd=None, known_usd=0.5)
    return lambda: Answer(text="ok", failed=False, cost=report)


def test_cost_adds_up_the_conversation(settings: Settings) -> None:
    chat = _Chat(settings, "a\nb\n/cost", answer=_costing(0.01))
    lines = chat.shown.splitlines()

    total = "Cost of this conversation: $1.0000 + $0.0200 equivalent API cost, not billed"
    assert total in lines
    assert "  my-claude: 2 calls, $0.0200 equivalent API cost, not billed" in lines
    assert "  my-gpt: 2 calls, $1.0000" in lines
    assert (
        "  my-claude: 1 calls, unknown"
        in _Chat(settings, "a\n/cost", answer=_costing(None)).shown.splitlines()
    )


def test_agents_are_listed_with_their_roles(settings: Settings) -> None:
    settings.assignment.pins = {"verifier": ["my-gpt"], "programmer": ["my-claude", "my-gpt"]}
    chat = _Chat(settings, "/agents")

    [row] = [line for line in chat.shown.splitlines() if "my-gpt" in line]
    assert "gpt-x (Codex)" in row
    assert "verifier, programmer" in row
    assert "theirs" in chat.shown


def test_chat_survives_a_leader_that_was_restarted(settings: Settings) -> None:
    def fails() -> Answer:
        raise ChatError("lost the connection")

    chat = _Chat(settings, "a\nb", answer=fails)

    assert chat.questions == ["a", "b"]
    assert "lost the connection" in chat.shown


def test_usage_of_each_subscription(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    async def claude() -> str:
        return "9% used [bold]of 5h"

    async def codex() -> str:
        raise FileNotFoundError("codex")

    monkeypatch.setattr(interactive, "_USAGE", {"claude_print": claude, "codex_exec": codex})
    chat = _Chat(settings, "/usage\nwhy?")

    assert "9% used [bold]of 5h" in chat.shown
    assert "can't be read: codex" in chat.shown
    assert chat.questions == ["why?"]


@pytest.fixture
def offers(monkeypatch: pytest.MonkeyPatch) -> None:
    """This machine has both CLIs; Codex's list can't be read."""

    async def claude() -> list[str]:
        return ["claude-a", "claude-b"]

    async def codex() -> list[str]:
        raise FileNotFoundError("codex")

    monkeypatch.setattr(model_picker, "claude_models", claude)
    monkeypatch.setattr(model_picker, "codex_models", codex)
    monkeypatch.setattr(
        model_picker, "_models_of", lambda key_env, key: lambda: [f"openai/{key_env}-model"]
    )
    monkeypatch.setattr("shutil.which", lambda name: name)


@pytest.mark.parametrize(
    ("typed", "expected"),
    [
        ("1\n2\n\n", {"id": "claude-b", "backend": "claude_print", "litellm": "claude-b"}),
        ("1\nclaude-c\nc\n", {"id": "c", "backend": "claude_print", "litellm": "claude-c"}),
        ("2\ngpt-x\ntaken\nmine\n", {"id": "mine", "backend": "codex_exec", "litellm": "gpt-x"}),
        (
            "3\n1\n\n",
            {
                "id": "OPENAI_API_KEY-model",
                "litellm": "openai/OPENAI_API_KEY-model",
                "key_env": "OPENAI_API_KEY",
            },
        ),
        ("1\n\n", None),
        ("9\n", None),
        ("\n", None),
    ],
)
@pytest.mark.usefixtures("offers")
def test_new_model_is_picked(typed: str, expected: dict[str, str] | None) -> None:
    shown = io.StringIO()
    environment = {"OPENAI_API_KEY": "secret", "MISTRAL_API_KEY": "", "PATH": "/bin"}

    entry = model_picker.pick_model(environment, taken={"taken"}, console=_typing(typed, shown))

    assert entry == (ModelEntry.model_validate(expected) if expected else None)
    if expected:
        assert f"[{expected['litellm'].removeprefix('openai/')}]:" in shown.getvalue()
    assert "secret" not in shown.getvalue()
    assert "MISTRAL" not in shown.getvalue()


def test_nothing_to_pick_from(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("shutil.which", lambda name: None)
    shown = io.StringIO()

    assert model_picker.pick_model({}, taken=(), console=_typing("", shown)) is None
    assert "Nothing to pick from" in shown.getvalue()


@pytest.mark.parametrize(
    "before",
    [
        None,
        "",
        "# my notes\nmodels:\n",
        "# my notes\nmodels:\n  - {id: a, litellm: x/y}  # cheap",  # no newline at the end
        "models:\n- id: a\n  litellm: x/y\n  labels_add:\n    - role:critic\n",
        "models:\n    - id: a\n      litellm: x/y\n    # - id: b\n",
    ],
)
def test_model_is_added_and_the_rest_stays(tmp_path: Path, before: str | None) -> None:
    path = tmp_path / "config" / "models.yaml"
    if before is not None:
        path.parent.mkdir()
        path.write_text(before, encoding="utf-8")
    earlier = load_model_entries(path)

    add_model_entry(path, GPT)

    assert load_model_entries(path) == [*earlier, GPT]
    assert path.read_text(encoding="utf-8").startswith(before or "")


@pytest.mark.parametrize("before", ["models: []\n", "models: [{id: a, litellm: x/y}]\n"])
def test_model_is_not_added_where_it_would_break_the_file(tmp_path: Path, before: str) -> None:
    path = tmp_path / "models.yaml"
    path.write_text(before, encoding="utf-8")

    with pytest.raises(ConfigError, match="- {id: my-gpt, "):
        add_model_entry(path, GPT)
    assert path.read_text(encoding="utf-8") == before
