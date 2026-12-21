"""Leader AgentExecutor.

Receives a user question, runs the injected `Mode`, and returns the final answer as an
artifact. No mode-selection-from-config here: whoever builds this executor (`serve`, in
M5) picks the real mode; M3's own tests inject a trivial test-double `Mode` to prove this
plumbing without a real delegate flow to run.
"""

from a2a.helpers import new_task_from_user_message
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.server.tasks import TaskUpdater
from a2a.types import Part

from agent_synedrion.leader.client_pool import ClientPool
from agent_synedrion.leader.modes.base import Mode
from agent_synedrion.leader.registry import Registry


class LeaderAgentExecutor(AgentExecutor):
    """Runs the leader's `Mode` for each question it receives."""

    def __init__(self, mode: Mode, registry: Registry, client_pool: ClientPool) -> None:
        self._mode = mode
        self._registry = registry
        self._client_pool = client_pool

    def _updater(self, context: RequestContext, event_queue: EventQueue) -> TaskUpdater:
        task_id, context_id = context.task_id, context.context_id
        if task_id is None or context_id is None:
            raise RuntimeError("agent-synedrion leader requires a resolved task_id and context_id")
        return TaskUpdater(event_queue, task_id, context_id)

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        message = context.message
        if message is None:
            raise RuntimeError("agent-synedrion leader requires a message")

        if context.current_task is None:
            await event_queue.enqueue_event(new_task_from_user_message(message))

        updater = self._updater(context, event_queue)
        await updater.start_work()

        answer = await self._mode.run(
            question=context.get_user_input(),
            registry=self._registry,
            client_pool=self._client_pool,
        )

        await updater.add_artifact(parts=[Part(text=answer)], name="answer")
        await updater.complete()

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        await self._updater(context, event_queue).cancel()
