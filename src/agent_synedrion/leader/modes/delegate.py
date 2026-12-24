"""Delegate mode: the main agent answers, with the help of workers if it wants any (ADR-0005,
ADR-0006), and of a verifier (ADR-0009).

1. The main agent gets the question. It answers it itself, or returns subtasks, and says how
   hard each one is.
2. Each subtask gets an agent: a cheap one if it is easy, the best one if it is hard. They work
   at the same time.
3. The main agent reviews the results, puts right what is wrong, and answers. If
   `limits.max_revise_rounds` allows it, it sends faulty ones back to who wrote them first. If it
   can't answer, the user gets every result in full.
4. If the main agent or the user wants the answer checked, a verifier looks for faults in it, once,
   and the main agent repairs them.
"""

import asyncio
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace

from agent_synedrion.common.schemas import Assignment, Plan, Revision, Subtask
from agent_synedrion.config import ModeConfig, RoleConfig
from agent_synedrion.leader.assignment import build_slot
from agent_synedrion.leader.check import found_nothing, split_check_line
from agent_synedrion.leader.errors import AgentCallFailed, LimitReached, QuestionError
from agent_synedrion.leader.handoff import marked, new_marker
from agent_synedrion.leader.modes.base import Mode
from agent_synedrion.leader.plan import PlanError, main_role, parse_work, plannable_labels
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
        marker = new_marker()
        has_team = len(run.available_agents()) > 1 and run.has_room_for_work()
        reply, plan = await self._ask_main(
            main,
            [marked("the user's question", question, marker=marker), *_wants_check(run)],
            run,
            step="Thinking",
            max_subtasks=run.limits.max_subtasks if has_team else 0,
        )
        if isinstance(plan, Plan):
            results = await self._hand_out(question, plan, main, run)
            try:
                reply = await self._reviewed(question, results, main, run)
            except QuestionError as error:
                if run.draft is None:
                    raise
                run.notes.append(f"Not fully reviewed, so here is each result in full: {error}")
                return run.draft
        return await self._checked(question, reply, main, run)

    async def _reviewed(
        self, question: str, results: dict[int, _Result], main: Assignment, run: QuestionRun
    ) -> str:
        """The main agent's answer from `results`. What it finds wrong with one goes back to who
        wrote it, and what comes of that takes its place in `results`.
        """
        new, again = list(results.values()), False
        rounds_left = run.limits.max_revise_rounds
        while True:
            run.draft = _in_full(results.values())
            done = [result.number for result in results.values() if result.output is not None]
            cut_short = bool(done and rounds_left) and not run.has_room_for_work()
            can_revise = done if rounds_left and not cut_short else []
            marker = new_marker()
            parts = [marked("the user's question", question, marker=marker)]
            for result in new:
                parts += _told(result, marker=marker, again=again)
            if can_revise:
                parts.append("Results can be sent back.")
            else:
                parts.append(
                    "End your answer with a short list of what is still wrong or open in the "
                    "results, if anything is."
                )
            reply, revision = await self._ask_main(
                main,
                [*parts, *_wants_check(run)],
                run,
                step="Checking the results",
                can_revise=can_revise,
            )
            if not isinstance(revision, Revision):
                if cut_short:
                    run.notes.append(
                        "Not fully reviewed: the limits left no room to send a result back."
                    )
                return reply
            new, again = await self._send_back(revision, results, run), True
            results |= {result.number: result for result in new if result.output is not None}
            rounds_left -= 1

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
            marker = new_marker()
            parts = [
                marked("the user's question", question, marker=marker),
                marked("what somebody found wrong with your answer", faults, marker=marker),
            ]
            reply, _none = await self._ask_main(main, parts, run, step="Repairing the answer")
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
        parts: Sequence[str],
        run: QuestionRun,
        *,
        step: str,
        max_subtasks: int = 0,
        can_revise: Collection[int] = (),
    ) -> tuple[str, Plan | Revision | None]:
        """Its reply to `parts`, and the work in it: subtasks, or results that it sends back. None
        if it answered. Raises `AgentCallFailed` if it fails, or returns unusable work twice.
        """
        labels = plannable_labels(
            (agent.tags() for agent in run.available_agents()), work_roles=self._work_roles
        )
        role = main_role(
            self._roles["main"],
            max_subtasks=run.limits.max_subtasks,
            labels=labels,
            work_roles=self._work_roles.values(),
        )
        asked = "\n\n".join(parts)
        if not max_subtasks and not can_revise:
            asked += "\n\nWrite the answer now. Nothing more can be handed out or sent back."

        text, reason = asked, ""
        for _attempt in range(2):
            reply = await run.call(main, role, text=text, step=step)
            if not reply.succeeded:
                raise AgentCallFailed(f"the main agent could not answer. {reply.error}")
            try:
                work = parse_work(
                    reply.output_text,
                    max_subtasks=max_subtasks,
                    labels=labels,
                    agents=[agent.tags() for agent in run.available_agents()],
                    can_revise=can_revise,
                )
            except PlanError as error:
                reason = str(error)
                text = (
                    f"{asked}\n\nThe work you returned was not usable: {reason}. Return only the "
                    "corrected work, with its first line as before, or only the answer."
                )
            else:
                return reply.output_text, work
        raise AgentCallFailed(
            f"the main agent returned unusable work twice. The last time: {reason}. "
            "`--mode single` answers without a team; `--main` chooses another main agent."
        )

    async def _hand_out(
        self, question: str, plan: Plan, main: Assignment, run: QuestionRun
    ) -> dict[int, _Result]:
        """Lets everybody work at the same time. The results, by the number of the subtask."""
        numbered = list(enumerate(plan.subtasks, start=1))
        # Everyone is chosen before anyone works, so a team that can't be filled costs nothing.
        workers = run.assign(
            [
                build_slot(
                    self._slots[_FALLBACK],
                    number,
                    role=self._role_of(subtask, run),
                    easy=subtask.difficulty == "easy",
                    requires=subtask.requires,
                    reviewed_by=run.who_has(main),
                )
                for number, subtask in numbered
            ]
        )
        providers = {agent.provider for agent in run.available_agents()}
        if len(providers) == 1 and None not in providers:
            run.notes.append(
                "All your agents are from one provider, so the review can miss mistakes that their "
                "models have in common."
            )
        # A TaskGroup, not `gather`: if the user stops the question, it waits until every agent
        # has been told to stop.
        async with asyncio.TaskGroup() as group:
            working = [
                group.create_task(self._first_result(question, number, subtask, worker, run))
                for (number, subtask), worker in zip(numbered, workers, strict=True)
            ]
        results = [task.result() for task in working]
        run.notes += [
            f"No result for {result.subtask.title}: {result.error}"
            for result in results
            if result.output is None
        ]
        return {result.number: result for result in results}

    async def _send_back(
        self, revision: Revision, results: Mapping[int, _Result], run: QuestionRun
    ) -> list[_Result]:
        """Has faulty results done again by who wrote them, whose conversations go on. Tells the
        user what was sent back, and why.
        """
        problems: dict[int, list[str]] = {}
        for fault in revision.revise:
            problems.setdefault(fault.subtask, []).append(fault.problem)
        async with asyncio.TaskGroup() as group:
            working = [
                group.create_task(self._second_result(results[number], "\n".join(found), run))
                for number, found in problems.items()
            ]
        return [task.result() for task in working]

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

    async def _first_result(
        self, question: str, number: int, subtask: Subtask, worker: Assignment, run: QuestionRun
    ) -> _Result:
        marker = new_marker()
        parts = [
            marked("the user's whole question, for context", question, marker=marker),
            marked("your subtask", f"{subtask.title}\n{subtask.instructions}", marker=marker),
        ]
        step = f"Working on: {subtask.title}"
        return await self._work(_Result(number, subtask, worker, output=None), parts, step, run)

    async def _second_result(self, first: _Result, problem: str, run: QuestionRun) -> _Result:
        title = first.subtask.title
        run.notes.append(f"Sent back to {run.who_has(first.worker)}, {title}: {problem}")
        parts = [
            marked("what is wrong with your result", problem, marker=new_marker()),
            "Write your whole result again, with this put right. If something in it isn't wrong, "
            "keep that and say why.",
        ]
        second = await self._work(first, parts, f"Doing again: {title}", run)
        if second.output is None:
            run.notes.append(
                f"Not fully reviewed: {title} is still its first version. {second.error}"
            )
        return second

    async def _work(
        self, of: _Result, parts: Sequence[str], step: str, run: QuestionRun
    ) -> _Result:
        """`of` with what its worker makes of `parts`, or with why there is nothing."""
        role = self._roles[of.worker.role]
        try:
            reply = await run.call(
                of.worker, role, text="\n\n".join(parts), step=step, keep_reserve=True
            )
        except LimitReached as error:
            return replace(of, output=None, error=str(error))
        if not reply.succeeded:
            return replace(of, output=None, error=reply.error)
        return replace(of, output=reply.output_text)


def _told(result: _Result, *, marker: str, again: bool) -> list[str]:
    """What the main agent is told of a subtask that has just been worked on. It remembers the
    first result of one that was done `again`.
    """
    number = result.number
    title = marked(f"title of subtask {number}", result.subtask.title, marker=marker)
    if result.output is not None:
        source = f"{'new ' if again else ''}result of subtask {number}"
        return [title, marked(source, result.output, marker=marker)]
    if again:
        return [title, f"Subtask {number} could not be done again. Its first result stands."]
    return [title, f"Subtask {number} has no result: its agent failed."]


def _in_full(results: Iterable[_Result]) -> str | None:
    """Every result, for when nobody can turn them into one answer. None if there is none."""
    finished = [result for result in results if result.output is not None]
    return "\n\n".join(f"## {done.subtask.title}\n\n{done.output}" for done in finished) or None


def _wants_check(run: QuestionRun) -> list[str]:
    return ["The user wants the answer checked: start it with the CHECK line."] if run.check else []
