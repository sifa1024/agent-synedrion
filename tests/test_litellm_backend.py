"""LiteLLMBackend: real model calls through the LiteLLM SDK (ADR-0002 §3, M2).

- usage and cost from the response map onto `BackendReply` correctly.
- `reasoning_effort` is passed only when the backend was built with supports_reasoning=True.
- an unmapped model's cost stays `None` (AGENTS.md §7: unknown cost is never coerced to 0).
- the configured key's env var name is resolved to its value only at call time; if it isn't
  set, the call fails and names it, instead of using another key the provider might find.
- a manual/`pricing_ref` price (ADR-0004 "Pricing precedence") overrides LiteLLM's own
  cost lookup via `custom_cost_per_token`.

Monkeypatches `litellm.acompletion`/`litellm.completion_cost`: no network call, no key needed.
"""

from types import SimpleNamespace
from typing import Any

import litellm
import pytest
from litellm.exceptions import ModelNotMappedError
from litellm.types.utils import CostPerToken

from agent_synedrion.agent.backends.base import BackendMessage
from agent_synedrion.agent.backends.litellm_sdk import LiteLLMBackend


def _fake_response(
    content: str = "hi", reasoning_tokens: int | None = None, cached_tokens: int | None = None
) -> SimpleNamespace:
    details = SimpleNamespace(reasoning_tokens=reasoning_tokens) if reasoning_tokens else None
    usage = SimpleNamespace(
        prompt_tokens=10,
        prompt_tokens_details=SimpleNamespace(cached_tokens=cached_tokens),
        completion_tokens=4,
        completion_tokens_details=details,
    )
    message = SimpleNamespace(content=content)
    return SimpleNamespace(
        choices=[SimpleNamespace(message=message)], usage=usage, model="frontier-20260101"
    )


async def test_complete_maps_usage_cost_and_key(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    async def fake_acompletion(**kwargs: Any) -> SimpleNamespace:
        captured.update(kwargs)
        return _fake_response("42 is the answer")

    monkeypatch.setattr(litellm, "acompletion", fake_acompletion)
    monkeypatch.setattr(litellm, "completion_cost", lambda **_: 0.0042)
    monkeypatch.setenv("FAKE_KEY", "sk-test")  # noqa: S105 -- not a real secret, test fixture only

    backend = LiteLLMBackend(model="acme/frontier", key_env="FAKE_KEY", supports_reasoning=False)
    reply = await backend.complete(
        role="worker", messages=[BackendMessage(role="user", content="what is the answer?")]
    )

    assert reply.output_text == "42 is the answer"
    assert reply.usage.prompt_tokens == 10
    assert reply.usage.completion_tokens == 4
    assert reply.usage.reasoning_tokens == 0
    assert reply.usage.cached_tokens == 0
    assert reply.cost_usd == 0.0042
    assert captured["model"] == "acme/frontier"
    assert captured["api_key"] == "sk-test"  # noqa: S105 -- asserting the test fixture value
    assert captured["messages"] == [{"role": "user", "content": "what is the answer?"}]
    assert "reasoning_effort" not in captured


async def test_reasoning_effort_only_when_supported(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    async def fake_acompletion(**kwargs: Any) -> SimpleNamespace:
        captured.update(kwargs)
        return _fake_response()

    monkeypatch.setattr(litellm, "acompletion", fake_acompletion)
    monkeypatch.setattr(litellm, "completion_cost", lambda **_: 0.01)

    backend = LiteLLMBackend(model="acme/reasoner", key_env=None, supports_reasoning=True)
    await backend.complete(role="worker", messages=[BackendMessage(role="user", content="?")])

    assert captured["reasoning_effort"] == "medium"
    assert captured["api_key"] is None


async def test_reasoning_and_cached_tokens_reported_when_present(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_acompletion(**kwargs: Any) -> SimpleNamespace:
        return _fake_response("ok", reasoning_tokens=7, cached_tokens=6)

    monkeypatch.setattr(litellm, "acompletion", fake_acompletion)
    monkeypatch.setattr(litellm, "completion_cost", lambda **_: 0.01)

    backend = LiteLLMBackend(model="acme/reasoner", key_env=None, supports_reasoning=True)
    messages = [BackendMessage(role="user", content="?")]
    reply = await backend.complete(role="worker", messages=messages)

    assert reply.usage.reasoning_tokens == 7
    assert reply.usage.cached_tokens == 6


async def test_unmapped_model_cost_stays_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_acompletion(**kwargs: Any) -> SimpleNamespace:
        return _fake_response("ok")

    def raise_not_mapped(**_: Any) -> float:
        raise ModelNotMappedError("not mapped")

    monkeypatch.setattr(litellm, "acompletion", fake_acompletion)
    monkeypatch.setattr(litellm, "completion_cost", raise_not_mapped)

    backend = LiteLLMBackend(model="ollama/made-up-model", key_env=None, supports_reasoning=False)
    messages = [BackendMessage(role="user", content="?")]
    reply = await backend.complete(role="worker", messages=messages)

    assert reply.cost_usd is None


async def test_custom_cost_per_token_reaches_completion_cost(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    async def fake_acompletion(**kwargs: Any) -> SimpleNamespace:
        return _fake_response("ok")

    def fake_completion_cost(**kwargs: Any) -> float:
        captured.update(kwargs)
        return 0.02

    monkeypatch.setattr(litellm, "acompletion", fake_acompletion)
    monkeypatch.setattr(litellm, "completion_cost", fake_completion_cost)

    custom_cost = CostPerToken(input_cost_per_token=10e-6, output_cost_per_token=20e-6)
    backend = LiteLLMBackend(
        model="acme/anything",
        key_env=None,
        supports_reasoning=False,
        custom_cost_per_token=custom_cost,
    )
    messages = [BackendMessage(role="user", content="?")]
    reply = await backend.complete(role="worker", messages=messages)

    assert captured["custom_cost_per_token"] == custom_cost
    assert reply.cost_usd == 0.02


@pytest.mark.parametrize("value", [None, ""])
async def test_missing_key_fails_and_names_the_variable(
    monkeypatch: pytest.MonkeyPatch, value: str | None
) -> None:
    called = False

    async def fake_acompletion(**_: Any) -> SimpleNamespace:
        nonlocal called
        called = True
        return _fake_response()

    monkeypatch.setattr(litellm, "acompletion", fake_acompletion)
    monkeypatch.setattr(litellm, "completion_cost", lambda **_: 0.01)
    monkeypatch.setenv("OPENAI_API_KEY", "another-key")  # LiteLLM would find and use this one
    monkeypatch.delenv("MY_WORK_KEY", raising=False)
    if value is not None:
        monkeypatch.setenv("MY_WORK_KEY", value)

    backend = LiteLLMBackend(model="openai/x", key_env="MY_WORK_KEY", supports_reasoning=False)
    with pytest.raises(RuntimeError, match="MY_WORK_KEY is not set"):
        await backend.complete(role="r", messages=[BackendMessage(role="user", content="?")])
    assert not called
