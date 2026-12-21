"""Mode interface.

A mode turns one user question into one final answer, using whatever agents the
registry makes available. `DelegateMode` (M4) is the only real implementation planned
for V1; M3 only defines this boundary so `leader/executor.py` and `leader/server.py` can
be built and tested against a trivial test-double mode.

Deliberately minimal for now: no `budget` or progress-emitter parameter yet. Those
arrive with M4, once there's a real multi-subtask flow with a budget to enforce and
progress worth streaming (ADR-0008 §5) -- adding them now, with nothing to plug into
them, would be exactly the kind of unused parameter AGENTS.md §5 asks to avoid.
"""

from abc import ABC, abstractmethod

from agent_synedrion.leader.client_pool import ClientPool
from agent_synedrion.leader.registry import Registry


class Mode(ABC):
    """How a team works together to answer one question."""

    @abstractmethod
    async def run(self, *, question: str, registry: Registry, client_pool: ClientPool) -> str:
        """Returns the final answer text for `question`."""
