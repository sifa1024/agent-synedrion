"""Cost ledger and per-question limits (ADR-0003, 2026-12-22 amendment).

- Sums `agent_synedrion.cost_usd` per answer; unknown stays unknown (ADR-0002 §5).
- Before each call, refuses it if the money spent has reached `limits.budget_cap_usd` (when the
  user set one), or if `limits.max_calls_per_question` calls were already made. The second
  limit always holds: also without a budget, and for calls that can't count towards it, which
  are those with an unknown cost and those the user's own subscription pays for.
"""

from agent_synedrion.common.schemas import CallCost, CostReport
from agent_synedrion.config import Limits
from agent_synedrion.leader.errors import LimitReached


class Ledger:
    """What one question has spent so far."""

    def __init__(self, limits: Limits) -> None:
        self._limits = limits
        self._started = 0
        self._spent_usd = 0.0  # what counts towards the cap
        self._calls: list[CallCost] = []

    def start_call(self, *, keep_reserve: bool = False) -> None:
        """Claims one call, or raises `LimitReached`. Claiming before the call is sent is
        what keeps calls that run at the same time from all slipping under the limit. A call
        that has to wait claims when its turn comes: the ones before it may have cost a lot.

        `keep_reserve` is for a worker's call: it leaves money and one call for the answer.
        """
        cap, max_calls = self._limits.budget_cap_usd, self._limits.max_calls_per_question
        if keep_reserve:
            max_calls -= 1
            if self._workers_share_is_spent():
                raise LimitReached(
                    f"stopped to keep money for the answer: ${self._spent_usd:.4f} spent of "
                    f"${cap:g} (limits.worker_budget_share; `chat --budget` allows more)"
                )
        if cap is not None and self._spent_usd >= cap:
            raise LimitReached(
                f"stopped at the budget cap: ${self._spent_usd:.4f} spent of ${cap:g} "
                "(limits.budget_cap_usd; `chat --budget` allows more)"
            )
        if self._started >= max_calls:
            raise LimitReached(
                f"stopped after {self._started} calls (limits.max_calls_per_question)"
            )
        self._started += 1

    def has_room_for_work(self) -> bool:
        """Whether the main agent can hand out work with its next call: there must be room for
        that call, for a worker, and for the answer.
        """
        return (
            self._started + 3 <= self._limits.max_calls_per_question
            and not self._workers_share_is_spent()
        )

    def _workers_share_is_spent(self) -> bool:
        cap = self._limits.budget_cap_usd
        return cap is not None and self._spent_usd >= cap * self._limits.worker_budget_share

    def record(self, call: CallCost, *, counts_towards_cap: bool) -> None:
        self._calls.append(call)
        if counts_towards_cap:
            self._spent_usd += call.cost_usd or 0

    def report(self) -> CostReport:
        costs = [call.cost_usd for call in self._calls]
        known_usd = sum(cost for cost in costs if cost is not None)
        return CostReport(
            calls=list(self._calls),
            total_usd=None if None in costs else known_usd,
            known_usd=known_usd,
        )
