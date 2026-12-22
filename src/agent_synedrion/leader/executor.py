"""Leader AgentExecutor.

Receives a user question, runs the injected `Mode`, and returns the final answer as an
artifact, with its cost report and team in `agent_synedrion.*` metadata. Every step on the
way is a status update. Whoever builds this executor picks the mode (`leader/__main__.py`).
"""

import asyncio
from dataclasses import dataclass, field
from typing import Any

from a2a.helpers import new_task_from_user_message
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.server.tasks import TaskUpdater
from a2a.types import Message, Part, TaskState

from agent_synedrion.common.metadata import (
    BUDGET,
    COST_REPORT,
    COST_USD,
    MAIN_AGENT,
    MODE,
    NOTES,
    TEAM,
)
from agent_synedrion.config import ConfigError, Settings, with_budget
from agent_synedrion.leader.client_pool import ClientPool
from agent_synedrion.leader.errors import QuestionError
from agent_synedrion.leader.modes.base import Mode
from agent_synedrion.leader.registry import Registry
from agent_synedrion.leader.run import QuestionRun
from agent_synedrion.leader.usage_log import UsageLog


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


def _message(updater: TaskUpdater, text: str, run: QuestionRun) -> Message:
    return updater.new_agent_message([Part(text=text)], metadata=_run_metadata(run))


@dataclass
class _Question:
    """One question that is being answered."""

    answering: asyncio.Task[str]
    stopped_by_user: bool = False
    ended: asyncio.Event = field(default_factory=asyncio.Event)


class LeaderAgentExecutor(AgentExecutor):
    """Runs the leader's `Mode` for each question it receives."""

    def __init__(
        self,
        mode: Mode,
        registry: Registry,
        client_pool: ClientPool,
        settings: Settings,
        usage_log: UsageLog | None,
    ) -> None:
        self._mode = mode
        self._registry = registry
        self._client_pool = client_pool
        self._settings = settings
        self._usage_log = usage_log
        self._questions: dict[str, _Question] = {}  # by task id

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
        settings = self._settings
        if BUDGET in asked_for:
            try:
                settings = with_budget(settings, asked_for[BUDGET])
            except ConfigError as error:
                await updater.failed(updater.new_agent_message([Part(text=str(error))]))
                return

        async def show(progress: str) -> None:
            await updater.update_status(
                TaskState.TASK_STATE_WORKING,
                message=updater.new_agent_message([Part(text=progress)]),
            )

        run = QuestionRun(
            registry=self._registry,
            client_pool=self._client_pool,
            settings=settings,
            conversation=updater.context_id,
            requested_mode=_text(asked_for.get(MODE)),
            main_agent=_text(asked_for.get(MAIN_AGENT)),
            on_progress=show,
        )
        answering = asyncio.create_task(self._mode.run(question=context.get_user_input(), run=run))
        question = self._questions[updater.task_id] = _Question(answering)
        try:
            await self._finish(question, updater, run)
        finally:
            if self._usage_log is not None:
                self._usage_log.write(updater.task_id, run)
            del self._questions[updater.task_id]
            question.ended.set()

    async def _finish(self, question: _Question, updater: TaskUpdater, run: QuestionRun) -> None:
        """Waits for the answer, and ends the task with it or with the reason there is none."""
        timeout_s = self._settings.limits.question_timeout_s
        try:
            async with asyncio.timeout(timeout_s):
                answer = await question.answering
        except QuestionError as error:
            await updater.failed(_message(updater, str(error), run))
        except TimeoutError:
            reason = f"no answer within {timeout_s:g}s (limits.question_timeout_s)"
            await updater.failed(_message(updater, reason, run))
        except asyncio.CancelledError:
            if not question.stopped_by_user:
                raise  # the leader itself is shutting down
            await updater.cancel(_message(updater, "stopped", run))
        else:
            await updater.add_artifact(
                parts=[Part(text=answer)], name="answer", metadata=_run_metadata(run)
            )
            await updater.complete()

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        """Stops a question, and with it every agent working on it. `execute` ends the task,
        once they have stopped, so that the user sees what was spent.
        """
        updater = self._updater(context, event_queue)
        question = self._questions.get(updater.task_id)
        if question is None:  # it had not really started yet
            await updater.cancel()
            return
        question.stopped_by_user = True
        question.answering.cancel()
        await question.ended.wait()
