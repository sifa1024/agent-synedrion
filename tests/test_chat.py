"""`agent-synedrion chat`: the user's side of the A2A conversation (M3.5).

- an answer arrives with its cost report; a failure arrives with its reason.
- a leader that is down, or that rejects the token, gives a clear next step.
- every call says which model answered, and which one was configured if that differs.
- the questions of one session are one conversation, and the next session starts a new one.
- `--budget` goes with the question, and can't be a number that is no limit.
- cost is always labelled: unknown as unknown, equivalent as not billed.
- what the leader asks back is shown, and the reply goes to the same task. Without anybody to
  reply it is no, and Ctrl-C stops the question.
- the first Ctrl-C at the prompt exits.
"""

import os
import signal
import subprocess
import sys
import time

import httpx
import pytest
from typer.testing import CliRunner

from agent_synedrion import cli
from agent_synedrion.chat import Answer, ChatError, ask, cost_lines, fetch_leader_card
from agent_synedrion.cli import app
from agent_synedrion.common.metadata import BUDGET, CHECK
from agent_synedrion.common.schemas import CallCost, CostReport, Usage
from agent_synedrion.config import Settings
from agent_synedrion.leader.client_pool import ClientPool
from agent_synedrion.leader.errors import QuestionError
from agent_synedrion.leader.modes.base import Mode
from agent_synedrion.leader.registry import Registry
from agent_synedrion.leader.run import QuestionRun
from agent_synedrion.leader.server import build_leader_app

TOKEN = "test-token"  # noqa: S105 -- not a real secret, just this test's fixed bearer token
LEADER_URL = "http://127.0.0.1:8700"


class _EchoMode(Mode):
    """Test double: repeats the question, or fails if asked to."""

    async def run(self, *, question: str, run: QuestionRun) -> str:
        if question == "fail":
            raise QuestionError("no agent is available")
        return f"you said {question}"


async def _ask(settings: Settings, question: str, *, token: str = TOKEN) -> Answer:
    registry = Registry([])
    leader = build_leader_app(
        _EchoMode(),
        registry,
        ClientPool(registry, internal_token=TOKEN),
        settings,
        base_url=LEADER_URL,
        token=TOKEN,
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=leader), headers={"authorization": f"Bearer {token}"}
    ) as httpx_client:
        card = await fetch_leader_card(httpx_client, leader_url=LEADER_URL)
        return await ask(
            question,
            card=card,
            httpx_client=httpx_client,
            context_id="c",
            asked_for={},
            on_progress=print,
        )


async def test_answer_arrives_with_its_cost_report(settings: Settings) -> None:
    answer = await _ask(settings, "hello")

    assert not answer.failed
    assert answer.text == "you said hello"
    assert answer.cost == CostReport(calls=[], total_usd=0, known_usd=0)


async def test_failure_arrives_with_its_reason(settings: Settings) -> None:
    answer = await _ask(settings, "fail")

    assert answer.failed
    assert answer.text == "no agent is available"
    assert answer.cost is not None


async def test_wrong_token_says_so(settings: Settings) -> None:
    with pytest.raises(ChatError, match="rejected the token"):
        await _ask(settings, "hello", token="wrong")  # noqa: S106


async def test_leader_not_running_says_what_to_start() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(refuse)) as httpx_client:
        with pytest.raises(ChatError, match="agent-synedrion serve"):
            await fetch_leader_card(httpx_client, leader_url=LEADER_URL)


@pytest.mark.parametrize(
    ("arguments", "asked_for"),
    [
        ([], {}),
        (["--budget", "2.5"], {BUDGET: 2.5}),
        (["--check"], {CHECK: True}),
        (["--no-check"], {CHECK: False}),
    ],
)
def test_what_the_user_wants_is_sent_with_the_question(
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
    arguments: list[str],
    asked_for: dict[str, float | bool],
) -> None:
    sent: list[object] = []

    def chat(question: str, **options: object) -> bool:
        sent.append(options["asked_for"])
        return True

    monkeypatch.setattr(cli, "_load_settings_and_token", lambda: (settings, TOKEN))
    monkeypatch.setattr(cli, "_chat", chat)

    assert CliRunner().invoke(app, ["chat", "why?", *arguments]).exit_code == 0
    assert sent == [asked_for]


@pytest.mark.parametrize("budget", ["0", "-1", "inf", "nan"])
def test_budget_that_is_no_limit_is_refused(
    monkeypatch: pytest.MonkeyPatch, settings: Settings, budget: str
) -> None:
    monkeypatch.setattr(cli, "_load_settings_and_token", lambda: (settings, TOKEN))

    result = CliRunner().invoke(app, ["chat", "why?", f"--budget={budget}"])

    assert result.exit_code == 1
    assert "the budget of a question" in result.output


