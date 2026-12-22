"""Pydantic models for agent_synedrion data that crosses the A2A boundary.

V1 shapes:

- Subtask: id, title, instructions, requires (labels), depends_on (subtask ids).
  Produced by the planner role; always validated before anything runs.
- Plan: list[Subtask] + short rationale. Rejected if it exceeds `limits.max_subtasks`.
- SubtaskResult: subtask id, agent id, output text, status.
- Usage: prompt / completion / reasoning tokens.
- Price: list price per 1M tokens, carried on an Agent Card. No Price means unknown.
- CostReport: cost_usd per call. `None` means unknown and must stay unknown; never coerce to 0.
- Assignment: slot (role + index) -> agent id, plus the score breakdown (ADR-0004 §6, step 5).

Planner output is untrusted model output: parse it into these models or reject it.
"""

from pydantic import BaseModel, Field


class Usage(BaseModel):
    """Token usage for one backend call (ADR-0002 §5)."""

    prompt_tokens: int
    completion_tokens: int
    reasoning_tokens: int = 0


class Price(BaseModel):
    """A model's list price in USD per 1M tokens (ADR-0004, 2026-12-22 amendment)."""

    input_per_mtok: float = Field(ge=0, allow_inf_nan=False)
    output_per_mtok: float = Field(ge=0, allow_inf_nan=False)
