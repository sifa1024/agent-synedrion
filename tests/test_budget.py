"""The cost ledger and per-question limits (ADR-0003, 2026-12-22 amendment).

- costs add up exactly; one unknown cost makes the total unknown, never a smaller number.
- no call starts once known spend reaches the budget cap.
- the call limit holds even when every cost is unknown, and counts calls still running.
"""

import pytest

from agent_synedrion.common.schemas import CallCost
from agent_synedrion.common.settings import Settings
from agent_synedrion.leader.budget import Ledger
from agent_synedrion.leader.errors import LimitReached


def _call(cost_usd: float | None) -> CallCost:
    return CallCost(agent_id="a", role="worker", usage=None, cost_usd=cost_usd)


def test_costs_add_up(settings: Settings) -> None:
    ledger = Ledger(settings.limits)
    for cost in (0.001, 0.002, 0.0):
        ledger.record(_call(cost))

    report = ledger.report()
    assert report.total_usd == pytest.approx(0.003)
    assert len(report.calls) == 3


def test_one_unknown_cost_makes_the_total_unknown(settings: Settings) -> None:
    ledger = Ledger(settings.limits)
    ledger.record(_call(0.001))
    ledger.record(_call(None))

    report = ledger.report()
    assert report.total_usd is None
    assert report.known_usd == pytest.approx(0.001)


def test_no_call_starts_once_the_cap_is_reached(settings: Settings) -> None:
    ledger = Ledger(settings.limits)
    ledger.start_call()
    ledger.record(_call(0.24))
    ledger.start_call()  # still under the 0.25 cap
    ledger.record(_call(0.01))

    with pytest.raises(LimitReached, match="budget_cap_usd"):
        ledger.start_call()


def test_call_limit_holds_when_costs_are_unknown(settings: Settings) -> None:
    ledger = Ledger(settings.limits)
    for _ in range(3):
        ledger.start_call()
        ledger.record(_call(None))

    with pytest.raises(LimitReached, match="max_calls_per_question"):
        ledger.start_call()


def test_call_limit_counts_calls_still_running(settings: Settings) -> None:
    ledger = Ledger(settings.limits)
    for _ in range(3):
        ledger.start_call()

    with pytest.raises(LimitReached):
        ledger.start_call()
