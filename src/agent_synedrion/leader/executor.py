"""Leader AgentExecutor.

Receives a user question, runs the injected `Mode`, and returns the final answer as an
artifact, with its cost report and team in `agent_synedrion.*` metadata. Every step on the
way is a status update. Whoever builds this executor picks the mode (`leader/__main__.py`).

The questions of one `chat` session have the same A2A `contextId`, so they are one conversation
(ADR-0001, M4 amendments).
"""

import asyncio
from collections.abc import Mapping
from typing import Any

from a2a.helpers import new_task_from_user_message
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.server.tasks import TaskUpdater
from a2a.types import Message, Part, TaskState

from agent_synedrion.common.metadata import (
    BUDGET,
    CHECK,
    COST_REPORT,
    COST_USD,
    MAIN_AGENT,
    MODE,
    NOTES,
    TEAM,
)
from agent_synedrion.config import ConfigError, Settings, with_budget
from agent_synedrion.leader.client_pool import ClientPool
from agent_synedrion.leader.conversation import Conversation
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


class _Question:
    """One question that is being answered.

    If the user has to be asked something, that takes more than one A2A request. The first one
    ends with the task in the state `input-required`, and the reply is a message for the same
    task. In between, `answering` goes on, but there is nobody to send updates to.
    """

    run: QuestionRun
    answering: asyncio.Task[str]
    _reply: asyncio.Future[str]  # to what was asked last

    def __init__(self, updater: TaskUpdater) -> None:
        self._updater = updater
        self.listening = asyncio.Event()  # a request is open
        self.listening.set()
        self.asks: asyncio.Queue[str] = asyncio.Queue()
        self.ended = asyncio.Event()

    async def show(self, progress: str) -> None:
        await self.listening.wait()
        await self._updater.update_status(
            TaskState.TASK_STATE_WORKING,
            message=self._updater.new_agent_message([Part(text=progress)]),
        )

    async def ask_user(self, text: str) -> bool:
        """Whether the user says yes to `text`."""
        self.listening.clear()
        self._reply = asyncio.get_running_loop().create_future()
        self.asks.put_nowait(f"{text} (yes/no)")
        return (await self._reply).strip().lower() in ("y", "yes")

    def go_on(self, reply: str, updater: TaskUpdater) -> None:
        self._updater = updater
        self.listening.set()
        if not self._reply.done():  # it is if the question ran out of time while waiting
            self._reply.set_result(reply)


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
        self._conversations: dict[str, Conversation] = {}  # with the user, by context id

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

        question = self._questions.get(updater.task_id)
        if question is not None:
            question.go_on(context.get_user_input(), updater)
        else:
            try:
                question = self._start(context.get_user_input(), dict(message.metadata), updater)
            except ConfigError as error:
                await updater.failed(updater.new_agent_message([Part(text=str(error))]))
                return
        await self._follow(question, updater)

    def _start(self, text: str, asked_for: Mapping[str, Any], updater: TaskUpdater) -> _Question:
        """Raises `ConfigError` if the budget the user asked for is not one."""
        settings = self._settings
        if BUDGET in asked_for:
            settings = with_budget(settings, asked_for[BUDGET])
        check = asked_for.get(CHECK)
        question = self._questions[updater.task_id] = _Question(updater)
        conversation = self._conversations.setdefault(
            updater.context_id, Conversation(updater.context_id)
        )
        question.run = QuestionRun(
            registry=self._registry,
            client_pool=self._client_pool,
            settings=settings,
            conversation=conversation,
            requested_mode=_text(asked_for.get(MODE)),
            main_agent=_text(asked_for.get(MAIN_AGENT)),
            check=check if isinstance(check, bool) else None,
            on_progress=question.show,
            ask_user=question.ask_user,
        )
        question.answering = asyncio.create_task(
            self._answer(text, question.run, conversation, updater.task_id)
        )
        return question

    async def _answer(
        self, text: str, run: QuestionRun, conversation: Conversation, task_id: str
    ) -> str:
        timeout_s = self._settings.limits.question_timeout_s
        try:
            async with asyncio.timeout(timeout_s):
                answer = await self._mode.run(question=text, run=run)
        except TimeoutError:
            if run.draft is None:
                raise
            answer = run.draft
            run.notes.append(
                f"The check of this answer was stopped after {timeout_s:g}s "
                "(limits.question_timeout_s)."
            )
        finally:
            if self._usage_log is not None:
                self._usage_log.write(task_id, run)
        conversation.end_question(text, answer)
        return answer

    async def _follow(self, question: _Question, updater: TaskUpdater) -> None:
        """Waits until the question is answered, or something has to be asked first."""
        asking = asyncio.create_task(question.asks.get())
        try:
            await asyncio.wait({question.answering, asking}, return_when=asyncio.FIRST_COMPLETED)
        except asyncio.CancelledError:  # the leader itself is shutting down
            question.answering.cancel()
            await asyncio.wait({question.answering})
            raise
        finally:
            asking.cancel()
        if asking.done():
            await updater.requires_input(updater.new_agent_message([Part(text=asking.result())]))
        else:
            await self._end(question, updater)

    async def _end(self, question: _Question, updater: TaskUpdater) -> None:
        """Ends the task with the answer, or with the reason there is none."""
        run = question.run
        try:
            answer = question.answering.result()
        except QuestionError as error:
            await updater.failed(_message(updater, str(error), run))
        except TimeoutError:
            timeout_s = self._settings.limits.question_timeout_s
            reason = f"no answer within {timeout_s:g}s (limits.question_timeout_s)"
            await updater.failed(_message(updater, reason, run))
        except asyncio.CancelledError:
            await updater.cancel(_message(updater, "stopped", run))
        else:
            await updater.add_artifact(
                parts=[Part(text=answer)], name="answer", metadata=_run_metadata(run)
            )
            await updater.complete()
        finally:
            del self._questions[updater.task_id]
            question.ended.set()

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        """Stops a question, and with it every agent working on it. The task ends once they have
        stopped, so that the user sees what was spent.
        """
        updater = self._updater(context, event_queue)
        question = self._questions.get(updater.task_id)
        if question is None:  # it had not really started yet
            await updater.cancel()
            return
        question.answering.cancel()
        if question.listening.is_set():
            await question.ended.wait()  # `execute` ends the task
        else:
            await asyncio.wait({question.answering})
            await self._end(question, updater)
