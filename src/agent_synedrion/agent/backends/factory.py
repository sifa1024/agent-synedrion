"""Picks the `Backend` implementation for one `ModelEntry` (ADR-0007 §1).

One dispatch point so a caller never has to know which backend a `ModelEntry.backend`
value maps to -- used by `doctor` today, and by the real `agent-synedrion serve` (M5)
once it exists, so the mapping lives in exactly one place either way.
"""

from agent_synedrion.agent.backends.base import Backend
from agent_synedrion.agent.backends.claude_print import build_backend as build_claude_print
from agent_synedrion.agent.backends.litellm_sdk import build_backend as build_litellm
from agent_synedrion.agent.profile import ModelProfile
from agent_synedrion.common.settings import ModelEntry


def build_backend_for_entry(
    entry: ModelEntry,
    profile: ModelProfile,
    *,
    timeout: float | None = None,
    num_retries: int | None = None,
) -> Backend:
    """Builds `entry`'s configured backend.

    `timeout` applies to either backend. `num_retries` is `litellm_sdk`-specific (LiteLLM's
    own retry-with-backoff, ADR-0002); it's ignored for a `claude_print` entry, which has
    no retry logic of its own to apply it to.
    """
    if entry.backend == "claude_print":
        if timeout is None:
            return build_claude_print(entry, profile)
        return build_claude_print(entry, profile, timeout=timeout)

    if timeout is not None and num_retries is not None:
        return build_litellm(entry, profile, timeout=timeout, num_retries=num_retries)
    if timeout is not None:
        return build_litellm(entry, profile, timeout=timeout)
    if num_retries is not None:
        return build_litellm(entry, profile, num_retries=num_retries)
    return build_litellm(entry, profile)
