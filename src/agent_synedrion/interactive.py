"""`chat` without a question: questions and commands, until the user leaves (ADR-0010).

It only knows the user's side: every question goes to `answer_to`, with what the commands chose.
"""

import asyncio
import contextlib
import re
import sys
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from uuid import uuid4

from prompt_toolkit import PromptSession
from prompt_toolkit.completion import CompleteEvent, Completer, Completion
from prompt_toolkit.document import Document
from prompt_toolkit.enums import DEFAULT_BUFFER
from prompt_toolkit.filters import has_focus
from prompt_toolkit.key_binding import KeyBindings, KeyPressEvent
from rich.console import Console
from rich.table import Table

from agent_synedrion.agent.backends.claude_print import claude_usage
from agent_synedrion.agent.backends.codex_account import codex_usage
from agent_synedrion.chat import Answer, ChatError, conversation_cost_lines, cost_lines
from agent_synedrion.common.metadata import CHECK, MAIN_AGENT, MODE
from agent_synedrion.common.schemas import CallCost
from agent_synedrion.config import CLI_NAMES, ExternalAgentEntry, ModelEntry, Settings
from agent_synedrion.model_picker import pick
from agent_synedrion.terminal import literal, markdown

_MODES = ("auto", "single", "delegate")
_CHECKS = {"on": True, "off": False, "auto": None}
_USAGE = {"claude_print": claude_usage, "codex_exec": codex_usage}

# (question, id of the conversation, what the user chose, as metadata)
AnswerTo = Callable[[str, str, Mapping[str, str | float]], Answer]


def show_answer(answer: Answer, console: Console) -> None:
    """Prints an answer, or why there is none, and its cost."""
    if answer.failed:
        console.print(literal(f"No answer: {answer.text}"), style="red")
    else:
        console.print(markdown(answer.text))
    for note in answer.notes:
        console.print(literal(note), style="yellow")
    if answer.cost is not None:
        console.print(literal("\n".join(cost_lines(answer.cost))), style="dim")


@dataclass(frozen=True)
class _Command:
    run: Callable[[str], None]  # gets what the user typed after the command
    about: str
    values: Sequence[str] = ()  # to choose from with Tab


