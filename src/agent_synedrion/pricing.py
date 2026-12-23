"""What a model's price says: its tier (ADR-0004 §2), and what its tokens cost.

The agent host uses it for the user's own models, the leader for external agents.
"""

from agent_synedrion.common.schemas import Price

# The lowest price, as a share of the most expensive model's, that still gets each tier.
_FRONTIER_MIN_SHARE = 0.6
_STANDARD_MIN_SHARE = 0.3


def tier_by_price(blended_per_mtok: float, *, highest: float) -> str:
    """How close a price is to `highest`, the most expensive model's. A free hosted model is
    `fast`, also when there is nothing to compare it with.
    """
    share = blended_per_mtok / highest if highest else 0
    if share >= _FRONTIER_MIN_SHARE:
        return "frontier"
    return "standard" if share >= _STANDARD_MIN_SHARE else "fast"


def cost_of_tokens(price: Price, *, prompt: int, completion: int) -> float:
    """In USD."""
    return (prompt * price.input_per_mtok + completion * price.output_per_mtok) / 1_000_000
