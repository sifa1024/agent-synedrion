"""Mode interface.

A mode turns one user question into one final answer. It picks its team and talks to
agents only through the `QuestionRun` it is given, which enforces the limits and keeps
the cost report (ADR-0008, 2026-12-22 amendment).

Streaming progress to the user arrives with `DelegateMode` (M4), the first mode that has
more than one step to report.
"""

from abc import ABC, abstractmethod

from agent_synedrion.leader.run import QuestionRun


class Mode(ABC):
    """How a team works together to answer one question."""

    @abstractmethod
    async def run(self, *, question: str, run: QuestionRun) -> str:
        """The final answer to `question`. Raises `QuestionError` if there can't be one."""
