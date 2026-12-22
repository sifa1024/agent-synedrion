"""One question being answered: the only way a mode can reach an agent.

A mode gets a `QuestionRun` rather than the raw `ClientPool`, so that no mode can make a
call that skips the limits or goes missing from the cost report (AGENTS.md §7).

If an agent fails, another one takes over its conversation (ADR-0001, M4 amendment).
"""

import time
from collections import defaultdict
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from uuid import uuid4

from agent_synedrion.common.schemas import Assignment, CallCost, CostReport
from agent_synedrion.config import RoleConfig, Settings
from agent_synedrion.leader.assignment import Slot, assign
from agent_synedrion.leader.budget import Ledger
from agent_synedrion.leader.client_pool import ClientPool, ClientReply
from agent_synedrion.leader.errors import AssignmentError
from agent_synedrion.leader.registry import Registry, RegistryEntry


@dataclass
class _Seat:
    """A filled slot. The agent in it can change; its conversation (contextId) stays."""

    slot: Slot
    conversation: str
    assignment: Assignment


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
        conversation: str,
        requested_mode: str | None = None,
        main_agent: str | None = None,
        on_progress: Callable[[str], Awaitable[None]],
    ) -> None:
        self._registry = registry
        self._client_pool = client_pool
        self._settings = settings
        self._ledger = Ledger(settings.limits)
        self._deadline = time.time() + settings.limits.question_timeout_s
        self._conversation = conversation  # the one with the user, which may have begun earlier
        self._main_agent = main_agent
        self._seats: dict[str, _Seat] = {}  # by slot id
        self._failed: defaultdict[str, set[str]] = defaultdict(set)  # agents, by conversation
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
        conversations = [self._conversation if slot.with_user else str(uuid4()) for slot in slots]
        assignments = self._pick(slots, conversations)
        for slot, conversation, assignment in zip(slots, conversations, assignments, strict=True):
            self._seats[slot.id] = _Seat(slot, conversation, assignment)
        return assignments

    def _pick(self, slots: Sequence[Slot], conversations: Sequence[str]) -> list[Assignment]:
        """One agent per slot, none that already failed in the slot's conversation."""
        assignments = assign(
            [
                replace(slot, failed=frozenset(self._failed[conversation]))
                for slot, conversation in zip(slots, conversations, strict=True)
            ],
            self._registry,
            self._settings.assignment,
            team=self.team,
            main_agent=self._main_agent,
        )
        self.team.extend(assignments)
        return assignments

    def _take_over(self, seat: _Seat, reason: str | None) -> bool:
        """Puts another agent in `seat`, and tells the user. False if there is nobody left."""
        self._failed[seat.conversation].add(seat.assignment.agent_id)
        try:
            [seat.assignment] = self._pick([seat.slot], [seat.conversation])
        except AssignmentError:
            return False
        self.notes.append(f"{seat.assignment.agent_id} took over as {seat.slot.role}. {reason}")
        return True

    async def call(
        self,
        assignment: Assignment,
        role: RoleConfig,
        *,
        text: str,
        step: str,
        keep_reserve: bool = False,
    ) -> ClientReply:
        """Sends `text` to whoever has the assigned slot now. If that agent fails, the next one
        gets it, until one answers or nobody is left: then the last failure comes back, as a
        reply with `succeeded=False`. Raises `LimitReached` instead of sending when a limit is
        reached. `step` is what the user sees this call as. `keep_reserve`: see
        `Ledger.start_call`.
        """
        seat = self._seats[assignment.slot_id]
        while True:
            reply = await self._call_once(
                seat, role, text=text, step=step, keep_reserve=keep_reserve
            )
            if reply.succeeded or not self._take_over(seat, reply.error):
                return reply

    async def _call_once(
        self, seat: _Seat, role: RoleConfig, *, text: str, step: str, keep_reserve: bool
    ) -> ClientReply:
        """One call to the agent in `seat`, within the limits and in the cost report."""
        agent_id = seat.assignment.agent_id
        started_at: float | None = None
        counts_towards_cap = True

        async def start() -> None:
            nonlocal started_at
            self._ledger.start_call(keep_reserve=keep_reserve)
            started_at = time.monotonic()
            await self._on_progress(f"{step} ({agent_id}) ...")

        cost = CallCost(agent_id=agent_id, role=role.id, usage=None, cost_usd=None)
        try:
            reply = await self._client_pool.send(
                agent_id,
                context_id=seat.conversation,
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
