"""`claude_print` backend: Claude Code's own `claude -p` as a `Backend` (ADR-0007 §1, §3).

The official, unmodified `claude` binary, run with every tool and MCP server turned off,
from a fresh, empty temporary directory (AGENTS.md §7). The user signs in to Claude Code
themselves; this project never reads, copies or parses its credential files.

Cost: `claude -p --output-format json` reports its own `total_cost_usd`, computed at
Anthropic's list price even though the calls use the subscription. That figure is used
directly as `cost_usd` -- an "equivalent cost, not an actual bill" (ADR-0007 §3), not
recomputed from `pricing_ref` the way `litellm_sdk.py` does for a manual/`pricing_ref`
price. `pricing_ref` still matters for this entry's *tier* (ADR-0004 §2), since
`claude --model sonnet` isn't itself a LiteLLM-resolvable id.
"""

import asyncio
import json
import os
import tempfile
from collections.abc import Sequence

from agent_synedrion.agent.backends.base import Backend, BackendMessage, BackendReply
from agent_synedrion.common.schemas import Usage

# Startup (loading Claude Code itself) plus inference can take longer than a direct API
# call; generous relative to litellm_sdk.py's 60s default. The agent host passes
# `limits.subtask_timeout_s` instead.
_DEFAULT_TIMEOUT_S = 120.0

# ADR-0007 §3: a subscription CLI is a shared, rate-limited resource in a way a paid API
# key usually isn't -- cap how many `claude` processes this backend runs at once.
_DEFAULT_MAX_CONCURRENT = 1

# `--restricted` alone is not enough: it leaves WebSearch, Write, Skill and others on offer,
# and still loads MCP servers. `--tools ""` and `--strict-mcp-config` remove both.
_SANDBOX_FLAGS = ("--restricted", "--strict-mcp-config", "--tools", "")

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

    async def _run(self, *, system_prompt: str, user_prompt: str) -> bytes:
        """One `claude -p` process, start to finish. Returns its stdout."""
        env = {name: os.environ[name] for name in _INHERITED_ENV if name in os.environ}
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
                env=env,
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

        return BackendReply(
            output_text=data.get("result", ""),
            usage=Usage(
                prompt_tokens=prompt_tokens,
                completion_tokens=usage.get("output_tokens", 0),
                reasoning_tokens=reasoning_tokens,
            ),
            cost_usd=data.get("total_cost_usd"),
            billed=False,
        )
