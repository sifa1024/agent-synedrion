"""`agent-synedrion chat`: asks the leader questions over A2A, like any other A2A client.

It holds no state and no model keys, only the shared bearer token.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from uuid import uuid4

import httpx
from a2a.client import A2ACardResolver, AgentCardResolutionError, ClientConfig, ClientFactory
from a2a.client.errors import A2AClientError
from a2a.types import AgentCard, Message, Part, Role, SendMessageRequest, TaskState
from google.protobuf.json_format import MessageToDict  # type: ignore[import-untyped]

from agent_synedrion.common.metadata import COST_REPORT, NOTES
from agent_synedrion.common.schemas import CallCost, CostReport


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


def _amount(calls: list[CallCost]) -> str:
    return f"${sum(call.cost_usd or 0 for call in calls):.4f}"


def _model(call: CallCost) -> str:
    if call.model is None:
        return ""
    instead_of = f" instead of {call.instead_of}" if call.instead_of else ""
    return f" ({call.model}{instead_of})"


def cost_lines(report: CostReport) -> list[str]:
    """The total, then one line per call. Equivalent cost is always labelled as not a bill
    (ADR-0007 §3) and unknown cost as unknown (ADR-0002 §5).
    """
    known = [call for call in report.calls if call.cost_usd is not None]
    billed = [call for call in known if call.billed]
    equivalent = [call for call in known if not call.billed]
    parts = []
    if billed or not known:
        parts.append(_amount(billed))
    if equivalent:
        parts.append(f"{_amount(equivalent)} equivalent API cost, not billed")
    if report.total_usd is None:  # what is known, and never a $0 that isn't one
        parts = [*parts, "unknown"] if report.known_usd else ["unknown"]
    total = " + ".join(parts)

    lines = [f"Cost: {total}"]
    for call in report.calls:
        tokens = (
            f"{call.usage.prompt_tokens} in, {call.usage.completion_tokens} out"
            if call.usage
            else "tokens unknown"
        )
        cost = "cost unknown" if call.cost_usd is None else f"${call.cost_usd:.4f}"
        lines.append(f"  {call.agent_id}{_model(call)} as {call.role}: {tokens}, {cost}")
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


async def ask(
    question: str,
    *,
    card: AgentCard,
    httpx_client: httpx.AsyncClient,
    asked_for: Mapping[str, str] | None = None,
) -> Answer:
    """Sends one question as a new A2A task and waits for it to finish. `asked_for` is the
    mode and the main agent the user chose, as metadata.
    """
    config = ClientConfig(streaming=False, httpx_client=httpx_client)
    message = Message(
        message_id=str(uuid4()),
        role=Role.ROLE_USER,
        parts=[Part(text=question)],
        metadata=asked_for,
    )
    try:
        async with ClientFactory(config).create(card) as client:
            request = SendMessageRequest(message=message)
            responses = [response async for response in client.send_message(request)]
    except A2AClientError as error:
        raise ChatError(f"lost the connection to the leader: {error}") from error

    task = responses[-1].task
    failed = task.status.state != TaskState.TASK_STATE_COMPLETED
    source = task.status.message if failed else task.artifacts[0]
    metadata = MessageToDict(source.metadata)
    report = metadata.get(COST_REPORT)
    text = "".join(part.text for part in source.parts)
    return Answer(
        text=text or TaskState.Name(task.status.state),
        failed=failed,
        cost=CostReport.model_validate(report) if report else None,
        notes=metadata.get(NOTES, []),
    )
