"""Model profiles, tiers and labels (ADR-0004 §1-§3).

- Profile: LiteLLM `get_model_info()` merged with overrides from models.yaml
  (price, max input tokens, capability flags, provider).
- Tier: relative ranking by blended price across ALL of the user's models.
  Price 0 -> tier:local. Unknown price -> tier:unclassified (never treated as free).
- Labels: cap:*, tier:*, provider:*, tool:*, plus user `labels_add`.
"""

from dataclasses import dataclass

import litellm
from litellm.exceptions import ModelNotMappedError
from litellm.types.utils import ModelInfo

from agent_synedrion.common.labels import validate_label
from agent_synedrion.common.settings import ModelEntry

_LONG_CONTEXT_TOKENS = 200_000

TIER_FRONTIER = "tier:frontier"
TIER_STANDARD = "tier:standard"
TIER_FAST = "tier:fast"
TIER_LOCAL = "tier:local"
TIER_UNCLASSIFIED = "tier:unclassified"


@dataclass(frozen=True)
class ModelProfile:
    """What agent_synedrion knows about one configured model, after ADR-0004 derivation."""

    id: str
    provider: str
    input_price_per_mtok: float | None
    output_price_per_mtok: float | None
    max_input_tokens: int | None
    capability_labels: tuple[str, ...]
    tier_label: str
    labels_add: tuple[str, ...]

    @property
    def blended_price_per_mtok(self) -> float | None:
        """USD per 1M tokens, weighted 3 input : 1 output (ADR-0004 §2). None if unpriced."""
        if self.input_price_per_mtok is None or self.output_price_per_mtok is None:
            return None
        return (3 * self.input_price_per_mtok + self.output_price_per_mtok) / 4

    def labels(self) -> list[str]:
        """Every label on this agent's card: derived cap/tier/provider, plus the user's own."""
        derived = {*self.capability_labels, self.tier_label, f"provider:{self.provider}"}
        return sorted(derived | set(self.labels_add))


def _model_info(entry: ModelEntry) -> ModelInfo | None:
    """LiteLLM's metadata for `entry.litellm`, or None if LiteLLM has no price data for it."""
    try:
        return litellm.get_model_info(entry.litellm)
    except ModelNotMappedError:
        return None


def _resolved_prices(
    entry: ModelEntry, info: ModelInfo | None
) -> tuple[float | None, float | None]:
    """(input, output) USD per 1M tokens: the user's `pricing` override, else LiteLLM's price."""
    if entry.pricing is not None:
        return entry.pricing.input_per_mtok, entry.pricing.output_per_mtok
    if info is None:
        return None, None
    input_per_token = info.get("input_cost_per_token")
    output_per_token = info.get("output_cost_per_token")
    if input_per_token is None or output_per_token is None:
        return None, None
    return input_per_token * 1_000_000, output_per_token * 1_000_000


def _capability_labels(info: ModelInfo | None) -> tuple[str, ...]:
    if info is None:
        return ()
    labels = []
    if info.get("supports_function_calling"):
        labels.append("cap:tools")
    if info.get("supports_reasoning"):
        labels.append("cap:reasoning")
    if info.get("supports_vision"):
        labels.append("cap:vision")
    if info.get("supports_response_schema"):
        labels.append("cap:json")
    max_input = info.get("max_input_tokens")
    if max_input is not None and max_input >= _LONG_CONTEXT_TOKENS:
        labels.append("cap:long-context")
    return tuple(labels)


def _provider(entry: ModelEntry, info: ModelInfo | None) -> str:
    provider = info.get("litellm_provider") if info is not None else None
    if provider:
        return provider
    head, _, _ = entry.litellm.partition("/")
    return head or "unknown"


def _assign_tiers(priced: list[tuple[str, float]]) -> dict[str, str]:
    """ADR-0004 §2: rank agents with a known price > 0 by blended price, split into thirds."""
    if not priced:
        return {}
    ids = [agent_id for agent_id, _ in sorted(priced, key=lambda item: item[1], reverse=True)]
    if len(ids) == 1:
        return {ids[0]: TIER_STANDARD}
    if len(ids) == 2:
        return {ids[0]: TIER_FRONTIER, ids[1]: TIER_FAST}

    base, remainder = divmod(len(ids), 3)
    sizes = [base + (1 if i < remainder else 0) for i in range(3)]
    tiers: dict[str, str] = {}
    index = 0
    for tier_label, size in zip((TIER_FRONTIER, TIER_STANDARD, TIER_FAST), sizes, strict=True):
        for agent_id in ids[index : index + size]:
            tiers[agent_id] = tier_label
        index += size
    return tiers


def build_profiles(entries: list[ModelEntry]) -> list[ModelProfile]:
    """Builds every model's profile, including the relative tier ranking across all of them."""
    infos = {entry.id: _model_info(entry) for entry in entries}
    prices = {entry.id: _resolved_prices(entry, infos[entry.id]) for entry in entries}

    tiers: dict[str, str] = {}
    to_rank: list[tuple[str, float]] = []
    for entry in entries:
        if entry.tier:
            tiers[entry.id] = f"tier:{entry.tier}"
            continue
        input_price, output_price = prices[entry.id]
        if input_price is None or output_price is None:
            tiers[entry.id] = TIER_UNCLASSIFIED
        elif input_price == 0 and output_price == 0:
            tiers[entry.id] = TIER_LOCAL
        else:
            to_rank.append((entry.id, (3 * input_price + output_price) / 4))
    tiers.update(_assign_tiers(to_rank))

    profiles = []
    for entry in entries:
        info = infos[entry.id]
        input_price, output_price = prices[entry.id]
        profiles.append(
            ModelProfile(
                id=entry.id,
                provider=_provider(entry, info),
                input_price_per_mtok=input_price,
                output_price_per_mtok=output_price,
                max_input_tokens=info.get("max_input_tokens") if info is not None else None,
                capability_labels=_capability_labels(info),
                tier_label=tiers[entry.id],
                labels_add=tuple(validate_label(label) for label in entry.labels_add),
            )
        )
    return profiles
