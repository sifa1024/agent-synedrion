"""Default backend: the LiteLLM Python SDK, embedded (ADR-0002 §3).

- Cost: `litellm.completion_cost()` on each response. A manual or `pricing_ref` price
  (ADR-0002 §2, ADR-0004 "Pricing precedence") overrides LiteLLM's own model-string
  lookup via `custom_cost_per_token`, so cost reflects the price the profile actually
  used for tiering, not whatever LiteLLM would have guessed from `entry.litellm` alone.
- Reasoning: pass `reasoning_effort` only to models whose profile has cap:reasoning.
- The proxy backend (`litellm-proxy`) is a later, optional variant.
"""

import os

import litellm
from litellm.exceptions import ModelNotMappedError
from litellm.types.utils import CostPerToken
from litellm.utils import get_valid_models

from agent_synedrion.agent.backends.base import Backend, BackendMessage, BackendReply
from agent_synedrion.agent.profile import ModelProfile
from agent_synedrion.common.schemas import Usage
from agent_synedrion.config import ModelEntry

# Effort presets (ADR-0003) are deferred to V2; this fixed value is the V1 stand-in
# for every model with cap:reasoning until effort becomes user-configurable.
_DEFAULT_REASONING_EFFORT = "medium"

# Without a timeout, a misconfigured or unreachable model hangs the caller indefinitely
# (observed via `doctor`, whose whole purpose is a fast per-model check). The agent host
# passes `limits.subtask_timeout_s` instead.
_DEFAULT_TIMEOUT_S = 60.0

# LiteLLM retries failed calls with backoff by default; one retry already multiplies the
# worst-case wait by roughly `timeout`. Fixed at 1 for V1 (not yet user-configurable):
# enough to ride out one transient hiccup without compounding into a multi-minute hang.
_DEFAULT_NUM_RETRIES = 1


class MissingKeyError(RuntimeError):
    """The env var named by `key_env` isn't set. Names the variable, never a value."""


class LiteLLMBackend(Backend):
    """Calls one configured model through the LiteLLM SDK."""

    def __init__(
        self,
        *,
        model: str,
        key_env: str | None,
        supports_reasoning: bool,
        timeout: float = _DEFAULT_TIMEOUT_S,
        num_retries: int = _DEFAULT_NUM_RETRIES,
        custom_cost_per_token: CostPerToken | None = None,
        has_price: bool = True,
    ) -> None:
        self._model = model
        self._key_env = key_env
        self._supports_reasoning = supports_reasoning
        self._timeout = timeout
        self._num_retries = num_retries
        self._custom_cost_per_token = custom_cost_per_token
        self._has_price = has_price

    def _api_key(self) -> str | None:
        """The configured key. None, when no `key_env` is configured, lets LiteLLM look for
        the provider's usual variable. A missing key must not do that: the call would be paid
        with a key the user didn't choose.
        """
        if self._key_env is None:
            return None
        api_key = os.environ.get(self._key_env)
        if not api_key:
            raise MissingKeyError(
                f"{self._key_env} is not set. Add it to .env, then restart `serve`."
            )
        return api_key

    async def complete(self, *, role: str, messages: list[BackendMessage]) -> BackendReply:
        api_key = self._api_key()
        reasoning_kwargs = (
            {"reasoning_effort": _DEFAULT_REASONING_EFFORT} if self._supports_reasoning else {}
        )

        response = await litellm.acompletion(
            model=self._model,
            messages=[{"role": message.role, "content": message.content} for message in messages],
            api_key=api_key,
            timeout=self._timeout,
            num_retries=self._num_retries,
            **reasoning_kwargs,
        )

        output_text = response.choices[0].message.content or ""
        usage = response.usage
        details = usage.completion_tokens_details
        reasoning_tokens = getattr(details, "reasoning_tokens", None) or 0
        cached_tokens = getattr(usage.prompt_tokens_details, "cached_tokens", None) or 0

        try:
            cost_usd: float | None = litellm.completion_cost(
                completion_response=response,
                custom_cost_per_token=self._custom_cost_per_token,
            )
        except ModelNotMappedError:
            cost_usd = None  # unknown cost stays unknown, never coerced to 0 (AGENTS.md §7)
        # LiteLLM reports 0 for a model it has no price for. More than 0 is a real cost: some
        # models are priced in another way than per token.
        if cost_usd == 0 and not self._has_price:
            cost_usd = None

        return BackendReply(
            output_text=output_text,
            usage=Usage(
                prompt_tokens=usage.prompt_tokens,
                cached_tokens=cached_tokens,
                completion_tokens=usage.completion_tokens,
                reasoning_tokens=reasoning_tokens,
            ),
            cost_usd=cost_usd,
            model=response.model,
        )


def api_models(provider: str, key: str) -> list[str]:
    """The models this key can use, as the provider itself lists them; if it has no list, those
    LiteLLM knows. LiteLLM logs a failure and returns none. The names are ready for
    `ModelEntry.litellm`.
    """
    names = get_valid_models(
        check_provider_endpoint=True, custom_llm_provider=provider, api_key=key
    )
    return sorted({f"{provider}/{name.removeprefix(f'{provider}/')}" for name in names})


def build_backend(
    entry: ModelEntry,
    profile: ModelProfile,
    *,
    timeout: float = _DEFAULT_TIMEOUT_S,
    num_retries: int = _DEFAULT_NUM_RETRIES,
) -> LiteLLMBackend:
    """The `LiteLLMBackend` for one configured model, using its derived capabilities."""
    custom_cost_per_token: CostPerToken | None = None
    if profile.price is not None and profile.pricing_source != "litellm":
        custom_cost_per_token = CostPerToken(
            input_cost_per_token=profile.price.input_per_mtok / 1_000_000,
            output_cost_per_token=profile.price.output_per_mtok / 1_000_000,
        )
    return LiteLLMBackend(
        model=entry.litellm,
        key_env=entry.key_env,
        supports_reasoning="cap:reasoning" in profile.capability_labels,
        timeout=timeout,
        num_retries=num_retries,
        custom_cost_per_token=custom_cost_per_token,
        has_price=profile.price is not None,
    )