def _call(cost_usd: float | None, *, billed: bool = True, agent_id: str = "a") -> CallCost:
    usage = Usage(prompt_tokens=10, completion_tokens=5)
    return CallCost(agent_id=agent_id, role="r", usage=usage, cost_usd=cost_usd, billed=billed)


@pytest.mark.parametrize(
    ("calls", "expected"),
    [
        ([_call(0.002)], "Cost: $0.0020"),
        ([_call(0.0)], "Cost: $0.0000"),
        ([_call(None)], "Cost: unknown"),
        ([_call(0.002), _call(None)], "Cost: $0.0020 + unknown"),
        ([_call(0.0), _call(None)], "Cost: unknown"),
        ([_call(0.003, billed=False)], "Cost: $0.0030 equivalent API cost, not billed"),
        (
            [_call(0.002), _call(0.003, billed=False)],
            "Cost: $0.0020 + $0.0030 equivalent API cost, not billed",
        ),
    ],
    ids=[
        "billed",
        "free",
        "unknown",
        "partly-unknown",
        "free-and-unknown",
        "subscription",
        "mixed",
    ],
)
def test_total_cost_line(calls: list[CallCost], expected: str) -> None:
    known_usd = sum(call.cost_usd or 0 for call in calls)
    total_usd = None if any(call.cost_usd is None for call in calls) else known_usd
    report = CostReport(calls=calls, total_usd=total_usd, known_usd=known_usd)

    assert cost_lines(report)[0] == expected


def test_every_call_is_listed() -> None:
    report = CostReport(
        calls=[_call(0.002, agent_id="one"), _call(None, agent_id="two")],
        total_usd=None,
        known_usd=0.002,
    )
    assert cost_lines(report)[1:] == [
        "  one as r: 10 in, 5 out, $0.0020",
        "  two as r: 10 in, 5 out, cost unknown",
    ]


def test_what_came_from_the_cache_is_shown_with_the_call() -> None:
    call = _call(0.03)
    assert call.usage is not None
    call.usage.cached_tokens = 8
    report = CostReport(calls=[call], total_usd=0.03, known_usd=0.03)

    assert cost_lines(report)[1] == "  a as r: 10 in (8 cached), 5 out, $0.0300"


def test_searches_are_shown_with_the_call() -> None:
    call = _call(0.03)
    assert call.usage is not None
    call.usage.web_searches = 3
    report = CostReport(calls=[call], total_usd=0.03, known_usd=0.03)

    assert cost_lines(report)[1] == "  a as r: 10 in, 5 out, 3 web searches, $0.0300"


