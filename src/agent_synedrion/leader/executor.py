"""Leader AgentExecutor.

Receives a user question, runs the injected `Mode`, and returns the final answer as an
artifact, with its cost report and team in `agent_synedrion.*` metadata. Whoever builds
this executor picks the mode (`leader/__main__.py`).
"""

import asyncio
from typing import Any

from a2a.helpers import new_task_from_user_message
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.server.tasks import TaskUpdater
from a2a.types import Part

from agent_synedrion.common.metadata import COST_REPORT, COST_USD, MAIN_AGENT, MODE, NOTES, TEAM
from agent_synedrion.config import Settings
from agent_synedrion.leader.client_pool import ClientPool
from agent_synedrion.leader.errors import QuestionError
from agent_synedrion.leader.modes.base import Mode
from agent_synedrion.leader.registry import Registry
from agent_synedrion.leader.run import QuestionRun


def _run_metadata(run: QuestionRun) -> dict[str, Any]:
    """What the run cost and who took part. Sent with failures too: they can cost money."""
    report = run.cost_report()
    return {
        COST_USD: report.total_usd,
        COST_REPORT: report.model_dump(),
        NOTES: run.notes,
        TEAM: [assignment.model_dump() for assignment in run.team],
    }


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


class LeaderAgentExecutor(AgentExecutor):
    """Runs the leader's `Mode` for each question it receives."""

    def __init__(
        self, mode: Mode, registry: Registry, client_pool: ClientPool, settings: Settings
    ) -> None:
        self._mode = mode
        self._registry = registry
        self._client_pool = client_pool
        self._settings = settings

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

        asked_for = dict(message.metadata)
        run = QuestionRun(
            registry=self._registry,
            client_pool=self._client_pool,
            settings=self._settings,
            requested_mode=_text(asked_for.get(MODE)),
            main_agent=_text(asked_for.get(MAIN_AGENT)),
        )
        timeout_s = self._settings.limits.question_timeout_s
        try:
            async with asyncio.timeout(timeout_s):
                answer = await self._mode.run(question=context.get_user_input(), run=run)
        except QuestionError as error:
            await self._fail(updater, str(error), run)
            return
        except TimeoutError:
            await self._fail(
                updater, f"no answer within {timeout_s:g}s (limits.question_timeout_s)", run
            )
            return

        await updater.add_artifact(
            parts=[Part(text=answer)], name="answer", metadata=_run_metadata(run)
        )
        await updater.complete()

    async def _fail(self, updater: TaskUpdater, reason: str, run: QuestionRun) -> None:
        await updater.failed(
            updater.new_agent_message([Part(text=reason)], metadata=_run_metadata(run))
        )

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        await self._updater(context, event_queue).cancel()
