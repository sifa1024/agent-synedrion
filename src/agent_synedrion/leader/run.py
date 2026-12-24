"""One question being answered: the only way a mode can reach an agent.

A mode gets a `QuestionRun` rather than the raw `ClientPool`, so that no mode can make a
call that skips the limits or goes missing from the cost report (AGENTS.md §7).

If an agent fails, another one takes over its conversation (ADR-0001, M4 amendments). The user
is asked first if that may cost money and the one before didn't (ADR-0003, M4 amendment).
"""

import asyncio
import time
from collections import Counter
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from uuid import uuid4

from agent_synedrion.common.schemas import Assignment, CallCost, CostReport
from agent_synedrion.config import RoleConfig, Settings
from agent_synedrion.leader.assignment import Slot, assign, listed_agents
from agent_synedrion.leader.budget import Ledger
from agent_synedrion.leader.client_pool import ClientPool, ClientReply
from agent_synedrion.leader.conversation import Conversation
from agent_synedrion.leader.errors import AssignmentError
from agent_synedrion.leader.registry import Registry, RegistryEntry


@dataclass
class _Seat:
    """A filled slot. The agent in it can change; its conversation stays."""

    slot: Slot
    conversation: Conversation
    failed: set[str]  # who isn't asked again in it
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
        conversation: Conversation,
        requested_mode: str | None = None,
        main_agent: str | None = None,
        check: bool | None = None,
        on_progress: Callable[[str], Awaitable[None]],
        ask_user: Callable[[str], Awaitable[bool]],
    ) -> None:
        self._registry = registry
        self._client_pool = client_pool
        self._settings = settings
        self._ledger = Ledger(settings.limits)
        self._deadline = time.time() + settings.limits.question_timeout_s
        self._conversation = conversation  # the one with the user, which may have begun earlier
        self._main_agent = main_agent
        self._seats: dict[str, _Seat] = {}  # by slot id
        self._failed: set[str] = set()  # in the conversation with the user
        self._must_be_free = False  # the user was asked, and said no
        self._asking = asyncio.Lock()
        self._ask_user = ask_user
        self._on_progress = on_progress
        self.requested_mode = requested_mode
        self.mode = requested_mode
        self.check = (
            check  # whether the user wants the answer checked; None: the main agent decides
        )
        self.draft: str | None = None  # what the user gets if time runs out; None: nothing yet
        self.limits = settings.limits
        self.team: list[Assignment] = []
        self.notes: list[str] = []

    def available_agents(self) -> list[RegistryEntry]:
        """Those that can be given something now. After a no to paying, only the free ones."""
        return [e for e in self._registry.available() if not (self._must_be_free and e.may_cost)]

    def has_room_for_work(self) -> bool:
        return self._ledger.has_room_for_work()

    def assign(self, slots: Sequence[Slot]) -> list[Assignment]:
        """Picks an agent for each slot and adds them to the team."""
        turns: Counter[str] = Counter()
        in_turn = []
        for slot in slots:
            in_turn.append(replace(slot, turn=turns[slot.role]))
            turns[slot.role] += 1
        failed = [self._failed if slot.leads else set() for slot in slots]
        assignments = self._pick(in_turn, failed)
        self.team.extend(assignments)
        for slot, not_again, assignment in zip(in_turn, failed, assignments, strict=True):
            conversation = self._conversation if slot.leads else Conversation(str(uuid4()))
            self._seats[slot.id] = _Seat(slot, conversation, not_again, assignment)
            self._note_who_is_missing(slot, assignment)
        return assignments

    def who_has(self, assignment: Assignment) -> str:
        """The agent in that slot now: another one can have taken over."""
        return self._seats[assignment.slot_id].assignment.agent_id

    def _note_who_is_missing(self, slot: Slot, assignment: Assignment) -> None:
        """Tells the user if the agent whose turn it was can't do it (ADR-0004, M4.1)."""
        listed = listed_agents(slot, self._settings.assignment, self._main_agent)
        if not listed:
            return
        wanted = listed[slot.turn % len(listed)]
        reason = self._registry.why_not(wanted, slot.requires, known_model=slot.checks is not None)
        note = (
            f"{wanted} isn't available as {slot.role}, so {assignment.agent_id} does it. {reason}"
        )
        if reason and note not in self.notes:
            self.notes.append(note)

    def _pick(self, slots: Sequence[Slot], failed: Sequence[set[str]]) -> list[Assignment]:
        """One agent per slot: none that failed there, or that the user doesn't want to pay."""
        costly = {e.id for e in self._registry.available() if e.may_cost and self._must_be_free}
        return assign(
            [
                replace(slot, failed=frozenset(not_again | costly))
                for slot, not_again in zip(slots, failed, strict=True)
            ],
            self._registry,
            self._settings.assignment,
            team=self.team,
            main_agent=self._main_agent,
        )

    def _next_for(self, seat: _Seat) -> Assignment | None:
        """Who could take over, or None if there is nobody left."""
        try:
            return self._pick([seat.slot], [seat.failed])[0]
        except AssignmentError:
            return None

    async def _take_over(self, seat: _Seat, reason: str | None) -> bool:
        """Puts another agent in `seat`, and tells the user. False if there is nobody left."""
        before = seat.assignment.agent_id
        seat.failed.add(before)
        following = self._next_for(seat)
        if (
            following is not None
            and self._may_cost(following.agent_id)
            and not self._may_cost(before)
            and not await self._user_agrees_to_pay(following.agent_id, reason)
        ):
            following = self._next_for(seat)  # somebody who costs nothing
        if following is None:
            return False
        seat.assignment = following
        self.team.append(following)
        self.notes.append(f"{following.agent_id} took over as {seat.slot.role}. {reason}")
        return True

    def _may_cost(self, agent_id: str) -> bool:
        entry = self._registry.by_id(agent_id)
        return entry is not None and entry.may_cost

    async def _user_agrees_to_pay(self, agent_id: str, reason: str | None) -> bool:
        """Asks the user, unless they have already said it (ADR-0003, M4 amendment)."""
        async with self._asking:  # when several workers fail together, one reply is for all
            if not self._conversation.may_cost and not self._must_be_free:
                self._conversation.may_cost = await self._ask_user(
                    f"{reason}\n{agent_id} can take over, but that may cost you money. Let agents "
                    "that cost money take over, for the rest of this conversation?"
                )
                self._must_be_free = not self._conversation.may_cost
                if self._must_be_free:
                    self.notes.append("Nobody who may cost money took over: you didn't agree.")
            return self._conversation.may_cost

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
            if reply.succeeded or not await self._take_over(seat, reply.error):
                return reply

    async def _call_once(
        self, seat: _Seat, role: RoleConfig, *, text: str, step: str, keep_reserve: bool
    ) -> ClientReply:
        """One call to the agent in `seat`, within the limits and in the cost report."""
        agent_id, conversation = seat.assignment.agent_id, seat.conversation
        entry = self._registry.by_id(agent_id)
        memory = entry.memory if entry is not None else agent_id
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
                context_id=conversation.id,
                role=role.id,
                role_prompt=role.prompt,
                text=conversation.message_for(memory, text),
                timeout=self._settings.limits.subtask_timeout_s,
                question_deadline=self._deadline,
                keep_until=None if seat.slot.leads else self._deadline,
                on_turn=start,
            )
            counts_towards_cap = reply.counts_towards_cap
            if reply.succeeded:
                conversation.add(text, reply.output_text, memory=memory)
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
