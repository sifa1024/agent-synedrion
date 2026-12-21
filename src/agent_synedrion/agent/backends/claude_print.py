"""`claude_print` backend: Claude Code's own `claude -p` as a `Backend` (ADR-0007 §1, §3).

The official, unmodified `claude` binary, run with `--restricted` (removes tools that
run commands or code, confines file tools to the working directory) from a fresh, empty
temporary directory -- never the user's real files, never any tool access (AGENTS.md
§7). The user signs in to Claude Code themselves; this project never reads, copies or
parses its credential files.

Cost: `claude -p --output-format json` reports its own `total_cost_usd`, computed at
Anthropic's list price even when billed against a subscription rather than an API key.
That figure is used directly as `cost_usd` -- an "equivalent cost, not an actual bill"
(ADR-0007 §3), not recomputed from `pricing_ref` the way `litellm_sdk.py` does for a
manual/`pricing_ref` price. `pricing_ref` still matters for this entry's *tier* (ADR-0004
§2), since `claude --model sonnet` isn't itself a LiteLLM-resolvable id.
"""

import asyncio
import json
import tempfile
from collections.abc import Sequence

from agent_synedrion.agent.backends.base import Backend, BackendMessage, BackendReply
from agent_synedrion.agent.profile import ModelProfile
from agent_synedrion.common.schemas import Usage
from agent_synedrion.common.settings import ModelEntry

# Startup (loading Claude Code itself) plus inference can take longer than a direct API
# call; generous relative to litellm_sdk.py's 60s default, not yet user-configurable (a
# leader-level timeout, ADR-0003 §4-§5, arrives with M4).
_DEFAULT_TIMEOUT_S = 120.0

# ADR-0007 §3: a subscription CLI is a shared, rate-limited resource in a way a paid API
# key usually isn't -- cap how many `claude` processes this backend runs at once.
_DEFAULT_MAX_CONCURRENT = 1


class ClaudePrintError(Exception):
    """`claude -p` exited non-zero, or its output wasn't the JSON this backend expects."""


def _split_messages(messages: Sequence[BackendMessage]) -> tuple[str, str]:
    """(system prompt, user prompt) -- agent_synedrion always sends exactly one of each
    (ADR-0001 §1: one role prompt, one question), same as `agent/executor.py` builds them.
    """
    system_parts = [message.content for message in messages if message.role == "system"]
    user_parts = [message.content for message in messages if message.role != "system"]
    return "\n".join(system_parts), "\n".join(user_parts)


class ClaudePrintBackend(Backend):
    """Runs one `claude -p` subprocess per call, sandboxed, with a concurrency cap."""

    def __init__(
        self,
        *,
        model: str,
        timeout: float = _DEFAULT_TIMEOUT_S,
        max_concurrent: int = _DEFAULT_MAX_CONCURRENT,
    ) -> None:
        self._model = model
        self._timeout = timeout
        self._semaphore = asyncio.Semaphore(max_concurrent)

    async def complete(self, *, role: str, messages: list[BackendMessage]) -> BackendReply:
        system_prompt, user_prompt = _split_messages(messages)

        async with self._semaphore:
            with tempfile.TemporaryDirectory() as scratch_dir:
                process = await asyncio.create_subprocess_exec(
                    "claude",
                    "-p",
                    "--output-format",
                    "json",
                    "--restricted",
                    "--no-session-persistence",
                    "--model",
                    self._model,
                    "--system-prompt",
                    system_prompt,
                    user_prompt,
                    cwd=scratch_dir,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                try:
                    stdout, stderr = await asyncio.wait_for(
                        process.communicate(), timeout=self._timeout
                    )
                except TimeoutError:
                    process.kill()
                    await process.wait()
                    raise ClaudePrintError(
                        f"claude -p did not respond within {self._timeout}s"
                    ) from None

        if process.returncode != 0:
            raise ClaudePrintError(
                f"claude -p exited {process.returncode}: {stderr.decode(errors='replace')}"
            )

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

        return BackendReply(
            output_text=data.get("result", ""),
            usage=Usage(
                prompt_tokens=prompt_tokens,
                completion_tokens=usage.get("output_tokens", 0),
                reasoning_tokens=reasoning_tokens,
            ),
            cost_usd=data.get("total_cost_usd"),
        )


def build_backend(
    entry: ModelEntry,
    profile: ModelProfile,
    *,
    timeout: float = _DEFAULT_TIMEOUT_S,
    max_concurrent: int = _DEFAULT_MAX_CONCURRENT,
) -> ClaudePrintBackend:
    """The `ClaudePrintBackend` for one configured `claude_print` model entry.

    `profile` isn't otherwise consulted -- tiering/labels use `profile.pricing_source`
    for display (ADR-0004), but this backend's own cost comes from `claude -p` itself,
    not from a resolved price.
    """
    return ClaudePrintBackend(model=entry.litellm, timeout=timeout, max_concurrent=max_concurrent)
