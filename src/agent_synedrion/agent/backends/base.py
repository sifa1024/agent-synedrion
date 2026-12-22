"""Backend interface.

An async call that takes messages + call parameters and returns: output text, Usage,
and cost_usd (None when the price is unknown).
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass

from agent_synedrion.common.schemas import Usage


@dataclass(frozen=True)
class BackendMessage:
    """One turn of the chat sent to the backend (chat role, not an agent_synedrion role)."""

    role: str
    content: str


@dataclass(frozen=True)
class BackendReply:
    """What a backend call produced."""

    output_text: str
    usage: Usage
    cost_usd: float | None
    billed: bool = True  # False: `cost_usd` is an equivalent API cost, not a bill (ADR-0007 §3)
    model: str | None = None  # the model that answered, as the provider calls it
    instead_of: str | None = None  # the configured model, if another one answered


class Backend(ABC):
    """Calls a model and reports what that call cost."""

    @abstractmethod
    async def complete(self, *, role: str, messages: list[BackendMessage]) -> BackendReply:
        """Completes `messages` for the agent playing `role` (ADR-0001 §1)."""
