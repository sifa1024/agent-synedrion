"""One question being answered: the only way a mode can reach an agent.

A mode gets a `QuestionRun` rather than the raw `ClientPool`, so that no mode can make a
call that skips the limits or goes missing from the cost report (AGENTS.md §7).
"""

import time
from collections.abc import Awaitable, Callable, Sequence

from agent_synedrion.common.schemas import Assignment, CallCost, CostReport
from agent_synedrion.config import RoleConfig, Settings
from agent_synedrion.leader.assignment import Slot, assign
from agent_synedrion.leader.budget import Ledger
from agent_synedrion.leader.client_pool import ClientPool, ClientReply
from agent_synedrion.leader.registry import Registry, RegistryEntry


class QuestionRun:
    """The team, the limits and the spending of one question, and what the user asked for:
    a mode, or an agent to lead it. `mode` is the one that answers it, `notes` what the user
    should know about the answer.
    """

    def __init__(
        self,
        *,
        registry: Registry,
        client_pool: ClientPool,
        settings: Settings,
        requested_mode: str | None = None,
        main_agent: str | None = None,
        on_progress: Callable[[str], Awaitable[None]],
    ) -> None:
        self._registry = registry
        self._client_pool = client_pool
        self._settings = settings
        self._ledger = Ledger(settings.limits)
        self._deadline = time.time() + settings.limits.question_timeout_s
        self._main_agent = main_agent
        self._on_progress = on_progress
        self.requested_mode = requested_mode
        self.mode = requested_mode
        self.limits = settings.limits
        self.team: list[Assignment] = []
        self.notes: list[str] = []

    def available_agents(self) -> list[RegistryEntry]:
        return self._registry.available()

    def assign(self, slots: Sequence[Slot]) -> list[Assignment]:
        """Picks an agent for each slot and adds them to the team."""
        assignments = assign(
            slots,
            self._registry,
            self._settings.assignment,
            team=self.team,
            main_agent=self._main_agent,
        )
        self.team.extend(assignments)
        return assignments

    async def call(
        self,
        assignment: Assignment,
        role: RoleConfig,
        *,
        text: str,
        step: str,
        keep_reserve: bool = False,
    ) -> ClientReply:
        """Sends `text` to the assigned agent. Raises `LimitReached` instead of sending when
        a limit is reached; a failed call comes back as a reply with `succeeded=False`.
        `step` is what the user sees this call as. `keep_reserve`: see `Ledger.start_call`.
        """
        started_at: float | None = None
        counts_towards_cap = True

        async def start() -> None:
            nonlocal started_at
            self._ledger.start_call(keep_reserve=keep_reserve)
            started_at = time.monotonic()
            await self._on_progress(f"{step} ({assignment.agent_id}) ...")

        cost = CallCost(agent_id=assignment.agent_id, role=role.id, usage=None, cost_usd=None)
        try:
            reply = await self._client_pool.send(
                assignment.agent_id,
                role=role.id,
                role_prompt=role.prompt,
                text=text,
                timeout=self._settings.limits.subtask_timeout_s,
                question_deadline=self._deadline,
                on_turn=start,
            )
            counts_towards_cap = reply.counts_towards_cap
            cost = cost.model_copy(
                update={
                    "usage": reply.usage,
                    "cost_usd": reply.cost_usd,
                    "billed": reply.billed,
                    "model": reply.model,
                    "instead_of": reply.instead_of,
                    "outcome": "done" if reply.succeeded else "failed",
                }
            )
        finally:
            # Also when the question is stopped during the call: it may have been paid for, so
            # it is reported, with an unknown cost.
            if started_at is not None:
                cost.seconds = round(time.monotonic() - started_at, 1)
                self._ledger.record(cost, counts_towards_cap=counts_towards_cap)
        if started_at is not None:
            await self._on_progress(f"{step}: {cost.outcome} ({cost.seconds:.0f}s)")
        return reply

    def cost_report(self) -> CostReport:
        return self._ledger.report()
