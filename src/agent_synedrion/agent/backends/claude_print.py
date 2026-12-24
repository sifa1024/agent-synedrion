"""`claude_print` backend: Claude Code's own `claude -p` as a `Backend` (ADR-0007 §1, §3).

The official, unmodified `claude` binary, run without MCP servers and without any tool but the
web search the user can turn on, from a fresh, empty temporary directory (AGENTS.md §7). The user
signs in to Claude Code themselves; this project never reads, copies or parses its credential files.

Cost: `claude -p` reports its own `total_cost_usd`, computed at
Anthropic's list price even though the calls use the subscription. That figure is used
directly as `cost_usd` -- an "equivalent cost, not an actual bill" (ADR-0007 §3), not
recomputed from `pricing_ref` the way `litellm_sdk.py` does for a manual/`pricing_ref`
price. An entry's *tier* (ADR-0004 §2) still needs a price from LiteLLM: a full model name
has one there, an alias like `sonnet`, or a model newer than our LiteLLM, needs `pricing_ref`.
"""

import asyncio
import json
import os
import re
import tempfile
from collections.abc import Sequence
from dataclasses import asdict
from typing import Any

from agent_synedrion.agent.backends.base import Backend, BackendMessage, BackendReply
from agent_synedrion.agent.backends.cli_process import (
    ACCOUNT_TIMEOUT_S,
    DEFAULT_TIMEOUT_S,
    CliError,
    inherited_env,
    json_events,
    run_cli,
    split_messages,
)
from agent_synedrion.common.schemas import Usage

# `--restricted` alone is not enough: it leaves WebSearch, Write, Skill and others on offer,
# and still loads MCP servers. `--tools` and `--strict-mcp-config` remove both.
_SANDBOX_FLAGS = ("--restricted", "--strict-mcp-config")
_NO_TOOLS = ("--tools", "")

# It asks Anthropic's search engine, and opens no page (ADR-0011). Nobody is there to allow a tool,
# so one that isn't allowed from the start is refused.
_WEB_SEARCH = ("--tools", "WebSearch", "--allowedTools", "WebSearch")

# Without this, Claude Code answers with another model when the account can't use the
# configured one. An error says what is wrong; another model would have another tier and price.
_NO_MODEL_SWITCH = {"CLAUDE_CODE_DISABLE_MODEL_ACCESS_FALLBACK": "1"}

# How long Anthropic keeps a conversation for the next call. It must be the same for Claude Code's
# marks and for ours: the API refuses a longer one after a shorter one.
_CACHE_TTL = "1h"
_SAME_CACHE_TTL = {"CLAUDE_CODE_PROMPT_CACHE_TTL": _CACHE_TTL}

_TURNS_AS_JSON = (
    "The conversation comes as JSON, one object per turn, and you are the assistant in it. Answer "
    "the last turn. Write only the text of your answer, without such an object around it."
)

# Some plans pay for this model family with usage credits, which is real money, and `claude -p`
# spends them without asking. `claude` doesn't report how a call was paid.
_MAY_BE_BILLED = "fable"

# Claude Code's own headless subscription login.
_LOGIN_TOKEN_ENV = "CLAUDE_CODE_OAUTH_TOKEN"  # noqa: S105 -- a variable's name
_CLAUDE_ENV = ("CLAUDE_CONFIG_DIR", "NODE_EXTRA_CA_CERTS", _LOGIN_TOKEN_ENV)


# The names Claude Code has for the newest model of each kind.
_KINDS = ("opus", "sonnet", "haiku", "fable")


class ClaudePrintError(CliError):
    """`claude -p` failed, timed out, or printed something other than the expected JSON. The
    message is shown to the user, so the one secret `claude` gets from us is taken out of it.
    """

    def __init__(self, message: str) -> None:
        token = os.environ.get(_LOGIN_TOKEN_ENV)
        super().__init__(message.replace(token, "***") if token else message)


def _failure_reason(stdout: bytes, stderr: bytes) -> str:
    """Why `claude` failed. It says so in its result, and usually leaves stderr empty."""
    reason = _result(stdout).get("result")
    return str(reason or stderr.decode(errors="replace").strip() or "it gave no reason")


def _result(stdout: bytes) -> dict[str, Any]:
    """The event in which `claude` says how it went. Empty if it never did."""
    return next((event for event in json_events(stdout) if event.get("type") == "result"), {})


def _as_blocks(turns: Sequence[BackendMessage]) -> str:
    """The conversation as input for `claude`: one message, with a block per turn. The next call
    starts with the same blocks, and Anthropic reads those up to our mark from its cache. Each is
    JSON, so that no text in a turn can pass for the start of another one.
    """
    blocks: list[dict[str, Any]] = [
        {"type": "text", "text": json.dumps(asdict(turn), ensure_ascii=False)} for turn in turns
    ]
    blocks[-1]["cache_control"] = {"type": "ephemeral", "ttl": _CACHE_TTL}
    return json.dumps({"type": "user", "message": {"role": "user", "content": blocks}})


def is_alias(model: str) -> bool:
    """Whether `model` is a name like `sonnet`, which means another model after each release."""
    return not model.startswith("claude-")


def may_be_billed(model: str) -> bool:
    return _MAY_BE_BILLED in model


