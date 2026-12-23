"""`codex_exec` backend: OpenAI's own `codex exec` as a `Backend` (ADR-0007, M4.2).

The official, unmodified `codex` binary, without tools, so that a model can't reach any file of
the user's (AGENTS.md §7). Codex itself still puts the user's own `~/.codex/AGENTS.md` in front of
the question, and has no switch for that. The user signs in to Codex themselves; this project never
reads, copies or parses its credential files.

Cost: Codex reports tokens only, so the cost is what the same tokens would have cost through the
API: an "equivalent cost, not an actual bill" (ADR-0007 §3).
"""

import asyncio
import json
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import litellm

from agent_synedrion.agent.backends.base import Backend, BackendMessage, BackendReply
from agent_synedrion.agent.backends.cli_process import (
    DEFAULT_TIMEOUT_S,
    inherited_env,
    run_cli,
    split_messages,
)
from agent_synedrion.agent.profile import ModelProfile
from agent_synedrion.common.schemas import Usage
from agent_synedrion.config import ModelEntry
from agent_synedrion.pricing import cost_of_tokens

# There is no single switch. Current models reach most tools through `code_mode_host`; the
# others are for older models, and for what comes with the user's ChatGPT account (`apps`).
_NO_TOOLS = (
    "--no-subagents",
    "--web-search=disabled",
    "--disable=code_mode_host",
    "--disable=shell_tool",
    "--disable=view_image",
    "--disable=apps",
    "--disable=plugins",
    "--disable=hooks",
    "--config=skills.include_instructions=false",  # a list of what it could do with tools
)

# For any tool that is left, now or in a later Codex: nothing of the user's can be read.
# `--sandbox read-only` is not enough, it lets a model read every file the user can.
_NO_FILES = (
    '--config=default_permissions="nothing"',
    '--config=permissions.nothing.filesystem={":minimal"="read"}',
    '--config=approval_policy="never"',
)

# Leaving out config.toml also drops the user's choice about analytics, so it is off for all.
_NO_TRACES = (
    "--ephemeral",
    "--ignore-user-config",
    "--ignore-rules",
    "--config=analytics.enabled=false",
)

# Where Codex keeps the login. Its default, but the user's config.toml can name another place, and
# only `codex login status` reads that file: it could find one login and `codex exec` another.
_LOGIN_PLACE = '--config=cli_auth_credentials_store="file"'


class CodexExecError(Exception):
    """`codex` failed, timed out, or gave no answer."""


def _events(stdout: bytes) -> Iterator[dict[str, Any]]:
    """What `codex exec --json` printed: one JSON object per line."""
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            yield event


def _failure_reason(stdout: bytes, stderr: bytes) -> str:
    """Why `codex` failed. It says so in an event, or on stderr if it didn't even start."""
    for event in _events(stdout):
        if event.get("type") == "turn.failed":
            return str((event.get("error") or {}).get("message"))
    return stderr.decode(errors="replace").strip() or "it gave no reason"


class CodexExecBackend(Backend):
    """Runs one `codex exec` process per call, without tools, with a concurrency cap."""

    def __init__(
        self, entry: ModelEntry, profile: ModelProfile, *, timeout: float = DEFAULT_TIMEOUT_S
    ) -> None:
        self._model = entry.litellm
        self._price = profile.price
        # The name LiteLLM knows the price by, unless the user wrote down the price itself.
        self._listed_as = {"litellm": entry.litellm, "pricing_ref": entry.pricing_ref}.get(
            profile.pricing_source or ""
        )
        self._timeout = timeout
        self._semaphore = asyncio.Semaphore(entry.max_concurrent)

    async def complete(self, *, role: str, messages: list[BackendMessage]) -> BackendReply:
        system_prompt, user_prompt = split_messages(messages)
        async with self._semaphore:
            try:
                async with asyncio.timeout(self._timeout):
                    stdout = await self._run(system_prompt=system_prompt, user_prompt=user_prompt)
            except TimeoutError:
                raise CodexExecError(f"codex did not respond within {self._timeout}s") from None

        answer: str | None = None
        used: dict[str, int] | None = None  # None: Codex never said that it was done
        for event in _events(stdout):
            item = event.get("item") or {}
            if event.get("type") == "item.completed" and item.get("type") == "agent_message":
                answer = item.get("text")  # the last one: those before it are progress reports
            elif event.get("type") == "turn.completed":
                used = event.get("usage") or {}
        if not answer or used is None:
            raise CodexExecError("codex ended without an answer")

        return BackendReply(
            output_text=answer,
            usage=Usage(
                prompt_tokens=used.get("input_tokens", 0),
                completion_tokens=used.get("output_tokens", 0),
                reasoning_tokens=used.get("reasoning_output_tokens", 0),
            ),
            cost_usd=self._equivalent_cost(used),
            billed=False,
        )

    async def _run(self, *, system_prompt: str, user_prompt: str) -> bytes:
        """One `codex exec` process, start to finish. Returns its stdout."""
        env = inherited_env("CODEX_HOME")
        with tempfile.TemporaryDirectory() as scratch_dir:
            await self._require_chatgpt_login(cwd=scratch_dir, env=env)

            # Replaces Codex's own prompt, which is about working on code with tools. Codex
            # doesn't start with an empty one.
            instructions = Path(scratch_dir) / "instructions.md"
            instructions.write_text(system_prompt.strip() or "Answer the user.", encoding="utf-8")
            command = [
                "codex",
                "exec",
                "--json",
                *_NO_TOOLS,
                *_NO_FILES,
                *_NO_TRACES,
                _LOGIN_PLACE,
                "--skip-git-repo-check",
                f"--model={self._model}",
                # Its value is TOML, where a quoted string is written like in JSON.
                f"--config=model_instructions_file={json.dumps(str(instructions))}",
            ]
            result = await run_cli(command, stdin=user_prompt, cwd=scratch_dir, env=env)
        if result.returncode != 0:
            reason = _failure_reason(result.stdout, result.stderr)
            raise CodexExecError(f"codex exited {result.returncode}: {reason}")
        return result.stdout

    async def _require_chatgpt_login(self, *, cwd: str, env: dict[str, str]) -> None:
        """Codex can also be signed in with an API key, and then every call is a bill. What it
        says isn't shown: it can contain a part of that key.
        """
        status = await run_cli(["codex", "login", "status", _LOGIN_PLACE], cwd=cwd, env=env)
        if b"Logged in using ChatGPT" not in status.stdout + status.stderr:
            raise CodexExecError(
                "Codex isn't signed in with a ChatGPT account, or keeps the login in the system's "
                "keyring, which isn't supported. Run `codex login`. To pay with an API key "
                "instead, use `litellm: openai/<model-id>` without `backend`."
            )

    def _equivalent_cost(self, used: dict[str, int]) -> float | None:
        prompt, completion = used.get("input_tokens"), used.get("output_tokens")
        if prompt is None or completion is None:
            return None  # unknown stays unknown, never 0 (AGENTS.md §3)
        if self._listed_as is not None:
            return sum(
                litellm.cost_per_token(
                    model=self._listed_as,
                    prompt_tokens=prompt,
                    completion_tokens=completion,
                    cache_read_input_tokens=used.get("cached_input_tokens", 0),
                )
            )
        if self._price is None:
            return None
        return cost_of_tokens(self._price, prompt=prompt, completion=completion)
