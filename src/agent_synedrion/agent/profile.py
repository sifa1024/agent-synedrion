"""Model profiles, tiers and labels (ADR-0004 §1-§3).

- Profile: LiteLLM `get_model_info()` merged with overrides from models.yaml
  (price, max input tokens, capability flags, provider).
- Tier: relative ranking by blended price across ALL of the user's models.
  Price 0 -> tier:local. Unknown price -> tier:unclassified (never treated as free).
- Labels: cap:*, tier:*, provider:*, tool:*, plus user `labels_add`.
- Price source precedence (ADR-0002 §2, ADR-0004 "Pricing precedence"): manual
  `pricing` > `pricing_ref` lookup > `tier: local` (declared free) > looking `litellm`
  up in LiteLLM's own price map.
  When none of those resolve a price, `price_reason` says why and `price_suggestions`
  offers close matches from LiteLLM's own map (suggest only, never auto-rewritten).
"""

import difflib
import logging
import os

# Must run before `import litellm`: LiteLLM loads its price map at import time, and a
# remote fetch can silently fall back to the bundled map on failure, so the same machine
# could tier the same models differently across runs. A fixed assignment, not
# `setdefault`: this is the project's policy, not a value that yields to the user's own
# shell (contrast `common.settings.load_dotenv`, which deliberately does yield).
os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"

from dataclasses import dataclass
from typing import Literal

import litellm
from litellm.exceptions import ModelNotMappedError
from litellm.litellm_core_utils.get_model_cost_map import get_model_cost_map_source_info
from litellm.types.utils import ModelInfo

from agent_synedrion.common.labels import validate_label
from agent_synedrion.common.schemas import Price
from agent_synedrion.common.settings import ModelEntry

# Every path that can reach LiteLLM builds a profile first (a backend needs one to be
# built at all), so this is the one guaranteed-first place for process-wide LiteLLM
# configuration -- not scattered across call sites.
litellm.suppress_debug_info = True  # don't print LiteLLM's "file a bug"/provider banners
logging.getLogger("LiteLLM").setLevel(logging.WARNING)

_LONG_CONTEXT_TOKENS = 200_000

TIER_FRONTIER = "tier:frontier"
TIER_STANDARD = "tier:standard"
TIER_FAST = "tier:fast"
TIER_LOCAL = "tier:local"
TIER_UNCLASSIFIED = "tier:unclassified"

PriceLookupReason = Literal[
    "not_mapped", "missing_provider_prefix", "mapped_without_price", "lookup_error"
]
PricingSource = Literal["manual", "pricing_ref", "tier_local", "litellm"]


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
    pricing_source: PricingSource | None
    price_reason: PriceLookupReason | None
    price_suggestions: tuple[str, ...]

    @property
    def price(self) -> Price | None:
        """This model's list price, or None if it is unknown."""
        if self.input_price_per_mtok is None or self.output_price_per_mtok is None:
            return None
        return Price(
            input_per_mtok=self.input_price_per_mtok, output_per_mtok=self.output_price_per_mtok
        )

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


def price_map_source() -> str:
    """One-line summary of which LiteLLM price map is live, for `agent list`/`doctor`."""
    info = get_model_cost_map_source_info()
    pinned = " (LITELLM_LOCAL_MODEL_COST_MAP pinned)" if info["is_env_forced"] else ""
    return f"price map: {info['source']}{pinned}"


def _price_suggestions(model: str) -> tuple[str, ...]:
    """Up to 3 closest keys in LiteLLM's own price map. Suggestion only, never applied."""
    return tuple(difflib.get_close_matches(model, litellm.model_cost.keys(), n=3, cutoff=0.5))


