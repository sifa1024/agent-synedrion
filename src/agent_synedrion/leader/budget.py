"""Cost ledger and per-question limits (ADR-0003, 2026-12-22 amendment).

- Sums `agent_synedrion.cost_usd` per answer; unknown stays unknown (ADR-0002 §5).
- Before each call, refuses it if known spend has reached `limits.budget_cap_usd`, or if
  `limits.max_calls_per_question` calls were already made. The second limit is what still
  holds when costs are unknown and so can't count towards the first.
"""

from agent_synedrion.common.schemas import CallCost, CostReport
from agent_synedrion.common.settings import Limits
from agent_synedrion.leader.errors import LimitReached


class Ledger:
    """What one question has spent so far."""

    def __init__(self, limits: Limits) -> None:
        self._limits = limits
        self._started = 0
        self._calls: list[CallCost] = []

    def start_call(self) -> None:
        """Claims one call, or raises `LimitReached`. Claiming before the call is sent is
        what keeps calls that run at the same time from all slipping under the limit.
        """
        known_usd = self.report().known_usd
        if known_usd >= self._limits.budget_cap_usd:
            raise LimitReached(
                f"stopped at the budget cap: ${known_usd:.4f} spent of "
                f"${self._limits.budget_cap_usd:.2f} (limits.budget_cap_usd)"
            )
        if self._started >= self._limits.max_calls_per_question:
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