def test_failed_one_shot_question_exits_non_zero(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    async def fake_card(*_: object, **__: object) -> None:
        return None

    async def fake_ask(*_: object, **__: object) -> Answer:
        return Answer(text="[bold]no agent[/bold]", failed=True, cost=None)

    monkeypatch.setattr(cli, "_load_settings_and_token", lambda: (settings, TOKEN))
    monkeypatch.setattr(cli, "fetch_leader_card", fake_card)
    monkeypatch.setattr(cli, "ask", fake_ask)

    result = CliRunner().invoke(app, ["chat", "why?"])

    assert result.exit_code == 1
    assert "[bold]no agent[/bold]" in result.output  # shown as text, not used as styling


@pytest.mark.parametrize("one_shot", [True, False])
def test_stopped_question_shows_its_cost(
    monkeypatch: pytest.MonkeyPatch, settings: Settings, one_shot: bool
) -> None:
    """A single question then ends `chat`; at the prompt, the user can ask the next one."""
    report = CostReport(calls=[_call(0.002)], total_usd=0.002, known_usd=0.002)
    answers = [
        Answer(text="stopped", failed=True, cost=report, stopped=True),
        Answer(text="the next answer", failed=False, cost=None),
    ]

    async def fake_card(*_: object, **__: object) -> None:
        return None

    async def fake_ask(*_: object, **__: object) -> Answer:
        return answers.pop(0)

    monkeypatch.setattr(cli, "_load_settings_and_token", lambda: (settings, TOKEN))
    monkeypatch.setattr(cli, "fetch_leader_card", fake_card)
    monkeypatch.setattr(cli, "ask", fake_ask)

    arguments = ["chat", "why?"] if one_shot else ["chat"]
    result = CliRunner().invoke(app, arguments, input="why?\nand now?\n\n")

    assert "$0.0020" in result.output
    assert ("the next answer" in result.output) == (not one_shot)
    assert result.exit_code == (130 if one_shot else 0)


def test_one_session_is_one_conversation(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    conversations: list[str] = []

    async def fake_card(*_: object, **__: object) -> None:
        return None

    async def fake_ask(*_: object, context_id: str, **__: object) -> Answer:
        conversations.append(context_id)
        return Answer(text="ok", failed=False, cost=None)

    monkeypatch.setattr(cli, "_load_settings_and_token", lambda: (settings, TOKEN))
    monkeypatch.setattr(cli, "fetch_leader_card", fake_card)
    monkeypatch.setattr(cli, "ask", fake_ask)

    CliRunner().invoke(app, ["chat"], input="why?\nand then?\n\n")
    CliRunner().invoke(app, ["chat"], input="something else?\n\n")

    first, second, other = conversations
    assert first == second != other


@pytest.mark.parametrize(
    ("typed", "expected"),
    [("yes\n", [("why?", ""), ("yes", "t1")]), ("", [("why?", ""), ("no", "t1")])],
)
def test_leader_asks_something_back(
    monkeypatch: pytest.MonkeyPatch, settings: Settings, typed: str, expected: list[object]
) -> None:
    sent: list[object] = []

    async def fake_card(*_: object, **__: object) -> None:
        return None

    async def fake_ask(question: str, *, task_id: str, **__: object) -> Answer:
        sent.append((question, task_id))
        if task_id:
            return Answer(text="the answer", failed=False, cost=None)
        return Answer(text="[b]Pay?[/b]", failed=False, cost=None, asks_in_task="t1")

    monkeypatch.setattr(cli, "_load_settings_and_token", lambda: (settings, TOKEN))
    monkeypatch.setattr(cli, "fetch_leader_card", fake_card)
    monkeypatch.setattr(cli, "ask", fake_ask)

    result = CliRunner().invoke(app, ["chat", "why?"], input=typed)

    assert sent == expected
    assert result.stdout.strip() == "the answer"  # so that `chat "..." > file` gets only that
    assert "[b]Pay?[/b]" in result.stderr


def test_ctrl_c_stops_a_question_that_waits_for_a_reply(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    stopped: list[str] = []

    async def fake_card(*_: object, **__: object) -> None:
        return None

    async def fake_ask(*_: object, **__: object) -> Answer:
        return Answer(text="Pay?", failed=False, cost=None, asks_in_task="t1")

    async def fake_stop(task_id: str, **_: object) -> Answer:
        stopped.append(task_id)
        return Answer(text="stopped", failed=True, cost=None, stopped=True)

    def ctrl_c(*_: object, **__: object) -> str:
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "_load_settings_and_token", lambda: (settings, TOKEN))
    monkeypatch.setattr(cli, "fetch_leader_card", fake_card)
    monkeypatch.setattr(cli, "ask", fake_ask)
    monkeypatch.setattr(cli, "stop", fake_stop)
    monkeypatch.setattr(cli.Console, "input", ctrl_c)

    result = CliRunner().invoke(app, ["chat", "why?"])

    assert stopped == ["t1"]
    assert result.exit_code == 130


def test_first_ctrl_c_at_the_prompt_exits(settings: Settings) -> None:
    """In a real process: the signal has to interrupt a real, waiting `input()`."""
    code = f"""
import signal, sys
from agent_synedrion import cli
from agent_synedrion.config import Settings

async def fake_card(*_, **__): return None

# A shell starts background jobs, so perhaps this test run, with Ctrl-C switched off.
signal.signal(signal.SIGINT, signal.default_int_handler)
settings = Settings.model_validate_json(sys.argv[1])
cli._load_settings_and_token = lambda: (settings, {TOKEN!r})
cli.fetch_leader_card = fake_card
sys.argv = ["agent-synedrion", "chat"]
cli.main()
"""
    process = subprocess.Popen(  # noqa: S603
        [sys.executable, "-c", code, settings.model_dump_json()],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        env={**os.environ, "PYTHONUNBUFFERED": "1"},
    )
    try:
        assert process.stdout is not None
        shown = b""
        while b"You:" not in shown:
            character = process.stdout.read(1)
            assert character, "chat ended before it asked for a question"
            shown += character
        time.sleep(0.3)  # it prints the prompt just before it starts waiting
        process.send_signal(signal.SIGINT)
        assert process.wait(timeout=5) == 130
    finally:
        process.kill()
        process.communicate()


@pytest.mark.parametrize(
    ("model", "instead_of", "expected"),
    [
        (None, None, "a as r"),
        ("claude-sonnet-5-6", None, "a (claude-sonnet-5-6) as r"),
        (
            "claude-opus-4-8",
            "claude-opus-5-6",
            "a (claude-opus-4-8 instead of claude-opus-5-6) as r",
        ),
    ],
)
def test_call_says_which_model_answered(
    model: str | None, instead_of: str | None, expected: str
) -> None:
    call = _call(0.002).model_copy(update={"model": model, "instead_of": instead_of})
    report = CostReport(calls=[call], total_usd=0.002, known_usd=0.002)

    assert cost_lines(report)[1] == f"  {expected}: 10 in, 5 out, $0.0020"
