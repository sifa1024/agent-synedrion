"""Model profiles, tiers and labels (ADR-0004 §1-§3).

- Profile: LiteLLM `get_model_info()` merged with overrides from models.yaml
  (price, max input tokens, capability flags, provider).
- Tier: blended price compared with the most expensive of the user's models.
  Unknown price -> tier:unclassified (never treated as free). Ollama models, and those with
  `tier: local`, are tier:local; a price of 0 alone doesn't make a model local.
- Labels: cap:*, tier:*, provider:*, tool:*, plus user `labels_add`.
- Price source precedence (ADR-0002 §2, ADR-0004 "Pricing precedence"): manual
  `pricing` > `pricing_ref` lookup > local (free) > looking `litellm`
  up in LiteLLM's own price map.
  When none of those resolve a price, `price_reason` says why and `price_suggestions`
  offers close matches from LiteLLM's own map (suggest only, never auto-rewritten).
"""

import difflib
import logging
from dataclasses import dataclass
from typing import Literal

import litellm
from litellm.exceptions import ModelNotMappedError
from litellm.litellm_core_utils.get_model_cost_map import get_model_cost_map_source_info
from litellm.types.utils import ModelInfo

from agent_synedrion.common.schemas import Price
from agent_synedrion.config import ModelEntry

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

# The lowest price, as a share of the most expensive model's, that still gets each tier.
_FRONTIER_MIN_SHARE = 0.6
_STANDARD_MIN_SHARE = 0.3

PriceLookupReason = Literal[
    "not_mapped", "missing_provider_prefix", "mapped_without_price", "lookup_error"
]
PricingSource = Literal["manual", "pricing_ref", "local", "litellm"]

# LiteLLM's names for Ollama, which runs models on the user's own machine.
_LOCAL_PROVIDERS = ("ollama", "ollama_chat")


@dataclass(frozen=True)
class ModelProfile:
    """What agent_synedrion knows about one configured model, after ADR-0004 derivation."""

    id: str
    provider: str
    price: Price | None  # None: unknown
    max_input_tokens: int | None
    capability_labels: tuple[str, ...]
    tier_label: str
    labels_add: tuple[str, ...]
    pricing_source: PricingSource | None
    price_reason: PriceLookupReason | None
    price_suggestions: tuple[str, ...]

    def labels(self) -> list[str]:
        """Every label on this agent's card: derived cap/tier/provider, plus the user's own.
        A model has one tier and one provider, so the user's label replaces the derived one.
        """
        labels = {*self.capability_labels, *self.labels_add}
        for derived in (self.tier_label, f"provider:{self.provider}"):
            namespace, _, _ = derived.partition(":")
            if not any(label.startswith(f"{namespace}:") for label in self.labels_add):
                labels.add(derived)
        return sorted(labels)


def price_map_source() -> str:
    """One-line summary of which LiteLLM price map is live, for `agent list`/`doctor`."""
    info = get_model_cost_map_source_info()
    pinned = " (LITELLM_LOCAL_MODEL_COST_MAP pinned)" if info["is_env_forced"] else ""
    return f"price map: {info['source']}{pinned}"


def _price_suggestions(model: str) -> tuple[str, ...]:
    """Up to 3 closest keys in LiteLLM's own price map. Suggestion only, never applied."""
    return tuple(difflib.get_close_matches(model, litellm.model_cost.keys(), n=3, cutoff=0.5))


def _is_local(entry: ModelEntry) -> bool:
    return entry.tier == "local" or entry.litellm.partition("/")[0] in _LOCAL_PROVIDERS


def _has_price(info: ModelInfo) -> bool:
    """`get_model_info` reports a missing price as 0, so a 0 only counts if LiteLLM's price
    map really says 0.
    """
    costs = (info.get("input_cost_per_token"), info.get("output_cost_per_token"))
    if all(costs):
        return True
    listed = litellm.model_cost.get(info.get("key") or "", {})
    return None not in (listed.get("input_cost_per_token"), listed.get("output_cost_per_token"))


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
    if not _has_price(info):
        return info, "mapped_without_price"
    return info, None


