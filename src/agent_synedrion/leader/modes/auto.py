"""Chooses the mode of each question (ADR-0005, M4 amendment)."""

from collections.abc import Mapping

from agent_synedrion.leader.errors import QuestionError
from agent_synedrion.leader.modes.base import Mode
from agent_synedrion.leader.run import QuestionRun


class AutoMode(Mode):
    """The mode the user asked for, or else `default`. `auto` is delegate mode if there is
    more than one agent, and there the main agent decides whether it needs the others.
    """

    def __init__(self, modes: Mapping[str, Mode], *, default: str) -> None:
        self._modes = modes
        self._default = default

    async def run(self, *, question: str, run: QuestionRun) -> str:
        mode_id = run.requested_mode or self._default
        if mode_id == "auto":
            team = len(run.available_agents()) > 1 or run.check
            mode_id = "delegate" if team else "single"
        if mode_id not in self._modes:
            known = ", ".join(["auto", *self._modes])
            raise QuestionError(f"there is no mode {mode_id!r}; choose one of: {known}")
        if mode_id == "single" and run.check:
            raise QuestionError(
                "single mode is one call, so nobody can check its answer. Use `--mode auto` with "
                "`--check`"
            )
        run.mode = mode_id
        return await self._modes[mode_id].run(question=question, run=run)
