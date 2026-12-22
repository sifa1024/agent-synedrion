"""The cost ledger and per-question limits (ADR-0003, 2026-12-22 amendment).

- costs add up exactly; one unknown cost makes the total unknown, never a smaller number.
- no call starts once the money spent reaches the budget cap.
- without a budget cap only the number of calls is limited.
- what the user's own subscription pays for doesn't count towards the cap, only as a call.
- the call limit holds even when every cost is unknown, and counts calls still running.
"""

import pytest

from agent_synedrion.common.schemas import CallCost
from agent_synedrion.config import Settings
from agent_synedrion.leader.budget import Ledger
from agent_synedrion.leader.errors import LimitReached


def _call(cost_usd: float | None) -> CallCost:
    return CallCost(agent_id="a", role="worker", usage=None, cost_usd=cost_usd)


def test_costs_add_up(settings: Settings) -> None:
    ledger = Ledger(settings.limits)
    for cost in (0.001, 0.002, 0.0):
        ledger.record(_call(cost), counts_towards_cap=True)

    report = ledger.report()
    assert report.total_usd == pytest.approx(0.003)
    assert len(report.calls) == 3


def test_one_unknown_cost_makes_the_total_unknown(settings: Settings) -> None:
    ledger = Ledger(settings.limits)
    ledger.record(_call(0.001), counts_towards_cap=True)
    ledger.record(_call(None), counts_towards_cap=True)

    report = ledger.report()
    assert report.total_usd is None
    assert report.known_usd == pytest.approx(0.001)


def test_no_call_starts_once_the_cap_is_reached(settings: Settings) -> None:
    ledger = Ledger(settings.limits)
    ledger.start_call()
    ledger.record(_call(0.24), counts_towards_cap=True)
    ledger.start_call()  # still under the 0.25 cap
    ledger.record(_call(0.01), counts_towards_cap=True)

    with pytest.raises(LimitReached, match="budget_cap_usd"):
        ledger.start_call()


def test_without_a_cap_only_the_number_of_calls_is_limited(settings: Settings) -> None:
    settings.limits.budget_cap_usd = None
    ledger = Ledger(settings.limits)
    for _ in range(2):
        ledger.start_call(keep_reserve=True)
        ledger.record(_call(100.0), counts_towards_cap=True)

    with pytest.raises(LimitReached, match="max_calls_per_question"):
        ledger.start_call(keep_reserve=True)
    ledger.start_call()  # the call kept for the answer


def test_subscription_calls_only_count_as_calls(settings: Settings) -> None:
    ledger = Ledger(settings.limits)
    for _ in range(3):
        ledger.start_call()  # 1 dollar each, over the 0.25 cap
        ledger.record(_call(1.0), counts_towards_cap=False)

    assert ledger.report().total_usd == pytest.approx(3.0)
    with pytest.raises(LimitReached, match="max_calls_per_question"):
        ledger.start_call()


def test_call_limit_holds_when_costs_are_unknown(settings: Settings) -> None:
    ledger = Ledger(settings.limits)
    for _ in range(3):
        ledger.start_call()
        ledger.record(_call(None), counts_towards_cap=True)

    with pytest.raises(LimitReached, match="max_calls_per_question"):
        ledger.start_call()


def test_call_limit_counts_calls_still_running(settings: Settings) -> None:
    ledger = Ledger(settings.limits)
    for _ in range(3):
        ledger.start_call()

    with pytest.raises(LimitReached):
        ledger.start_call()