class InteractiveChat:
    def __init__(
        self,
        answer_to: AnswerTo,
        *,
        settings: Settings,
        models: Sequence[ModelEntry],
        external_agents: Sequence[ExternalAgentEntry],
        asked_for: Mapping[str, str | float],
        add_model: Callable[[], None],
        console: Console,
    ) -> None:
        self._answer_to = answer_to
        self._settings = settings
        self._models = models
        self._agents = {model.id: model.shown_model() for model in models}
        self._agents |= {agent.id: f"{agent.model} (external)" for agent in external_agents}
        self._asked_for = dict(asked_for)
        self._add_model = add_model
        self._console = console
        self._conversation = str(uuid4())
        self._calls: list[CallCost] = []
        self._commands = {
            "/model": _Command(
                self._model,
                "choose the main agent; `/model add` adds a model",
                [*self._agents, "add"],
            ),
            "/mode": _Command(self._mode, "how the team works", _MODES),
            "/check": _Command(
                self._check,
                "whether another agent looks for faults first; auto: the main agent decides",
                list(_CHECKS),
            ),
            "/agents": _Command(self._show_agents, "your agents, and which roles they have"),
            "/cost": _Command(self._show_cost, "what this conversation has cost"),
            "/usage": _Command(self._show_usage, "how much of your subscriptions is used"),
            "/new": _Command(self._start_again, "start another conversation"),
            "/help": _Command(self._help, "this list"),
            "/exit": _Command(lambda _: None, "leave; so does Ctrl-D"),
        }

    def run(self) -> None:
        self._say("Your next question can refer to earlier answers. /help lists the commands.")
        read = _question_reader(
            {name: command.values for name, command in self._commands.items()}, self._console
        )
        with contextlib.suppress(EOFError):  # Ctrl-D
            while (typed := read().strip()) != "/exit":
                name, _, argument = typed.partition(" ")
                if re.fullmatch(r"/[a-z]+", name):
                    self._run_command(name, argument.strip())
                elif typed:
                    self._ask(typed)

    def _ask(self, question: str) -> None:
        try:
            answer = self._answer_to(question, self._conversation, self._asked_for)
        except ChatError as error:  # `serve` can be started again, and then this chat goes on
            self._console.print(literal(f"Error: {error}"), style="red")
            return
        show_answer(answer, self._console)
        if answer.cost is not None:
            self._calls += answer.cost.calls

    def _run_command(self, name: str, argument: str) -> None:
        command = self._commands.get(name)
        if command is None:
            self._say(f"There is no command {name}. /help lists them.")
            return
        try:
            command.run(argument)
        except (EOFError, KeyboardInterrupt):  # leaves a list, not the chat
            self._say("")

    def _say(self, text: str) -> None:
        self._console.print(literal(text))

    def _model(self, wanted: str) -> None:
        if not wanted:
            main = self._asked_for.get(MAIN_AGENT)
            shown = {
                agent_id: f"{model}{'  <- main agent' if agent_id == main else ''}"
                for agent_id, model in self._agents.items()
            }
            wanted = pick(
                shown, "Main agent (Enter: no change, `add`: a new model): ", self._console
            )
        if wanted == "add":
            self._add_model()
        elif wanted in self._agents:
            self._asked_for[MAIN_AGENT] = wanted
            self._say(f"Main agent: {wanted}. It goes on with this conversation.")
        elif wanted:
            self._say(f"You have no agent called {wanted!r}.")

    def _mode(self, wanted: str) -> None:
        if wanted in _MODES:
            self._asked_for[MODE] = wanted
        elif wanted:
            self._say(f"There is no mode {wanted!r}.")
        mode = self._asked_for.get(MODE, self._settings.leader.default_mode)
        self._say(f"Mode: {mode}. To choose: /mode {', '.join(_MODES)}")

    def _check(self, wanted: str) -> None:
        if wanted in _CHECKS:
            self._asked_for.pop(CHECK, None)
            if (check := _CHECKS[wanted]) is not None:
                self._asked_for[CHECK] = check
        elif wanted:
            self._say("It is on, off or auto.")
        now = next(name for name, check in _CHECKS.items() if check == self._asked_for.get(CHECK))
        self._say(f"Check: {now}. To choose: /check {', '.join(_CHECKS)}")

    def _show_agents(self, _argument: str) -> None:
        table = Table("id", "model", "roles")
        for agent_id, model in self._agents.items():
            pins = self._settings.assignment.pins.items()
            roles = [role for role, listed in pins if agent_id in listed]
            table.add_row(literal(agent_id), literal(model), ", ".join(roles))
        self._console.print(table)
        self._say("The best score decides about every other role.")

    def _show_cost(self, _argument: str) -> None:
        self._say("\n".join(conversation_cost_lines(self._calls)))

    def _show_usage(self, _argument: str) -> None:
        logins = [name for name in _USAGE if any(model.backend == name for model in self._models)]
        for name in logins:
            with self._console.status(f"Asking {CLI_NAMES[name]} ..."):
                try:
                    usage = asyncio.run(_USAGE[name]())
                except Exception as error:  # noqa: BLE001 -- a CLI can change, that is no crash
                    usage = f"can't be read: {error}"
            self._console.print(f"[bold]{CLI_NAMES[name]}[/bold]")
            self._say(usage)
        if not logins:
            self._say("None of your models uses a subscription. /cost shows what calls cost.")

    def _start_again(self, _argument: str) -> None:
        self._conversation = str(uuid4())
        self._calls = []
        self._say("A new conversation. The agents don't know the one before it.")

    def _help(self, _argument: str) -> None:
        for name, command in self._commands.items():
            self._say(f"  {name:<9}{command.about}")
        self._say("Enter sends. For another line: \\ and then Enter. Arrow up: earlier questions.")


def _question_reader(commands: Mapping[str, Sequence[str]], console: Console) -> Callable[[], str]:
    """What reads the next question. It raises `EOFError` when the user is done."""
    if not (sys.stdin.isatty() and console.is_terminal):  # a script writes the questions
        return lambda: console.input("\n[bold]You:[/bold] ")
    session: PromptSession[str] = PromptSession(
        multiline=True,
        prompt_continuation="     ",
        key_bindings=_keys(),
        completer=_CommandCompleter(commands),
    )
    return lambda: session.prompt([("", "\n"), ("bold", "You: ")])


def _keys() -> KeyBindings:
    keys = KeyBindings()
    typing = has_focus(DEFAULT_BUFFER)  # and not searching in earlier questions

    @keys.add("enter", filter=typing)
    def send(event: KeyPressEvent) -> None:
        buffer = event.current_buffer
        if buffer.document.char_before_cursor == "\\":
            buffer.delete_before_cursor()
            buffer.insert_text("\n")
        else:
            buffer.validate_and_handle()

    @keys.add("escape", "enter", filter=typing)
    def new_line(event: KeyPressEvent) -> None:
        event.current_buffer.insert_text("\n")

    return keys


class _CommandCompleter(Completer):
    """Offers the commands, and after one of them its values."""

    def __init__(self, commands: Mapping[str, Sequence[str]]) -> None:
        self._commands = commands

    def get_completions(
        self, document: Document, complete_event: CompleteEvent
    ) -> Iterable[Completion]:
        name, space, value = document.text_before_cursor.partition(" ")
        if not name.startswith("/"):
            return
        options, typed = (self._commands.get(name, ()), value) if space else (self._commands, name)
        for option in options:
            if option.startswith(typed):
                yield Completion(option, start_position=-len(typed))