def _answering_model(data: dict[str, Any]) -> str | None:
    """The model that wrote the answer. `claude` can use more than one: searches are run by a small
    one of its own. Its `usage` is that of the one that answers. If none fits, it switched models
    along the way, and the one with the most output counts.
    """
    try:
        output: dict[str, int] = {
            name: used["outputTokens"] for name, used in data["modelUsage"].items()
        }
        written = (data.get("usage") or {}).get("output_tokens")
        return max(output, key=lambda name: (output[name] == written, output[name]))
    except (AttributeError, KeyError, TypeError, ValueError):  # missing, empty or changed
        return None


def _web_searches(data: dict[str, Any]) -> int:
    """How often it searched. The equivalent cost that `claude` reports includes them."""
    try:
        return sum(used.get("webSearchRequests", 0) for used in data["modelUsage"].values())
    except (AttributeError, KeyError, TypeError):  # missing or changed
        return 0


def _is_same_model(configured: str, answered: str) -> bool:
    """`claude-haiku-4-5` may be reported with its release date, `claude-haiku-4-5-20251001`."""
    return re.fullmatch(rf"{re.escape(configured)}(-\d{{8}})?", answered) is not None


async def _run_claude(
    prompt: str,
    *flags: str,
    tools: Sequence[str] = _NO_TOOLS,
    timeout: float,  # noqa: ASYNC109
) -> bytes:
    """One `claude -p` process, start to finish. Returns its stdout."""
    command = ["claude", "-p", *flags, *_SANDBOX_FLAGS, *tools, "--no-session-persistence"]
    env = {**inherited_env(*_CLAUDE_ENV), **_NO_MODEL_SWITCH, **_SAME_CACHE_TTL}
    with tempfile.TemporaryDirectory() as scratch_dir:
        try:
            async with asyncio.timeout(timeout):
                result = await run_cli(command, stdin=prompt, cwd=scratch_dir, env=env)
        except TimeoutError:
            raise ClaudePrintError(f"claude -p did not respond within {timeout}s") from None

    if result.returncode != 0:
        raise ClaudePrintError(
            f"claude -p exited {result.returncode}: {_failure_reason(result.stdout, result.stderr)}"
        )
    return result.stdout


async def claude_usage() -> str:
    """How much of the user's plan is used, in Claude Code's own words (ADR-0010). No model is
    asked, so it costs nothing.
    """
    stdout = await _run_claude("/usage", "--output-format", "json", timeout=ACCOUNT_TIMEOUT_S)
    usage = _result(stdout).get("result")
    if not usage:
        raise ClaudePrintError("Claude Code didn't say how much is used")
    return str(usage).partition("\n\nWhat's contributing")[0]  # tips about Claude Code itself


async def claude_models() -> list[str]:
    """The full name of the newest model of each kind (ADR-0010). Costs nothing either."""
    return list(await asyncio.gather(*(_newest(kind) for kind in _KINDS)))


async def _newest(kind: str) -> str:
    """`claude` says which model it is going to use before it does anything."""
    flags = ("--output-format", "stream-json", "--verbose", "--model", kind)
    stdout = await _run_claude("/usage", *flags, timeout=ACCOUNT_TIMEOUT_S)
    for event in json_events(stdout):
        if event.get("subtype") == "init" and "model" in event:
            return str(event["model"])
    raise ClaudePrintError(f"Claude Code didn't say which model `{kind}` is")


class ClaudePrintBackend(Backend):
    """Runs one `claude -p` subprocess per call, sandboxed, with a concurrency cap."""

    def __init__(
        self,
        *,
        model: str,
        timeout: float = DEFAULT_TIMEOUT_S,
        max_concurrent: int = 1,
        web_search: bool = False,
    ) -> None:
        self._model = model
        self._web_search = web_search
        self._timeout = timeout
        self._semaphore = asyncio.Semaphore(max_concurrent)

    async def complete(self, *, role: str, messages: list[BackendMessage]) -> BackendReply:
        system_prompt, turns = split_messages(messages, web_search=self._web_search)
        async with self._semaphore:
            stdout = await _run_claude(
                _as_blocks(turns),
                "--input-format=stream-json",
                "--output-format=stream-json",  # no other goes with that input
                "--verbose",
                "--model",
                self._model,
                "--system-prompt",
                f"{system_prompt}\n\n{_TURNS_AS_JSON}".strip(),
                tools=_WEB_SEARCH if self._web_search else _NO_TOOLS,
                timeout=self._timeout,
            )

        data = _result(stdout)
        if not data:
            raise ClaudePrintError("claude -p ended without a result")
        if data.get("is_error"):
            raise ClaudePrintError(f"claude -p reported an error: {data.get('result')}")

        usage = data.get("usage") or {}
        cached_tokens = usage.get("cache_read_input_tokens", 0)
        prompt_tokens = (
            usage.get("input_tokens", 0)
            + usage.get("cache_creation_input_tokens", 0)
            + cached_tokens
        )
        reasoning_tokens = (usage.get("output_tokens_details") or {}).get("thinking_tokens", 0)

        model = _answering_model(data)
        as_configured = model is None or is_alias(self._model) or _is_same_model(self._model, model)

        return BackendReply(
            output_text=data.get("result", ""),
            usage=Usage(
                prompt_tokens=prompt_tokens,
                cached_tokens=cached_tokens,
                completion_tokens=usage.get("output_tokens", 0),
                reasoning_tokens=reasoning_tokens,
                web_searches=_web_searches(data),
            ),
            cost_usd=data.get("total_cost_usd"),
            billed=may_be_billed(model or self._model),
            model=model,
            instead_of=None if as_configured else self._model,
        )
