"""Deterministic fake backend for tests (and later `agent-synedrion demo`).

Scripted responses keyed by role, fixed usage and a fixed cost per call, so that cost
aggregation and budget limits can be asserted exactly. No network, no keys.
"""

from collections.abc import Mapping

from agent_synedrion.agent.backends.base import Backend, BackendMessage, BackendReply
from agent_synedrion.common.schemas import Usage

DEFAULT_REPLY = "(fake backend reply)"
DEFAULT_COST_USD = 0.000123
DEFAULT_USAGE = Usage(prompt_tokens=10, completion_tokens=10)


class FakeBackend(Backend):
    """Returns a scripted reply for a role, or `default_reply` if none is scripted."""

    def __init__(
        self,
        replies_by_role: Mapping[str, str] | None = None,
        *,
        default_reply: str = DEFAULT_REPLY,
        cost_usd: float | None = DEFAULT_COST_USD,
        usage: Usage = DEFAULT_USAGE,
        model: str | None = None,
        instead_of: str | None = None,
    ) -> None:
        self._replies_by_role = dict(replies_by_role or {})
        self._default_reply = default_reply
        self._cost_usd = cost_usd
        self._usage = usage
        self._model = model
        self._instead_of = instead_of

    async def complete(self, *, role: str, messages: list[BackendMessage]) -> BackendReply:
        output_text = self._replies_by_role.get(role, self._default_reply)
        return BackendReply(
            output_text=output_text,
            usage=self._usage,
            cost_usd=self._cost_usd,
            model=self._model,
            instead_of=self._instead_of,
        )
