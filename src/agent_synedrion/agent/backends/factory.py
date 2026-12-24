"""Picks the `Backend` implementation for one `ModelEntry` (ADR-0007 §1).

One dispatch point so a caller never has to know which backend a `ModelEntry.backend`
value maps to -- used by `doctor` and by the agent host.
"""

from agent_synedrion.agent.backends.base import Backend
from agent_synedrion.agent.backends.claude_print import ClaudePrintBackend
from agent_synedrion.agent.backends.codex_exec import CodexExecBackend
from agent_synedrion.agent.backends.litellm_sdk import build_backend as build_litellm
from agent_synedrion.agent.profile import ModelProfile
from agent_synedrion.config import ModelEntry


def build_backend_for_entry(
    entry: ModelEntry,
    profile: ModelProfile,
    *,
    timeout: float,
    num_retries: int | None = None,
) -> Backend:
    """Builds `entry`'s configured backend.

    `timeout` applies to every backend. `num_retries` is `litellm_sdk`-specific (LiteLLM's
    own retry-with-backoff, ADR-0002); it's ignored for a provider's CLI, which has no retry
    logic of ours to apply it to.
    """
    if entry.backend == "claude_print":
        return ClaudePrintBackend(
            model=entry.litellm,
            timeout=timeout,
            max_concurrent=entry.max_concurrent,
            web_search="web-search" in entry.tools,
        )
    if entry.backend == "codex_exec":
        return CodexExecBackend(entry, profile, timeout=timeout)
    if num_retries is None:
        return build_litellm(entry, profile, timeout=timeout)
    return build_litellm(entry, profile, timeout=timeout, num_retries=num_retries)
