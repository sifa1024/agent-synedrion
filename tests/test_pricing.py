"""Why a model is unclassified, and pricing precedence (ADR-0002 §2, ADR-0004, M2 addendum).

- an unmapped model records `price_reason` and up to 3 close-match `price_suggestions`.
- a model with no provider prefix is reported as `missing_provider_prefix`, not `not_mapped`.
- a model LiteLLM maps but has no price for is `mapped_without_price`.
- any other lookup failure is `lookup_error`, never silently "unclassified".
- price precedence is manual `pricing` > `pricing_ref` > the `litellm` lookup, and
  `pricing_source` records which one won; it also feeds `LiteLLMBackend`'s own cost call
  (not just tiering).
- `tier: local` prices a model at 0, below an explicit price but above the lookup, all the
  way to the backend's own cost (ADR-0004, 2026-12-22 amendment).
- a tier depends on how far a model's price is from the most expensive one's, never on how
  many models there are; a model with its own `tier:` doesn't affect the others.
- a model is local because it is an Ollama model or the user says so, never because its price
  is 0 or missing: LiteLLM reports a missing price as 0.
- the price map is pinned before LiteLLM is imported, whichever of our modules comes first.
- `build_profiles` never lets LiteLLM print its "Provider List" banner to the console.

Monkeypatches `litellm.get_model_info`/`get_llm_provider`: no network call, no key needed.
"""

import subprocess
import sys
from types import SimpleNamespace
from typing import Any

import litellm
import pytest
from litellm.exceptions import ModelNotMappedError

from agent_synedrion.agent.backends.base import BackendMessage
from agent_synedrion.agent.backends.litellm_sdk import build_backend
from agent_synedrion.agent.profile import build_profiles
from agent_synedrion.common.schemas import Price
from agent_synedrion.config import ModelEntry

_REF_INFO = {
    "input_cost_per_token": 5e-6,
    "output_cost_per_token": 15e-6,
    "litellm_provider": "acme",
}


def _fake_get_model_info(known: dict[str, dict[str, object]]) -> Any:
    def fake(model: str, **_: object) -> dict[str, object]:
        if model in known:
            return known[model]
        raise ModelNotMappedError(f"not mapped: {model}")

    return fake


def test_not_mapped_reason_and_suggestions(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(litellm, "get_model_info", _fake_get_model_info({}))

    entry = ModelEntry(id="x", litellm="openai/totally-fake-model-xyz")
    profile = build_profiles([entry])[0]

    assert profile.price_reason == "not_mapped"
    assert profile.pricing_source is None
    assert profile.price is None


def test_missing_provider_prefix_reason_and_suggestions(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(litellm, "get_model_info", _fake_get_model_info({}))

    entry = ModelEntry(id="x", litellm="gemini-4-Neon")
    profile = build_profiles([entry])[0]

    assert profile.price_reason == "missing_provider_prefix"
    assert len(profile.price_suggestions) <= 3
    assert all(isinstance(s, str) for s in profile.price_suggestions)


def test_mapped_without_price_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        litellm,
        "get_model_info",
        _fake_get_model_info({"acme/no-price": {"litellm_provider": "acme"}}),
    )

    entry = ModelEntry(id="x", litellm="acme/no-price")
    profile = build_profiles([entry])[0]

    assert profile.price_reason == "mapped_without_price"


def test_lookup_error_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    def raise_unexpected(model: str, **_: object) -> dict[str, object]:
        raise RuntimeError("simulated price-map failure")

    monkeypatch.setattr(litellm, "get_model_info", raise_unexpected)

    entry = ModelEntry(id="x", litellm="acme/anything")
    profile = build_profiles([entry])[0]

    assert profile.price_reason == "lookup_error"


def test_manual_pricing_wins_over_litellm_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        litellm,
        "get_model_info",
        _fake_get_model_info({"acme/anything": {**_REF_INFO, "input_cost_per_token": 1e-6}}),
    )

    entry = ModelEntry(
        id="x",
        litellm="acme/anything",
        pricing=Price(input_per_mtok=1, output_per_mtok=2),
    )
    profile = build_profiles([entry])[0]

    assert profile.pricing_source == "manual"
    assert profile.price == Price(input_per_mtok=1, output_per_mtok=2)
    assert profile.price_reason is None


