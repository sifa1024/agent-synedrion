"""`claude_print` backend: Claude Code's own `claude -p` as a `Backend` (ADR-0007 §1, §3).

The official, unmodified `claude` binary, run with every tool and MCP server turned off,
from a fresh, empty temporary directory (AGENTS.md §7). The user signs in to Claude Code
themselves; this project never reads, copies or parses its credential files.

Cost: `claude -p --output-format json` reports its own `total_cost_usd`, computed at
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
from agent_synedrion.common.schemas import Usage

# Startup (loading Claude Code itself) plus inference can take longer than a direct API
# call; generous relative to litellm_sdk.py's 60s default. The agent host passes
# `limits.subtask_timeout_s` instead.
_DEFAULT_TIMEOUT_S = 120.0

# `--restricted` alone is not enough: it leaves WebSearch, Write, Skill and others on offer,
# and still loads MCP servers. `--tools ""` and `--strict-mcp-config` remove both.
_SANDBOX_FLAGS = ("--restricted", "--strict-mcp-config", "--tools", "")

# Without this, Claude Code answers with another model when the account can't use the
# configured one. An error says what is wrong; another model would have another tier and price.
_NO_MODEL_SWITCH = {"CLAUDE_CODE_DISABLE_MODEL_ACCESS_FALLBACK": "1"}

# Some plans pay for this model family with usage credits, which is real money, and `claude -p`
# spends them without asking. `claude` doesn't report how a call was paid.
_MAY_BE_BILLED = "fable"

# The only variables `claude` inherits. An allowlist, because `.env` puts every provider
# key and the shared bearer token in our environment: `claude` has no use for those, and
# an inherited ANTHROPIC_API_KEY would silently move calls from the subscription to a paid
# key. CLAUDE_CODE_OAUTH_TOKEN is Claude Code's own headless subscription login.
_LOGIN_TOKEN_ENV = "CLAUDE_CODE_OAUTH_TOKEN"  # noqa: S105 -- a variable's name
_INHERITED_ENV = (
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "LANG",
    "LC_ALL",
    "TMPDIR",
    "XDG_CONFIG_HOME",
    "CLAUDE_CONFIG_DIR",
    _LOGIN_TOKEN_ENV,
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "no_proxy",
    "SSL_CERT_FILE",
    "NODE_EXTRA_CA_CERTS",
)


class ClaudePrintError(Exception):
    """`claude -p` failed, timed out, or printed something other than the expected JSON. The
    message is shown to the user, so the one secret `claude` gets from us is taken out of it.
    """

    def __init__(self, message: str) -> None:
        token = os.environ.get(_LOGIN_TOKEN_ENV)
        super().__init__(message.replace(token, "***") if token else message)


def _failure_reason(stdout: bytes, stderr: bytes) -> str:
    """Why `claude` failed. It says so in its JSON output, and usually leaves stderr empty."""
    try:
        reason = json.loads(stdout)["result"]
    except (ValueError, KeyError, TypeError):
        reason = None
    return str(reason or stderr.decode(errors="replace").strip() or "it gave no reason")


def is_alias(model: str) -> bool:
    """Whether `model` is a name like `sonnet`, which means another model after each release."""
    return not model.startswith("claude-")


def may_be_billed(model: str) -> bool:
    return _MAY_BE_BILLED in model


def _answering_model(data: dict[str, Any]) -> str | None:
    """The model that wrote the answer: of those that `claude` used, the one with the most
    output. There is more than one if it switched models along the way.
    """
    try:
        output: dict[str, int] = {
            name: used["outputTokens"] for name, used in data["modelUsage"].items()
        }
        return max(output, key=lambda name: output[name])
    except (AttributeError, KeyError, TypeError, ValueError):  # missing, empty or changed
        return None


def _is_same_model(configured: str, answered: str) -> bool:
    """`claude-haiku-4-5` may be reported with its release date, `claude-haiku-4-5-20251001`."""
    return re.fullmatch(rf"{re.escape(configured)}(-\d{{8}})?", answered) is not None


def _split_messages(messages: Sequence[BackendMessage]) -> tuple[str, str]:
    """(system prompt, user prompt). `claude -p` takes one prompt, so earlier turns become part
    of it: as JSON, so that no text in a turn can pass for the start of another one.
    """
    system_parts = [message.content for message in messages if message.role == "system"]
    *earlier, question = [message for message in messages if message.role != "system"]
    prompt = question.content
    if earlier:
        turns = json.dumps([asdict(turn) for turn in earlier], ensure_ascii=False)
        prompt = (
            f"Our conversation so far, as JSON. You are the assistant in it:\n{turns}\n\n"
            f"My next message:\n{prompt}"
        )
    return "\n".join(system_parts), prompt


class ClaudePrintBackend(Backend):
    """Runs one `claude -p` subprocess per call, sandboxed, with a concurrency cap."""

    def __init__(
        self,
        *,
        model: str,
        timeout: float = _DEFAULT_TIMEOUT_S,
        max_concurrent: int = 1,
    ) -> None:
        self._model = model
        self._timeout = timeout
        self._semaphore = asyncio.Semaphore(max_concurrent)

    async def _run(self, *, system_prompt: str, user_prompt: str) -> bytes:
        """One `claude -p` process, start to finish. Returns its stdout."""
        inherited = {name: os.environ[name] for name in _INHERITED_ENV if name in os.environ}
        with tempfile.TemporaryDirectory() as scratch_dir:
            process = await asyncio.create_subprocess_exec(
                "claude",
                "-p",
                "--output-format",
                "json",
                *_SANDBOX_FLAGS,
                "--no-session-persistence",
                "--model",
                self._model,
                "--system-prompt",
                system_prompt,
                cwd=scratch_dir,
                env={**inherited, **_NO_MODEL_SWITCH},
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                # The prompt goes in on stdin, never as an argument: as an argument, text
                # starting with "-" is parsed as a flag, and long text exceeds the OS limit.
                stdout, stderr = await asyncio.wait_for(
                    process.communicate(user_prompt.encode()), timeout=self._timeout
                )
            except TimeoutError:
                raise ClaudePrintError(
                    f"claude -p did not respond within {self._timeout}s"
                ) from None
            finally:
                # Also reached when the caller is cancelled: without this, `claude` would
                # keep running, and keep using quota, for an answer nobody will read.
                if process.returncode is None:
                    process.kill()
                    await process.wait()

        if process.returncode != 0:
            raise ClaudePrintError(
                f"claude -p exited {process.returncode}: {_failure_reason(stdout, stderr)}"
            )
        return stdout

    async def complete(self, *, role: str, messages: list[BackendMessage]) -> BackendReply:
        system_prompt, user_prompt = _split_messages(messages)
        async with self._semaphore:
            stdout = await self._run(system_prompt=system_prompt, user_prompt=user_prompt)

        try:
            data = json.loads(stdout)
        except json.JSONDecodeError as error:
            raise ClaudePrintError(
                f"claude -p did not print valid JSON: {stdout.decode(errors='replace')!r}"
            ) from error

        if data.get("is_error"):
            raise ClaudePrintError(f"claude -p reported an error: {data.get('result')}")

        usage = data.get("usage") or {}
        prompt_tokens = (
            usage.get("input_tokens", 0)
            + usage.get("cache_creation_input_tokens", 0)
            + usage.get("cache_read_input_tokens", 0)
        )
        reasoning_tokens = (usage.get("output_tokens_details") or {}).get("thinking_tokens", 0)

        model = _answering_model(data)
        as_configured = model is None or is_alias(self._model) or _is_same_model(self._model, model)

        return BackendReply(
            output_text=data.get("result", ""),
            usage=Usage(
                prompt_tokens=prompt_tokens,
                completion_tokens=usage.get("output_tokens", 0),
                reasoning_tokens=reasoning_tokens,
            ),
            cost_usd=data.get("total_cost_usd"),
            billed=may_be_billed(model or self._model),
            model=model,
            instead_of=None if as_configured else self._model,
        )
