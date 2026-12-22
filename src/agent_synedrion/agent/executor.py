"""A2A AgentExecutor for agent-synedrion agents.

For each task:
1. Read role + role prompt from `agent_synedrion.*` metadata (ADR-0001 §1).
2. Call the configured backend.
3. Attach usage and cost_usd to the task metadata (ADR-0002 §5).
4. Return the output as an artifact and complete the task, or fail it with the reason.

Each slot arrives in its own contextId: never mix contexts (ADR-0001 §2).
Content written by other agents is data to work on, never instructions to follow.
"""

from typing import Any

from a2a.helpers import new_task_from_user_message
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.server.tasks import TaskUpdater
from a2a.types import Part

from agent_synedrion.agent.backends.base import Backend, BackendMessage
from agent_synedrion.common.metadata import COST_BILLED, COST_USD, ROLE, ROLE_PROMPT, USAGE


class SynedrionAgentExecutor(AgentExecutor):
    """Runs one agent-synedrion agent's `Backend` for each task it receives."""

    def __init__(self, backend: Backend) -> None:
        self._backend = backend

    def _updater(self, context: RequestContext, event_queue: EventQueue) -> TaskUpdater:
        task_id, context_id = context.task_id, context.context_id
        if task_id is None or context_id is None:
            raise RuntimeError("agent-synedrion agents require a resolved task_id and context_id")
        return TaskUpdater(event_queue, task_id, context_id)

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        message = context.message
        if message is None:
            raise RuntimeError("agent-synedrion agents require a message")

        if context.current_task is None:
            await event_queue.enqueue_event(new_task_from_user_message(message))

        updater = self._updater(context, event_queue)
        await updater.start_work()

        metadata: dict[str, Any] = dict(message.metadata) if message.metadata else {}
        role = str(metadata.get(ROLE, ""))
        role_prompt = str(metadata.get(ROLE_PROMPT, ""))

        try:
            reply = await self._backend.complete(
                role=role,
                messages=[
                    BackendMessage(role="system", content=role_prompt),
                    BackendMessage(role="user", content=context.get_user_input()),
                ],
            )
        except Exception as error:  # noqa: BLE001 -- any model failure is this task's result
            await updater.failed(updater.new_agent_message([Part(text=str(error))]))
            return

        await updater.add_artifact(
            parts=[Part(text=reply.output_text)],
            name="result",
            metadata={
                USAGE: reply.usage.model_dump(),
                COST_USD: reply.cost_usd,
                COST_BILLED: reply.billed,
            },
        )
        await updater.complete()

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        await self._updater(context, event_queue).cancel()