def _lookup(model: str) -> tuple[ModelInfo | None, PriceLookupReason | None]:
    """LiteLLM's metadata for `model`, or the reason it has none."""
    if "/" not in model:
        try:
            litellm.get_llm_provider(model)
        except Exception:  # noqa: BLE001 -- any failure here means no provider prefix found
            return None, "missing_provider_prefix"
    try:
        info = litellm.get_model_info(model)
    except ModelNotMappedError:
        return None, "not_mapped"
    except Exception:  # noqa: BLE001 -- a real lookup failure, never silently "unclassified"
        return None, "lookup_error"
    if info.get("input_cost_per_token") is None or info.get("output_cost_per_token") is None:
        return info, "mapped_without_price"
    return info, None


def _resolved_prices(
    entry: ModelEntry, info: ModelInfo | None, reason: PriceLookupReason | None
) -> tuple[float | None, float | None, PricingSource | None, PriceLookupReason | None]:
    """(input, output) USD per 1M tokens and where they came from. `info`/`reason` are the
    caller's already-done `_lookup(entry.litellm)`, reused here so it isn't looked up twice.
    """
    if entry.pricing is not None:
        return entry.pricing.input_per_mtok, entry.pricing.output_per_mtok, "manual", None

    if entry.pricing_ref is not None:
        ref_info, ref_reason = _lookup(entry.pricing_ref)
        if ref_reason is not None or ref_info is None:
            return None, None, None, ref_reason
        input_per_token = ref_info.get("input_cost_per_token")
        output_per_token = ref_info.get("output_cost_per_token")
        assert input_per_token is not None and output_per_token is not None  # noqa: S101
        return input_per_token * 1_000_000, output_per_token * 1_000_000, "pricing_ref", None

    # The user says it runs on their own machine, so it is free. Checked before LiteLLM's
    # lookup: a local copy of an open model can share its id with a hosted, paid one.
    if entry.tier == "local":
        return 0.0, 0.0, "tier_local", None

    if reason is not None or info is None:
        return None, None, None, reason
    input_per_token = info.get("input_cost_per_token")
    output_per_token = info.get("output_cost_per_token")
    assert input_per_token is not None and output_per_token is not None  # noqa: S101
    return input_per_token * 1_000_000, output_per_token * 1_000_000, "litellm", None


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
    """The real provider name, preferring `entry.litellm`'s own lookup, then falling
    back to `pricing_ref`'s (ADR-0007 §2: for a `claude_print` entry, `entry.litellm` is
    a CLI-specific alias like "sonnet", not something LiteLLM can identify a provider
    from, but `pricing_ref` names a real LiteLLM id that can).
    """
    provider = info.get("litellm_provider") if info is not None else None
    if provider:
        return provider
    if entry.pricing_ref is not None:
        ref_info, _reason = _lookup(entry.pricing_ref)
        ref_provider = ref_info.get("litellm_provider") if ref_info is not None else None
        if ref_provider:
            return ref_provider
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
    lookups = {entry.id: _lookup(entry.litellm) for entry in entries}
    prices = {entry.id: _resolved_prices(entry, *lookups[entry.id]) for entry in entries}

    tiers: dict[str, str] = {}
    to_rank: list[tuple[str, float]] = []
    for entry in entries:
        if entry.tier:
            tiers[entry.id] = f"tier:{entry.tier}"
            continue
        input_price, output_price, _source, _reason = prices[entry.id]
        if input_price is None or output_price is None:
            tiers[entry.id] = TIER_UNCLASSIFIED
        elif input_price == 0 and output_price == 0:
            tiers[entry.id] = TIER_LOCAL
        else:
            to_rank.append((entry.id, (3 * input_price + output_price) / 4))
    tiers.update(_assign_tiers(to_rank))

    profiles = []
    for entry in entries:
        info, _litellm_reason = lookups[entry.id]
        input_price, output_price, pricing_source, price_reason = prices[entry.id]
        price_suggestions = (
            _price_suggestions(entry.pricing_ref or entry.litellm) if price_reason else ()
        )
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
                pricing_source=pricing_source,
                price_reason=price_reason,
                price_suggestions=price_suggestions,
            )
        )
    return profiles
