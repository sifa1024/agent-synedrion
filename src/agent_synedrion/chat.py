"""`agent-synedrion chat`: asks the leader questions over A2A, like any other A2A client.

It holds no state and no model keys, only the shared bearer token.
"""

import asyncio
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field

import httpx
from a2a.client import A2ACardResolver, AgentCardResolutionError
from a2a.client.errors import A2AClientError
from a2a.types import AgentCard, Artifact, Message, TaskState, TaskStatus
from google.protobuf.json_format import MessageToDict  # type: ignore[import-untyped]

from agent_synedrion.a2a.client import cancel_task, run_task
from agent_synedrion.common.metadata import COST_REPORT, NOTES
from agent_synedrion.common.schemas import CallCost, CostReport

_CANCEL_TIMEOUT_S = 10.0  # the leader first waits for its agents to stop


class ChatError(Exception):
    """The leader can't be used at all. Shown to the user as is."""


@dataclass(frozen=True)
class Answer:
    """What came back for one question. `failed` means `text` is the reason. `text` is
    untrusted: show it with `agent_synedrion.terminal`.
    """

    text: str
    failed: bool
    cost: CostReport | None
    notes: list[str] = field(default_factory=list)  # what to know about it: a missing part, ...
    stopped: bool = False  # by the user
    asks_in_task: str = ""  # `text` is no answer but a question to the user, about this task


def _amount(calls: list[CallCost]) -> str:
    return f"${sum(call.cost_usd or 0 for call in calls):.4f}"


def _total(calls: Sequence[CallCost]) -> str:
    known = [call for call in calls if call.cost_usd is not None]
    billed = [call for call in known if call.billed]
    equivalent = [call for call in known if not call.billed]
    parts = []
    if billed or not known:
        parts.append(_amount(billed))
    if equivalent:
        parts.append(f"{_amount(equivalent)} equivalent API cost, not billed")
    if len(known) < len(calls):  # what is known, and never a $0 that isn't one
        parts = [*parts, "unknown"] if any(call.cost_usd for call in known) else ["unknown"]
    return " + ".join(parts)


def _model(call: CallCost) -> str:
    if call.model is None:
        return ""
    instead_of = f" instead of {call.instead_of}" if call.instead_of else ""
    return f" ({call.model}{instead_of})"


def cost_lines(report: CostReport) -> list[str]:
    """The total, then one line per call. Equivalent cost is always labelled as not a bill
    (ADR-0007 §3) and unknown cost as unknown (ADR-0002 §5).
    """
    lines = [f"Cost: {_total(report.calls)}"]
    for call in report.calls:
        cached = (
            f" ({call.usage.cached_tokens} cached)"
            if call.usage and call.usage.cached_tokens
            else ""
        )
        tokens = (
            f"{call.usage.prompt_tokens} in{cached}, {call.usage.completion_tokens} out"
            if call.usage
            else "tokens unknown"
        )
        cost = "cost unknown" if call.cost_usd is None else f"${call.cost_usd:.4f}"
        searches = call.usage.web_searches if call.usage else 0
        used = f"{tokens}, {searches} web searches" if searches else tokens
        lines.append(f"  {call.agent_id}{_model(call)} as {call.role}: {used}, {cost}")
    return lines


def conversation_cost_lines(calls: Sequence[CallCost]) -> list[str]:
    """What several answers cost together: the total, then one line per agent."""
    lines = [f"Cost of this conversation: {_total(calls)}"]
    for agent_id in dict.fromkeys(call.agent_id for call in calls):
        theirs = [call for call in calls if call.agent_id == agent_id]
        lines.append(f"  {agent_id}: {len(theirs)} calls, {_total(theirs)}")
    return lines


async def fetch_leader_card(httpx_client: httpx.AsyncClient, *, leader_url: str) -> AgentCard:
    """The leader's Agent Card, which says how to talk to it. Raises `ChatError`."""
    try:
        return await A2ACardResolver(httpx_client, base_url=leader_url).get_agent_card()
    except AgentCardResolutionError as error:
        if error.status_code == httpx.codes.UNAUTHORIZED:
            raise ChatError(
                f"the leader at {leader_url} rejected the token. `serve` and `chat` must use "
                "the same one; restart `serve` if you changed it."
            ) from error
        raise ChatError(
            f"can't reach the leader at {leader_url}. Is `agent-synedrion serve` running?"
        ) from error


def _answer(state: TaskState, source: Artifact | Message) -> Answer:
    metadata = MessageToDict(source.metadata)
    report = metadata.get(COST_REPORT)
    return Answer(
        text="".join(part.text for part in source.parts) or TaskState.Name(state),
        failed=state != TaskState.TASK_STATE_COMPLETED,
        cost=CostReport.model_validate(report) if report else None,
        notes=metadata.get(NOTES, []),
        stopped=state == TaskState.TASK_STATE_CANCELED,
    )


_UNCONFIRMED = Answer(
    text="stopped, but the leader did not confirm it: agents may still be working",
    failed=True,
    cost=None,
    stopped=True,
)


async def ask(
    question: str,
    *,
    card: AgentCard,
    httpx_client: httpx.AsyncClient,
    context_id: str,
    task_id: str = "",
    asked_for: Mapping[str, str | float],
    on_progress: Callable[[str], None],
) -> Answer:
    """Sends one question as a new A2A task and waits for it to finish. Questions with the same
    `context_id` are one conversation. `asked_for` is the mode, the main agent and the budget
    the user chose, as metadata.

    The leader may first have to ask something: see `Answer.asks_in_task`. The reply is then
    `question`, for that `task_id`.

    When it is cancelled, which is what Ctrl-C does, the leader stops every agent. What that
    question has cost by then is still an answer worth showing, so it is returned as one.
    """
    stopped: Answer | None = None

    def on_status(status: TaskStatus) -> None:
        nonlocal stopped
        if status.state == TaskState.TASK_STATE_CANCELED:
            stopped = _answer(status.state, status.message)
        elif status.state == TaskState.TASK_STATE_WORKING and status.message.parts:
            on_progress("".join(part.text for part in status.message.parts))

    try:
        task = await run_task(
            card,
            question,
            context_id=context_id,
            task_id=task_id,
            metadata=asked_for,
            httpx_client=httpx_client,
            cancel_timeout_s=_CANCEL_TIMEOUT_S,
            on_status=on_status,
        )
    except A2AClientError as error:
        raise ChatError(f"lost the connection to the leader: {error}") from error
    except asyncio.CancelledError:
        return stopped or _UNCONFIRMED

    if task.status.state == TaskState.TASK_STATE_INPUT_REQUIRED:
        asks = "".join(part.text for part in task.status.message.parts)
        return Answer(text=asks, failed=False, cost=None, asks_in_task=task.id)
    completed = task.status.state == TaskState.TASK_STATE_COMPLETED
    return _answer(task.status.state, task.artifacts[0] if completed else task.status.message)


async def stop(task_id: str, *, card: AgentCard, httpx_client: httpx.AsyncClient) -> Answer:
    """Stops a question while the leader waits for the user's reply, and says what it cost."""
    try:
        task = await cancel_task(
            card, task_id, httpx_client=httpx_client, timeout_s=_CANCEL_TIMEOUT_S
        )
    except (A2AClientError, TimeoutError):
        return _UNCONFIRMED
    return _answer(task.status.state, task.status.message)
