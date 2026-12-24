"""The leader's A2A client pool (M3).

- a successful send maps the agent's usage/cost onto `ClientReply` correctly.
- a cost that isn't a usable amount (negative, not finite, not a number) is unknown.
- all text of all artifacts is the answer, in order. Without any text the call failed, and what
  it cost is still known.
- an external agent can't say which model it is: nobody could check that.
- an external agent that reports tokens but no cost gets one from the price the user named,
  marked as not billed. Without tokens, or without that price, it stays unknown.
- only our own agents' calls can be left out of the budget: anybody can say "not billed".
- broken usage data means the usage is unknown; the answer and its cost are kept.
- the HTTP client has no timeout of its own: its default would cut off any answer that
  takes more than 5 seconds.
- a send to an unregistered or unavailable agent returns `succeeded=False`, never raises.
- more concurrent sends than the per-agent cap queue rather than all firing at once.
"""

import asyncio
from typing import Any, Literal

import httpx
import litellm
import pytest
from external_agent import AnswersWith
from starlette.applications import Starlette
from starlette.routing import Mount

from agent_synedrion.a2a.server import build_a2a_app
from agent_synedrion.agent.backends.base import Backend, BackendMessage, BackendReply
from agent_synedrion.agent.backends.fake import FakeBackend
from agent_synedrion.agent.card import build_agent_card
from agent_synedrion.agent.host import build_host_app
from agent_synedrion.agent.profile import build_profiles
from agent_synedrion.common.metadata import COST_BILLED, COST_USD, MODEL, USAGE
from agent_synedrion.common.schemas import Price, Usage
from agent_synedrion.config import ModelEntry
from agent_synedrion.leader.client_pool import ClientPool, ClientReply
from agent_synedrion.leader.registry import Registry, RegistryEntry

TOKEN = "internal-test-token"  # noqa: S105 -- not a real secret, test fixture only
AGENT_ID = "frontier-model"
PRICE = Price(input_per_mtok=2, output_per_mtok=10)
USED = {"prompt_tokens": 1000, "completion_tokens": 500}


