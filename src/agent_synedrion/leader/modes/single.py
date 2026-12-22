"""Single mode (ADR-0005 §1): one agent answers the whole question.

No planner and no synthesizer. It is the cheap path for questions that don't need a team,
and the baseline that any claim about delegate mode has to beat.
"""

from pathlib import Path

from agent_synedrion.common.settings import load_mode, load_role
from agent_synedrion.leader.assignment import Slot
from agent_synedrion.leader.errors import AgentCallFailed
from agent_synedrion.leader.modes.base import Mode
from agent_synedrion.leader.run import QuestionRun


class SingleMode(Mode):
    """Picks the best agent for one slot and returns its answer."""

    def __init__(self, *, modes_dir: Path, roles_dir: Path) -> None:
        [slot] = load_mode(modes_dir, "single").slots
        self._slot = Slot(
            id=f"{slot.role}-1",
            role=slot.role,
            requires=tuple(slot.requires),
            prefers=tuple(slot.prefers),
        )
        self._role = load_role(roles_dir, slot.role)

    async def run(self, *, question: str, run: QuestionRun) -> str:
        [assignment] = run.assign([self._slot])
        reply = await run.call(assignment, self._role, text=question)
        if not reply.succeeded:
            raise AgentCallFailed(f"the agent could not answer. {reply.error}")
        return reply.output_text
