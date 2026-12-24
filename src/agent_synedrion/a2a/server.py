"""Turns an executor into an A2A server, using the official SDK's handler and routes."""

import time
from collections.abc import Sequence

from a2a.server.agent_execution import AgentExecutor
from a2a.server.context import ServerCallContext
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes import create_agent_card_routes, create_jsonrpc_routes
from a2a.server.tasks import InMemoryTaskStore
from a2a.types import AgentCard, Task, TaskState
from starlette.applications import Starlette
from starlette.middleware import Middleware

_KEEP_ENDED_TASKS_S = 600  # whoever sent the task gets its result right after it has ended
_ENDED = (
    TaskState.TASK_STATE_COMPLETED,
    TaskState.TASK_STATE_FAILED,
    TaskState.TASK_STATE_CANCELED,
)


class _TaskStore(InMemoryTaskStore):
    """The SDK's store of tasks (pieces of work, with all that was sent and answered), which never
    forgets one. This one does, some time after the task has ended (ADR-0001, M4.9).
    """

    def __init__(self) -> None:
        super().__init__()
        self._ended: dict[str, tuple[float, ServerCallContext]] = {}  # when, by task id

    async def save(self, task: Task, context: ServerCallContext) -> None:
        await super().save(task, context)
        now = time.monotonic()
        if task.status.state in _ENDED:
            self._ended[task.id] = (now, context)
        long_over = [
            (task_id, its_context)
            for task_id, (ended_at, its_context) in self._ended.items()
            if now - ended_at > _KEEP_ENDED_TASKS_S
        ]
        for task_id, _context in long_over:
            del self._ended[task_id]
        for task_id, its_context in long_over:
            await self.delete(task_id, its_context)


def build_a2a_app(
    agent_card: AgentCard, executor: AgentExecutor, *, middleware: Sequence[Middleware] = ()
) -> Starlette:
    """Serves `agent_card` (the server's public description) and runs tasks on `executor`."""
    handler = DefaultRequestHandler(
        agent_executor=executor, task_store=_TaskStore(), agent_card=agent_card
    )
    routes = [*create_agent_card_routes(agent_card), *create_jsonrpc_routes(handler, rpc_url="/")]
    return Starlette(routes=routes, middleware=middleware)