def test_pricing_ref_used_when_no_manual_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        litellm, "get_model_info", _fake_get_model_info({"acme/ref-model": _REF_INFO})
    )

    entry = ModelEntry(id="x", litellm="cli-label-not-in-litellm", pricing_ref="acme/ref-model")
    profile = build_profiles([entry])[0]

    assert profile.pricing_source == "pricing_ref"
    assert profile.price == Price(input_per_mtok=5.0, output_per_mtok=15.0)
    assert profile.price_reason is None


def test_litellm_lookup_used_when_no_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        litellm, "get_model_info", _fake_get_model_info({"acme/anything": _REF_INFO})
    )

    entry = ModelEntry(id="x", litellm="acme/anything")
    profile = build_profiles([entry])[0]

    assert profile.pricing_source == "litellm"
    assert profile.price == Price(input_per_mtok=5.0, output_per_mtok=15.0)


def test_declared_local_model_is_free(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(litellm, "get_model_info", _fake_get_model_info({}))

    entry = ModelEntry(id="x", litellm="lm_studio/not-in-the-map", tier="local")
    profile = build_profiles([entry])[0]

    assert profile.price == Price(input_per_mtok=0, output_per_mtok=0)
    assert profile.pricing_source == "local"
    assert profile.price_reason is None
    assert profile.tier_label == "tier:local"


def test_undeclared_local_server_stays_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(litellm, "get_model_info", _fake_get_model_info({}))

    profile = build_profiles([ModelEntry(id="x", litellm="lm_studio/not-in-the-map")])[0]

    assert profile.price is None
    assert profile.tier_label == "tier:unclassified"


def test_declared_local_beats_a_hosted_price_but_not_an_explicit_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(litellm, "get_model_info", _fake_get_model_info({"acme/open": _REF_INFO}))
    explicit = Price(input_per_mtok=1, output_per_mtok=2)

    [plain, priced] = build_profiles(
        [
            ModelEntry(id="plain", litellm="acme/open", tier="local"),
            ModelEntry(id="priced", litellm="acme/open", tier="local", pricing=explicit),
        ]
    )

    assert plain.price == Price(input_per_mtok=0, output_per_mtok=0)
    assert priced.price == Price(input_per_mtok=1, output_per_mtok=2)


async def test_declared_local_model_reports_zero_cost_per_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Uses LiteLLM's real `completion_cost`: the 0 has to survive its own lookup."""
    monkeypatch.setattr(litellm, "get_model_info", _fake_get_model_info({}))

    async def fake_acompletion(**_: Any) -> litellm.ModelResponse:
        return litellm.ModelResponse(
            model="not-in-the-map",
            choices=[{"message": {"role": "assistant", "content": "ok"}, "index": 0}],
            usage={"prompt_tokens": 1000, "completion_tokens": 500, "total_tokens": 1500},
        )

    monkeypatch.setattr(litellm, "acompletion", fake_acompletion)
    entry = ModelEntry(id="x", litellm="lm_studio/not-in-the-map", tier="local")
    backend = build_backend(entry, build_profiles([entry])[0])

    reply = await backend.complete(
        role="worker", messages=[BackendMessage(role="user", content="?")]
    )

    assert reply.cost_usd == 0


def _priced(model_id: str, blended: float, *, tier: str | None = None) -> ModelEntry:
    price = Price(input_per_mtok=blended, output_per_mtok=blended)
    return ModelEntry(id=model_id, litellm="acme/x", pricing=price, tier=tier)


@pytest.mark.parametrize(
    ("prices", "expected"),
    [
        ([4], ["frontier"]),
        ([4, 4], ["frontier", "frontier"]),
        ([10, 8], ["frontier", "frontier"]),
        ([10, 4], ["frontier", "standard"]),
        ([10, 0.2], ["frontier", "fast"]),
        ([0.2, 4, 10], ["fast", "standard", "frontier"]),
        ([10, 10, 10, 0.2], ["frontier", "frontier", "frontier", "fast"]),
    ],
)
def test_tier_follows_the_price_gap_not_the_number_of_models(
    monkeypatch: pytest.MonkeyPatch, prices: list[float], expected: list[str]
) -> None:
    monkeypatch.setattr(litellm, "get_model_info", _fake_get_model_info({}))

    profiles = build_profiles([_priced(f"m{i}", price) for i, price in enumerate(prices)])

    assert [profile.tier_label for profile in profiles] == [f"tier:{tier}" for tier in expected]


def test_model_with_its_own_tier_does_not_affect_the_others(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(litellm, "get_model_info", _fake_get_model_info({}))

    profiles = build_profiles(
        [_priced("very-expensive", 67.5, tier="standard"), _priced("a", 10), _priced("b", 4)]
    )

    assert [profile.tier_label for profile in profiles] == [
        "tier:standard",
        "tier:frontier",
        "tier:standard",
    ]


def test_claude_print_entry_tiers_via_pricing_ref(monkeypatch: pytest.MonkeyPatch) -> None:
    """A claude_print entry's `litellm:` string (e.g. "sonnet") isn't a LiteLLM id; its
    tier/price for display come from `pricing_ref` (ADR-0007 §2), same mechanism as any
    other entry -- no claude_print-specific code needed in profile.py.
    """
    monkeypatch.setattr(
        litellm, "get_model_info", _fake_get_model_info({"anthropic/claude-sonnet-5-5": _REF_INFO})
    )

    entry = ModelEntry(
        id="claude-worker",
        litellm="sonnet",
        backend="claude_print",
        pricing_ref="anthropic/claude-sonnet-5-5",
    )
    profile = build_profiles([entry])[0]

    assert profile.pricing_source == "pricing_ref"
    assert profile.price == Price(input_per_mtok=5.0, output_per_mtok=15.0)
    assert profile.provider == "acme"  # from pricing_ref's lookup, not "sonnet"
    assert "cap:tools" not in profile.labels()


async def test_manual_pricing_feeds_backend_cost_not_just_tier(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Manual pricing must reach `LiteLLMBackend.complete()`'s cost call too, not just tiering."""
    monkeypatch.setattr(litellm, "get_model_info", _fake_get_model_info({}))

    captured: dict[str, Any] = {}

    async def fake_acompletion(**_: Any) -> SimpleNamespace:
        usage = SimpleNamespace(
            prompt_tokens=10,
            prompt_tokens_details=None,
            completion_tokens=4,
            completion_tokens_details=None,
        )
        message = SimpleNamespace(content="ok")
        return SimpleNamespace(choices=[SimpleNamespace(message=message)], usage=usage, model="any")

    def fake_completion_cost(**kwargs: Any) -> float:
        captured.update(kwargs)
        return 0.0

    monkeypatch.setattr(litellm, "acompletion", fake_acompletion)
    monkeypatch.setattr(litellm, "completion_cost", fake_completion_cost)

    entry = ModelEntry(
        id="x",
        litellm="acme/anything",
        pricing=Price(input_per_mtok=10, output_per_mtok=20),
    )
    profile = build_profiles([entry])[0]
    backend = build_backend(entry, profile)

    await backend.complete(role="worker", messages=[BackendMessage(role="user", content="?")])

    assert captured["custom_cost_per_token"] == {
        "input_cost_per_token": 10e-6,
        "output_cost_per_token": 20e-6,
    }


def test_build_profiles_never_prints_provider_list_banner(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(litellm, "get_model_info", _fake_get_model_info({}))

    build_profiles([ModelEntry(id="x", litellm="gemini-4-Neon")])

    assert "Provider List" not in capsys.readouterr().out


def test_user_labels_replace_the_derived_tier_and_provider() -> None:
    [profile] = build_profiles(
        [
            ModelEntry(
                id="mine",
                litellm="acme/x",
                pricing=Price(input_per_mtok=10, output_per_mtok=30),
                labels_add=["tier:fast", "provider:zeta", "role:critic"],
            )
        ]
    )

    labels = [label for label in profile.labels() if not label.startswith("cap:")]
    assert labels == ["provider:zeta", "role:critic", "tier:fast"]


@pytest.mark.parametrize(
    "module",
    [
        "agent_synedrion.agent.__main__",
        "agent_synedrion.agent.backends.factory",
        "agent_synedrion.agent.backends.litellm_sdk",
        "agent_synedrion.agent.profile",
    ],
)
def test_price_map_is_pinned_before_litellm_is_imported(module: str) -> None:
    code = f"""
import os, sys
class StopAtLiteLLM:
    def find_spec(self, name, *_):
        if name == "litellm":
            print(os.environ.get("LITELLM_LOCAL_MODEL_COST_MAP"), flush=True)
            os._exit(0)
sys.meta_path.insert(0, StopAtLiteLLM())
import {module}
"""
    environment = {"LITELLM_LOCAL_MODEL_COST_MAP": "False"}  # ours wins over the shell's
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-c", code], env=environment, capture_output=True, text=True, check=True
    )
    assert result.stdout == "True\n"


def _listed(monkeypatch: pytest.MonkeyPatch, **costs: float) -> None:
    """Puts heroku/listed into LiteLLM's own price map, so its real lookup finds it."""
    monkeypatch.setitem(
        litellm.model_cost, "heroku/listed", {"litellm_provider": "heroku", "mode": "chat", **costs}
    )


async def _cost_of_one_call(monkeypatch: pytest.MonkeyPatch, entry: ModelEntry) -> float | None:
    """What a call to `entry` is reported to cost, with LiteLLM's real `completion_cost`."""

    async def fake_acompletion(**_: Any) -> litellm.ModelResponse:
        return litellm.ModelResponse(
            model=entry.litellm,
            choices=[{"message": {"role": "assistant", "content": "ok"}, "index": 0}],
            usage={"prompt_tokens": 1000, "completion_tokens": 500, "total_tokens": 1500},
        )

    monkeypatch.setattr(litellm, "acompletion", fake_acompletion)
    backend = build_backend(entry, build_profiles([entry])[0])
    reply = await backend.complete(role="r", messages=[BackendMessage(role="user", content="?")])
    return reply.cost_usd


async def test_model_listed_without_a_price_is_unknown_not_free(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _listed(monkeypatch)
    entry = ModelEntry(id="x", litellm="heroku/listed")

    [profile] = build_profiles([entry])

    assert profile.price is None
    assert profile.price_reason == "mapped_without_price"
    assert profile.tier_label == "tier:unclassified"
    assert await _cost_of_one_call(monkeypatch, entry) is None


async def test_price_of_zero_does_not_make_a_hosted_model_local(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _listed(monkeypatch, input_cost_per_token=0, output_cost_per_token=0)
    free = Price(input_per_mtok=0, output_per_mtok=0)
    listed = ModelEntry(id="listed", litellm="heroku/listed")
    manual = ModelEntry(id="manual", litellm="acme/x", pricing=free)

    profiles = build_profiles([listed, manual])

    assert [profile.price for profile in profiles] == [free, free]
    assert [profile.tier_label for profile in profiles] == ["tier:fast", "tier:fast"]
    assert await _cost_of_one_call(monkeypatch, listed) == 0


@pytest.mark.parametrize("provider", ["ollama", "ollama_chat"])
def test_ollama_model_is_local_even_if_litellm_does_not_know_it(
    monkeypatch: pytest.MonkeyPatch, provider: str
) -> None:
    monkeypatch.setattr(litellm, "get_model_info", _fake_get_model_info({}))

    [profile] = build_profiles([ModelEntry(id="x", litellm=f"{provider}/my-own-model")])

    assert profile.price == Price(input_per_mtok=0, output_per_mtok=0)
    assert profile.tier_label == "tier:local"
