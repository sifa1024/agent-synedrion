"""Delegate mode: the main agent answers, with the help of workers if it wants any (ADR-0005,
ADR-0006).

1. The main agent gets the question. It answers it itself, or returns subtasks, and says how
   hard each one is.
2. Each subtask gets an agent: a cheap one if it is easy, the best one if it is hard. They work
   at the same time.
3. The main agent gets the results. It answers, or hands out work again, as often as
   `limits.max_rounds` allows. If it can't answer, the user gets every result in full.
"""

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from agent_synedrion.common.schemas import Assignment, Plan, Subtask
from agent_synedrion.config import ModeConfig, RoleConfig
from agent_synedrion.leader.assignment import build_slot
from agent_synedrion.leader.errors import AgentCallFailed, LimitReached, QuestionError
from agent_synedrion.leader.handoff import marked, new_marker
from agent_synedrion.leader.modes.base import Mode
from agent_synedrion.leader.plan import PlanError, main_role, parse_plan, plannable_labels
from agent_synedrion.leader.run import QuestionRun

_FALLBACK = "worker"  # the role of a subtask that has none, or one that doesn't exist


@dataclass(frozen=True)
class _Result:
    """What came of one subtask: its output, or why there is none."""

    number: int
    subtask: Subtask
    worker: Assignment
    output: str | None
    error: str | None = None


class DelegateMode(Mode):
    """The main agent, and one worker per subtask."""

    def __init__(self, config: ModeConfig, roles: Mapping[str, RoleConfig]) -> None:
        self._slots = {slot.role: slot for slot in config.slots}
        self._roles = roles
        self._work_roles = {role.id: role for role in roles.values() if role.for_subtasks}

    async def run(self, *, question: str, run: QuestionRun) -> str:
        [main] = run.assign([build_slot(self._slots["main"], leads=True)])
        results: list[_Result] = []
        new: list[_Result] = []
        rounds_left = run.limits.max_rounds
        try:
            while True:
                may_hand_out = rounds_left > 0 and run.has_room_for_work()
                reply = await self._ask_main(
                    main, question, new, run, earlier=results, may_hand_out=may_hand_out
                )
                if isinstance(reply, str):
                    return reply
                new = await self._hand_out(question, reply, results, run)
                results += new
                rounds_left -= 1
        except QuestionError as error:
            finished = [result for result in results if result.output is not None]
            if not finished:
                raise
            run.notes.append(f"Not merged, so here is each result in full: {error}")
            return "\n\n".join(f"## {done.subtask.title}\n\n{done.output}" for done in finished)

    async def _ask_main(
        self,
        main: Assignment,
        question: str,
        new: Sequence[_Result],
        run: QuestionRun,
        *,
        earlier: Sequence[_Result],
        may_hand_out: bool,
    ) -> str | Plan:
        """Its answer, or the work it hands out. It is told the `new` results; it remembers the
        others of the `earlier` ones. Raises `AgentCallFailed` if it fails, or returns two unusable
        plans.
        """
        labels = plannable_labels(tag for agent in run.available_agents() for tag in agent.tags())
        role = main_role(
            self._roles["main"],
            max_subtasks=run.limits.max_subtasks,
            labels=labels,
            work_roles=self._work_roles.values(),
        )
        marker = new_marker()
        parts = [marked("the user's question", question, marker=marker)]
        for result in new:
            parts.append(
                marked(f"title of subtask {result.number}", result.subtask.title, marker=marker)
            )
            parts.append(
                f"Subtask {result.number} has no result: its agent failed."
                if result.output is None
                else marked(f"result of subtask {result.number}", result.output, marker=marker)
            )
        if not may_hand_out:
            parts.append("Write the answer now. No more work can be handed out.")
        asked = text = "\n\n".join(parts)

        reason = ""
        for _attempt in range(2):
            step = "Checking the results" if new else "Thinking"
            reply = await run.call(main, role, text=text, step=step)
            if not reply.succeeded:
                raise AgentCallFailed(f"the main agent could not answer. {reply.error}")
            try:
                plan = parse_plan(
                    reply.output_text,
                    max_subtasks=run.limits.max_subtasks if may_hand_out else 0,
                    labels=labels,
                    can_continue={
                        result.number: result.worker.slot_id
                        for result in earlier
                        if result.output is not None
                    },
                )
            except PlanError as error:
                reason = str(error)
                text = (
                    f"{asked}\n\nThe JSON you returned was not usable: {reason}. Return only the "
                    "corrected JSON, or only the answer."
                )
            else:
                return reply.output_text if plan is None else plan
        raise AgentCallFailed(
            f"the main agent returned two unusable plans. The last one: {reason}. "
            "`--mode single` answers without a team; `--main` chooses another main agent."
        )

    async def _hand_out(
        self, question: str, plan: Plan, earlier: Sequence[_Result], run: QuestionRun
    ) -> list[_Result]:
        """Lets everybody work at the same time. A subtask that continues an earlier one goes to
        the same worker, whose conversation goes on.
        """
        numbered = list(enumerate(plan.subtasks, start=len(earlier) + 1))
        # Everyone is chosen before anyone works, so a team that can't be filled costs nothing.
        chosen = iter(
            run.assign(
                [
                    build_slot(
                        self._slots[_FALLBACK],
                        number,
                        role=self._role_of(subtask, run),
                        easy=subtask.difficulty == "easy",
                        requires=subtask.requires,
                    )
                    for number, subtask in numbered
                    if subtask.continues is None
                ]
            )
        )
        # A TaskGroup, not `gather`: if the user stops the question, it waits until every agent
        # has been told to stop.
        async with asyncio.TaskGroup() as group:
            working = [
                group.create_task(
                    self._work(
                        question,
                        number,
                        subtask,
                        next(chosen)
                        if subtask.continues is None
                        else earlier[subtask.continues - 1].worker,
                        run,
                    )
                )
                for number, subtask in numbered
            ]
        results = [task.result() for task in working]
        run.notes += [
            f"No result for {result.subtask.title}: {result.error}"
            for result in results
            if result.output is None
        ]
        return results

    def _role_of(self, subtask: Subtask, run: QuestionRun) -> str:
        """The role its worker plays. The main agent isn't asked again if it made one up: the
        rest of the plan is fine, and another call costs more than a general worker loses.
        """
        if subtask.role in self._work_roles:
            return subtask.role
        wrong = (
            f"the role {subtask.role[:40]!r}, which doesn't exist" if subtask.role else "no role"
        )
        run.notes.append(f"{subtask.title} was given {wrong}, so {_FALLBACK} did it.")
        return _FALLBACK

    async def _work(
        self, question: str, number: int, subtask: Subtask, worker: Assignment, run: QuestionRun
    ) -> _Result:
        marker = new_marker()
        text = "\n\n".join(
            [
                marked("the user's whole question, for context", question, marker=marker),
                marked("your subtask", f"{subtask.title}\n{subtask.instructions}", marker=marker),
            ]
        )
        try:
            reply = await run.call(
                worker,
                self._roles[worker.role],
                text=text,
                step=f"Working on: {subtask.title}",
                keep_reserve=True,
            )
        except LimitReached as error:
            return _Result(number, subtask, worker, output=None, error=str(error))
        if not reply.succeeded:
            return _Result(number, subtask, worker, output=None, error=reply.error)
        return _Result(number, subtask, worker, output=reply.output_text)