def _listed_price(info: ModelInfo) -> Price:
    """LiteLLM's price for a model that `_lookup` found one for."""
    input_per_token = info.get("input_cost_per_token")
    output_per_token = info.get("output_cost_per_token")
    assert input_per_token is not None and output_per_token is not None  # noqa: S101
    return Price(
        input_per_mtok=input_per_token * 1_000_000, output_per_mtok=output_per_token * 1_000_000
    )


def _resolved_price(
    entry: ModelEntry, info: ModelInfo | None, reason: PriceLookupReason | None
) -> tuple[Price | None, PricingSource | None, PriceLookupReason | None]:
    """The price, where it came from, and why there is none. `info`/`reason` are the
    caller's already-done `_lookup(entry.litellm)`, reused here so it isn't looked up twice.
    """
    if entry.pricing is not None:
        return entry.pricing, "manual", None

    if entry.pricing_ref is not None:
        ref_info, ref_reason = _lookup(entry.pricing_ref)
        if ref_reason is not None or ref_info is None:
            return None, None, ref_reason
        return _listed_price(ref_info), "pricing_ref", None

    # It runs on the user's own machine, so it is free. Checked before LiteLLM's lookup: a
    # local copy of an open model can share its id with a hosted, paid one.
    if _is_local(entry):
        return Price(input_per_mtok=0, output_per_mtok=0), "local", None

    if reason is not None or info is None:
        return None, None, reason
    return _listed_price(info), "litellm", None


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


def _tiers_by_price(blended: dict[str, float]) -> dict[str, str]:
    """ADR-0004 §2: a tier says how close a model's price is to the most expensive one's.
    A free hosted model is `fast`, also when there is nothing to compare it with.
    """
    highest = max(blended.values(), default=0)
    tiers: dict[str, str] = {}
    for model_id, price in blended.items():
        share = price / highest if highest else 0
        if share >= _FRONTIER_MIN_SHARE:
            tiers[model_id] = TIER_FRONTIER
        elif share >= _STANDARD_MIN_SHARE:
            tiers[model_id] = TIER_STANDARD
        else:
            tiers[model_id] = TIER_FAST
    return tiers


def build_profiles(entries: list[ModelEntry]) -> list[ModelProfile]:
    """Builds every model's profile, including its tier relative to all of them."""
    lookups = {entry.id: _lookup(entry.litellm) for entry in entries}
    prices = {entry.id: _resolved_price(entry, *lookups[entry.id]) for entry in entries}

    tiers: dict[str, str] = {}
    blended: dict[str, float] = {}
    for entry in entries:
        if entry.tier:
            tiers[entry.id] = f"tier:{entry.tier}"
            continue
        price, _source, _reason = prices[entry.id]
        if _is_local(entry):
            tiers[entry.id] = TIER_LOCAL
        elif price is None:
            tiers[entry.id] = TIER_UNCLASSIFIED
        else:
            blended[entry.id] = price.blended_per_mtok
    tiers.update(_tiers_by_price(blended))

    profiles = []
    for entry in entries:
        info, _litellm_reason = lookups[entry.id]
        price, pricing_source, price_reason = prices[entry.id]
        price_suggestions = (
            _price_suggestions(entry.pricing_ref or entry.litellm) if price_reason else ()
        )
        profiles.append(
            ModelProfile(
                id=entry.id,
                provider=_provider(entry, info),
                price=price,
                max_input_tokens=info.get("max_input_tokens") if info is not None else None,
                capability_labels=_capability_labels(info),
                tier_label=tiers[entry.id],
                labels_add=tuple(entry.labels_add),
                pricing_source=pricing_source,
                price_reason=price_reason,
                price_suggestions=price_suggestions,
            )
        )
    return profiles