@pytest.fixture(autouse=True)
def _fake_model_info(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_get_model_info(model: str, **_: object) -> dict[str, object]:
        return {
            "input_cost_per_token": 10e-6,
            "output_cost_per_token": 30e-6,
            "litellm_provider": "acme",
        }

    monkeypatch.setattr(litellm, "get_model_info", fake_get_model_info)


def _card() -> object:
    entry = ModelEntry(id=AGENT_ID, litellm="acme/frontier")
    profile = build_profiles([entry])[0]
    return build_agent_card(profile, base_url=f"http://127.0.0.1/agents/{AGENT_ID}/")


def _registry(
    card: object,
    *,
    available: bool = True,
    trust: Literal["internal", "external"] = "internal",
    price: Price | None = None,
) -> Registry:
    return Registry(
        [
            RegistryEntry(
                id=AGENT_ID,
                base_url=f"http://127.0.0.1/agents/{AGENT_ID}/",
                trust=trust,
                named_model="acme/named-by-the-user" if trust == "external" else None,
                named_price=price,
                available=available,
                unavailable_reason=None if available else "simulated unavailable",
                card=card if available else None,
            )
        ]
    )


def _pool(
    card: object,
    *,
    transport: httpx.ASGITransport,
    trust: Literal["internal", "external"] = "internal",
    price: Price | None = None,
) -> ClientPool:
    registry = _registry(card, trust=trust, price=price)
    return ClientPool(registry, internal_token=TOKEN, transport=transport)


async def test_successful_send_maps_usage_and_cost() -> None:
    card = _card()
    app = build_host_app(
        {AGENT_ID: (card, FakeBackend(replies_by_role={"worker": "42 is the answer"}))}, token=TOKEN
    )
    transport = httpx.ASGITransport(app=app)
    pool = _pool(card, transport=transport)

    reply = await pool.send(
        AGENT_ID,
        context_id="c",
        role="worker",
        role_prompt="Complete the subtask.",
        text="?",
        timeout=5.0,
    )

    assert reply.succeeded
    assert reply.output_text == "42 is the answer"
    assert reply.usage == Usage(prompt_tokens=10, completion_tokens=10)
    assert reply.cost_usd == 0.000123


@pytest.mark.parametrize("reported", [-1.0, float("nan"), float("inf"), "0.1", True])
async def test_unusable_reported_cost_is_unknown(reported: Any) -> None:
    card = _card()
    app = build_host_app({AGENT_ID: (card, FakeBackend(cost_usd=reported))}, token=TOKEN)
    pool = _pool(card, transport=httpx.ASGITransport(app=app))

    reply = await pool.send(
        AGENT_ID, context_id="c", role="worker", role_prompt="p", text="?", timeout=5.0
    )

    assert reply.cost_usd is None


async def test_http_client_does_not_cut_off_slow_answers() -> None:
    card = _card()
    app = build_host_app({AGENT_ID: (card, FakeBackend())}, token=TOKEN)
    seen: list[dict[str, float | None]] = []

    class _RecordingTransport(httpx.ASGITransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            seen.append(request.extensions["timeout"])
            return await super().handle_async_request(request)

    pool = _pool(card, transport=_RecordingTransport(app=app))
    await pool.send(AGENT_ID, context_id="c", role="worker", role_prompt="p", text="?", timeout=5.0)

    assert {timeout["read"] for timeout in seen} == {None}


async def test_send_to_unregistered_agent_fails_without_raising() -> None:
    card = _card()
    app = build_host_app({AGENT_ID: (card, FakeBackend())}, token=TOKEN)
    transport = httpx.ASGITransport(app=app)
    pool = _pool(card, transport=transport)

    reply = await pool.send(
        "no-such-agent", context_id="c", role="worker", role_prompt="p", text="?", timeout=5.0
    )

    assert not reply.succeeded
    assert reply.error is not None


async def test_send_to_unavailable_agent_fails_without_raising() -> None:
    card = _card()
    app = build_host_app({AGENT_ID: (card, FakeBackend())}, token=TOKEN)
    transport = httpx.ASGITransport(app=app)
    registry = _registry(card, available=False)
    pool = ClientPool(registry, internal_token=TOKEN, transport=transport)

    reply = await pool.send(
        AGENT_ID, context_id="c", role="worker", role_prompt="p", text="?", timeout=5.0
    )

    assert not reply.succeeded
    assert reply.error is not None


class _ConcurrencyTrackingBackend(Backend):
    """Records the high-water mark of concurrent `complete()` calls in flight."""

    def __init__(self) -> None:
        self.current = 0
        self.high_water_mark = 0

    async def complete(self, *, role: str, messages: list[BackendMessage]) -> BackendReply:
        self.current += 1
        self.high_water_mark = max(self.high_water_mark, self.current)
        await asyncio.sleep(0.05)
        self.current -= 1
        usage = Usage(prompt_tokens=1, completion_tokens=1)
        return BackendReply(output_text="ok", usage=usage, cost_usd=0.0)


async def test_concurrent_sends_are_capped_per_agent() -> None:
    card = _card()
    backend = _ConcurrencyTrackingBackend()
    app = build_host_app({AGENT_ID: (card, backend)}, token=TOKEN)
    transport = httpx.ASGITransport(app=app)
    pool = _pool(card, transport=transport)

    await asyncio.gather(
        *(
            pool.send(
                AGENT_ID, context_id="c", role="worker", role_prompt="p", text="?", timeout=5.0
            )
            for _ in range(5)
        )
    )

    assert backend.high_water_mark <= 2


async def _reply_from(
    agent: AnswersWith,
    trust: Literal["internal", "external"] = "internal",
    price: Price | None = None,
) -> ClientReply:
    card = _card()
    app = Starlette(routes=[Mount(f"/agents/{AGENT_ID}", app=build_a2a_app(card, agent))])
    pool = _pool(card, transport=httpx.ASGITransport(app=app), trust=trust, price=price)
    return await pool.send(
        AGENT_ID, context_id="c", role="worker", role_prompt="p", text="?", timeout=5.0
    )


@pytest.mark.parametrize(
    ("artifacts", "answer"),
    [
        ([(["one ", "piece"], {})], "one piece"),
        ([(["first"], {}), (["sec", "ond"], {}), (["third"], {})], "first\n\nsecond\n\nthird"),
        ([([""], {}), (["only this"], {})], "only this"),
    ],
    ids=["parts", "artifacts", "one-is-empty"],
)
async def test_all_text_of_all_artifacts_is_the_answer(
    artifacts: list[tuple[list[str], dict[str, Any]]], answer: str
) -> None:
    reply = await _reply_from(AnswersWith(*artifacts))

    assert (reply.succeeded, reply.output_text) == (True, answer)


@pytest.mark.parametrize(
    ("artifacts", "cost"),
    [([], None), ([([" \n"], {USAGE: USED, COST_USD: 0.002})], 0.002)],
    ids=["no-artifact", "blank"],
)
async def test_no_text_is_a_failure_with_its_cost(
    artifacts: list[tuple[list[str], dict[str, Any]]], cost: float | None
) -> None:
    reply = await _reply_from(AnswersWith(*artifacts))

    assert not reply.succeeded
    assert reply.error == f"{AGENT_ID}: finished without an answer"
    assert reply.cost_usd == cost


@pytest.mark.parametrize(
    "usage",
    [
        "a lot",
        ["a", "b"],
        {},
        {"prompt_tokens": 1},
        {"prompt_tokens": "many", "completion_tokens": 1},
        {"prompt_tokens": -5, "completion_tokens": 1},
        {"prompt_tokens": 5, "completion_tokens": 1, "web_searches": -1},
        {"prompt_tokens": 1.5, "completion_tokens": 1},
    ],
)
async def test_broken_usage_data_does_not_lose_the_answer(usage: object) -> None:
    reply = await _reply_from(AnswersWith((["the answer"], {USAGE: usage, COST_USD: 0.002})))

    assert (reply.succeeded, reply.output_text) == (True, "the answer")
    assert reply.usage is None
    assert reply.cost_usd == 0.002


@pytest.mark.parametrize(
    ("trust", "reported", "model"),
    [
        ("internal", "acme/frontier", "acme/frontier"),
        ("internal", 7, None),
        ("external", "claude-opus-5-6", "acme/named-by-the-user"),
    ],
)
async def test_only_our_own_agents_say_which_model_answered(
    trust: Literal["internal", "external"], reported: object, model: str | None
) -> None:
    reply = await _reply_from(AnswersWith((["the answer"], {MODEL: reported})), trust)

    assert (reply.output_text, reply.model) == ("the answer", model)


@pytest.mark.parametrize(
    ("price", "metadata", "expected"),
    [
        (PRICE, {USAGE: USED}, (0.007, False)),
        (PRICE, {USAGE: USED, COST_USD: 0.5}, (0.5, True)),
        (PRICE, {}, (None, False)),
        (None, {USAGE: USED}, (None, True)),
    ],
    ids=["from-tokens", "reported", "no-tokens", "no-price"],
)
async def test_cost_of_an_external_agent(
    price: Price | None, metadata: dict[str, Any], expected: tuple[float | None, bool]
) -> None:
    reply = await _reply_from(AnswersWith((["ok"], metadata)), trust="external", price=price)

    assert reply.succeeded, reply.error
    assert (reply.cost_usd, reply.billed) == expected
    assert reply.counts_towards_cap


@pytest.mark.parametrize(("trust", "counts"), [("internal", False), ("external", True)])
async def test_only_our_own_agents_can_be_left_out_of_the_budget(
    trust: Literal["internal", "external"], counts: bool
) -> None:
    """An external agent could say "not billed" to get around the cap."""
    says = {COST_USD: 5, COST_BILLED: False}
    reply = await _reply_from(AnswersWith((["ok"], says)), trust)

    assert (reply.cost_usd, reply.counts_towards_cap) == (5, counts)
