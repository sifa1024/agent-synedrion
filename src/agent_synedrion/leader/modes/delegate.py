"""Delegate mode: the main agent answers, with the help of workers if it wants any (ADR-0005,
ADR-0006), and of a verifier (ADR-0009).

1. The main agent gets the question. It answers it itself, or returns subtasks, and says how
   hard each one is.
2. Each subtask gets an agent: a cheap one if it is easy, the best one if it is hard. They work
   at the same time.
3. The main agent gets the results. It answers, or hands out work again, as often as
   `limits.max_rounds` allows. If it can't answer, the user gets every result in full.
4. If the main agent or the user wants the answer checked, a verifier looks for faults in it, once,
   and the main agent repairs them.
"""

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from agent_synedrion.common.schemas import Assignment, Plan, Subtask
from agent_synedrion.config import ModeConfig, RoleConfig
from agent_synedrion.leader.assignment import build_slot
from agent_synedrion.leader.check import found_nothing, split_check_line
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
    """The main agent, one worker per subtask, and a verifier."""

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
                reply, plan = await self._ask_main(
                    main, question, new, run, earlier=results, may_hand_out=may_hand_out
                )
                if plan is None:
                    return await self._checked(question, reply, main, run)
                new = await self._hand_out(question, plan, results, run)
                results += new
                rounds_left -= 1
        except QuestionError as error:
            finished = [result for result in results if result.output is not None]
            if not finished:
                raise
            run.notes.append(f"Not merged, so here is each result in full: {error}")
            return "\n\n".join(f"## {done.subtask.title}\n\n{done.output}" for done in finished)

    async def _checked(self, question: str, reply: str, main: Assignment, run: QuestionRun) -> str:
        """The answer in the main agent's `reply`, repaired if it was worth a check and somebody
        found faults in it. Whatever goes wrong here, the answer itself is not lost.
        """
        context, answer = split_check_line(reply)
        if run.check is False or (run.check is None and context is None):
            return answer
        run.draft = answer
        undone = "This answer was not checked"
        try:
            slot = build_slot(self._slots["verifier"], checks=run.who_has(main))
            [verifier] = run.assign([slot])
            faults = await self._find_faults(question, answer, context, verifier, run)
            checked_by = run.who_has(verifier)
            if checked_by == run.who_has(main):
                checked_by += " (which also wrote it: nobody else could)"
            if found_nothing(faults):
                run.notes.append(f"Checked by {checked_by}: no problems found.")
                return answer
            undone = f"Checked by {checked_by}, but not repaired"
            run.draft = f"{answer}\n\n## What the check found\n\n{faults}"
            reply, _plan = await self._ask_main(
                main, question, [], run, earlier=[], may_hand_out=False, faults=faults
            )
        except QuestionError as error:
            run.notes.append(f"{undone}: {error}")
            return run.draft
        run.notes.append(f"Checked by {checked_by}, then revised.")
        return split_check_line(reply)[1]

    async def _find_faults(
        self,
        question: str,
        answer: str,
        context: str | None,
        verifier: Assignment,
        run: QuestionRun,
    ) -> str:
        """`context`: what a verifier has to know from the conversation, which it can't see."""
        marker = new_marker()
        parts = [marked("the user's question", question, marker=marker)]
        if context:
            parts.append(marked("what was said before it", context, marker=marker))
        parts.append(marked("the answer to check", answer, marker=marker))
        reply = await run.call(
            verifier,
            self._roles["verifier"],
            text="\n\n".join(parts),
            step="Looking for faults",
            keep_reserve=True,
        )
        if not reply.succeeded:
            raise AgentCallFailed(f"nobody could do it. {reply.error}")
        return reply.output_text

    async def _ask_main(
        self,
        main: Assignment,
        question: str,
        new: Sequence[_Result],
        run: QuestionRun,
        *,
        earlier: Sequence[_Result],
        may_hand_out: bool,
        faults: str | None = None,
    ) -> tuple[str, Plan | None]:
        """Its reply, and the plan if it hands out work. It is told the `new` results; it remembers
        the others of the `earlier` ones, and its answer if that has `faults`. Raises
        `AgentCallFailed` if it fails, or returns two unusable plans.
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
        if faults is not None:
            parts.append(
                marked("what somebody found wrong with your answer", faults, marker=marker)
            )
        elif run.check:
            parts.append("The user wants the answer checked: start it with the CHECK line.")
        if not may_hand_out:
            parts.append("Write the answer now. No more work can be handed out.")
        asked = text = "\n\n".join(parts)

        reason = ""
        for _attempt in range(2):
            step = (
                "Repairing the answer" if faults else "Checking the results" if new else "Thinking"
            )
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
                return reply.output_text, plan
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
