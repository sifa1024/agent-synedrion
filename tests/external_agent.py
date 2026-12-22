"""An external A2A agent, as somebody else could have written it: not with our own code."""

from typing import Any

from a2a.helpers import new_task_from_user_message
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.server.tasks import TaskUpdater
from a2a.types import Part

HOST = "https://agent.example"
CARD_URL = f"{HOST}/.well-known/agent-card.json"


def card_json(*, url: str = f"{HOST}/a2a", **fields: Any) -> dict[str, Any]:
    """The card of an agent that answers at `url`. `fields` adds to it or replaces parts."""
    return {
        "name": "remote-agent",
        "description": "Somebody else's agent.",
        "version": "1.0.0",
        "supportedInterfaces": [
            {"url": url, "protocolBinding": "JSONRPC", "protocolVersion": "1.0"}
        ],
        "capabilities": {},
        "defaultInputModes": ["text/plain"],
        "defaultOutputModes": ["text/plain"],
        "skills": [{"id": "a", "name": "answer", "description": "Answers.", "tags": ["cap:x"]}],
        **fields,
    }


class AnswersWith(AgentExecutor):
    """Completes every task with these artifacts: the texts of its parts, and its metadata.
    An artifact is one piece of an agent's output.
    """

    def __init__(self, *artifacts: tuple[list[str], dict[str, Any]]) -> None:
        self._artifacts = artifacts
        self.questions: list[str] = []

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        assert context.message and context.task_id and context.context_id
        self.questions.append(context.get_user_input())
        await event_queue.enqueue_event(new_task_from_user_message(context.message))
        updater = TaskUpdater(event_queue, context.task_id, context.context_id)
        for texts, metadata in self._artifacts:
            await updater.add_artifact([Part(text=text) for text in texts], metadata=metadata)
        await updater.complete()

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        raise NotImplementedError
