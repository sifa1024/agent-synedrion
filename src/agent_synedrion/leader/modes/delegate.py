"""Delegate mode: plan, work on the parts at the same time, merge (ADR-0005, ADR-0006).

1. The planner splits the question into subtasks, and says how hard each one is. It returns
   just one if splitting wouldn't help; that worker's result is then the answer.
2. Each subtask gets an agent: a cheap one if it is easy, the best one if it is hard.
3. The synthesizer merges the results. If it can't, the user gets every result in full.
"""

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from agent_synedrion.common.schemas import Assignment, Plan, Subtask
from agent_synedrion.config import ModeConfig, RoleConfig
from agent_synedrion.leader.assignment import build_slot
from agent_synedrion.leader.errors import AgentCallFailed, LimitReached
from agent_synedrion.leader.handoff import marked, new_marker
from agent_synedrion.leader.modes.base import Mode
from agent_synedrion.leader.plan import PlanError, parse_plan, plannable_labels, planner_role
from agent_synedrion.leader.run import QuestionRun


@dataclass(frozen=True)
class _Result:
    """What came of one subtask: its output, or why there is none."""

    subtask: Subtask
    output: str | None
    error: str | None = None


class DelegateMode(Mode):
    """A planner, one worker per subtask, and a synthesizer."""

    def __init__(self, config: ModeConfig, roles: Mapping[str, RoleConfig]) -> None:
        self._slots = {slot.role: slot for slot in config.slots}
        self._roles = roles

    async def run(self, *, question: str, run: QuestionRun) -> str:
        plan = await self._plan(question, run)
        needs_merging = len(plan.subtasks) > 1

        # Everyone is chosen before anyone works, so a team that can't be filled costs nothing.
        slots = [
            build_slot(
                self._slots["worker"],
                number,
                easy=subtask.difficulty == "easy",
                requires=subtask.requires,
                with_user=not needs_merging,  # its result is the answer: the next question needs it
            )
            for number, subtask in enumerate(plan.subtasks, start=1)
        ]
        if needs_merging:
            slots.append(build_slot(self._slots["synthesizer"], leads=True))
        team = run.assign(slots)

        # A TaskGroup, not `gather`: if the user stops the question, it waits until every agent
        # has been told to stop.
        async with asyncio.TaskGroup() as group:
            working = [
                group.create_task(
                    self._work(question, subtask, assignment, run, keep_reserve=needs_merging)
                )
                for subtask, assignment in zip(plan.subtasks, team, strict=False)
            ]
        results = [task.result() for task in working]
        if all(result.output is None for result in results):
            reasons = "; ".join(f"{result.subtask.title}: {result.error}" for result in results)
            raise AgentCallFailed(f"no agent could answer. {reasons}")
        if not needs_merging:
            return results[0].output or ""

        run.notes += [
            f"Missing part: {result.subtask.title}: {result.error}"
            for result in results
            if result.output is None
        ]
        return await self._merge(question, results, team[-1], run)

    async def _plan(self, question: str, run: QuestionRun) -> Plan:
        """Raises `AgentCallFailed` if the planner fails, or returns two unusable plans."""
        max_subtasks = run.limits.max_subtasks
        labels = plannable_labels(tag for agent in run.available_agents() for tag in agent.tags())
        role = planner_role(self._roles["planner"], max_subtasks=max_subtasks, labels=labels)
        [planner] = run.assign([build_slot(self._slots["planner"], leads=True)])

        asked = marked("the user's question", question, marker=new_marker())
        text, reason = asked, ""
        for _attempt in range(2):
            reply = await run.call(planner, role, text=text, step="Planning")
            if not reply.succeeded:
                raise AgentCallFailed(f"the planner could not answer. {reply.error}")
            try:
                return parse_plan(reply.output_text, max_subtasks=max_subtasks, labels=labels)
            except PlanError as error:
                reason = str(error)
                text = f"{asked}\n\nYour last plan was not usable: {reason}. Return only the JSON."
        raise AgentCallFailed(
            f"the planner ({run.team[-1].agent_id}) returned two unusable plans. The last one: "
            f"{reason}. `--mode single` answers without a plan; `--main` chooses another planner."
        )

    async def _work(
        self,
        question: str,
        subtask: Subtask,
        assignment: Assignment,
        run: QuestionRun,
        *,
        keep_reserve: bool,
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
                assignment,
                self._roles["worker"],
                text=text,
                step=f"Working on: {subtask.title}",
                keep_reserve=keep_reserve,
            )
        except LimitReached as error:
            return _Result(subtask, output=None, error=str(error))
        if not reply.succeeded:
            return _Result(subtask, output=None, error=reply.error)
        return _Result(subtask, output=reply.output_text)

    async def _merge(
        self, question: str, results: Sequence[_Result], assignment: Assignment, run: QuestionRun
    ) -> str:
        marker = new_marker()
        parts = [marked("the user's question", question, marker=marker)]
        for number, result in enumerate(results, start=1):
            title = marked(f"title of subtask {number}", result.subtask.title, marker=marker)
            output = (
                f"Subtask {number} has no result: its agent failed."
                if result.output is None
                else marked(f"result of subtask {number}", result.output, marker=marker)
            )
            parts += [title, output]
        try:
            reply = await run.call(
                assignment, self._roles["synthesizer"], text="\n\n".join(parts), step="Merging"
            )
            if reply.succeeded:
                return reply.output_text
            reason = reply.error
        except LimitReached as error:
            reason = str(error)
        run.notes.append(f"Not merged, so here is each result in full: {reason}")
        return "\n\n".join(
            f"## {result.subtask.title}\n\n{result.output}"
            for result in results
            if result.output is not None
        )
