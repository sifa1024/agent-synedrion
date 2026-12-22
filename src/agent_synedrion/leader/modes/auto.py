"""Chooses the mode of each question (ADR-0005, M4 amendment)."""

from collections.abc import Mapping

from agent_synedrion.leader.errors import QuestionError
from agent_synedrion.leader.modes.base import Mode
from agent_synedrion.leader.run import QuestionRun


class AutoMode(Mode):
    """The mode the user asked for, or else `default`. `auto` is delegate mode if there is
    more than one agent to choose from: with only one, planning would only add its own cost.
    """

    def __init__(self, modes: Mapping[str, Mode], *, default: str) -> None:
        self._modes = modes
        self._default = default

    async def run(self, *, question: str, run: QuestionRun) -> str:
        mode_id = run.requested_mode or self._default
        if mode_id == "auto":
            mode_id = "delegate" if len(run.available_agents()) > 1 else "single"
        if mode_id not in self._modes:
            known = ", ".join(["auto", *self._modes])
            raise QuestionError(f"there is no mode {mode_id!r}; choose one of: {known}")
        run.mode = mode_id
        return await self._modes[mode_id].run(question=question, run=run)
