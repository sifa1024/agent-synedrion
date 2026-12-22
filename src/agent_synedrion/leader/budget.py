"""Cost ledger and per-question limits (ADR-0003, 2026-12-22 amendment).

- Sums `agent_synedrion.cost_usd` per answer; unknown stays unknown (ADR-0002 §5).
- Before each call, refuses it if known spend has reached `limits.budget_cap_usd`, or if
  `limits.max_calls_per_question` calls were already made. The second limit is what still
  holds when costs are unknown and so can't count towards the first.
"""

from agent_synedrion.common.schemas import CallCost, CostReport
from agent_synedrion.config import Limits
from agent_synedrion.leader.errors import LimitReached


class Ledger:
    """What one question has spent so far."""

    def __init__(self, limits: Limits) -> None:
        self._limits = limits
        self._started = 0
        self._calls: list[CallCost] = []

    def start_call(self, *, keep_reserve: bool = False) -> None:
        """Claims one call, or raises `LimitReached`. Claiming before the call is sent is
        what keeps calls that run at the same time from all slipping under the limit. A call
        that has to wait claims when its turn comes: the ones before it may have cost a lot.

        `keep_reserve` is for a call whose result still has to be merged: it leaves money
        and one call for that.
        """
        known_usd = self.report().known_usd
        cap, max_calls = self._limits.budget_cap_usd, self._limits.max_calls_per_question
        if keep_reserve:
            max_calls -= 1
            if known_usd >= cap * self._limits.worker_budget_share:
                raise LimitReached(
                    f"stopped to keep money for merging: ${known_usd:.4f} spent of ${cap:.2f} "
                    "(limits.worker_budget_share)"
                )
        if known_usd >= cap:
            raise LimitReached(
                f"stopped at the budget cap: ${known_usd:.4f} spent of ${cap:.2f} "
                "(limits.budget_cap_usd)"
            )
        if self._started >= max_calls:
            raise LimitReached(
                f"stopped after {self._started} calls (limits.max_calls_per_question)"
            )
        self._started += 1

    def record(self, call: CallCost) -> None:
        self._calls.append(call)

    def report(self) -> CostReport:
        costs = [call.cost_usd for call in self._calls]
        known_usd = sum(cost for cost in costs if cost is not None)
        return CostReport(
            calls=list(self._calls),
            total_usd=None if None in costs else known_usd,
            known_usd=known_usd,
        )
