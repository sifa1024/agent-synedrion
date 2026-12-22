"""Pydantic models for agent_synedrion data that crosses the A2A boundary.

V1 shapes:

- Subtask: id, title, instructions, requires (labels), depends_on (subtask ids).
  Produced by the planner role; always validated before anything runs.
- Plan: list[Subtask] + short rationale. Rejected if it exceeds `limits.max_subtasks`.
- SubtaskResult: subtask id, agent id, output text, status.
- Usage: prompt / completion / reasoning tokens.
- Price: list price per 1M tokens, carried on an Agent Card. No Price means unknown.
- CallCost / CostReport: what each call of one answer cost. `None` means unknown and must stay
  unknown; never coerce to 0.
- Assignment: slot (role + index) -> agent id, plus the score breakdown (ADR-0004 §6, step 5).

Planner output is untrusted model output: parse it into these models or reject it.
"""

from pydantic import BaseModel, ConfigDict, Field


class Usage(BaseModel):
    """Token usage for one backend call (ADR-0002 §5)."""

    prompt_tokens: int
    completion_tokens: int
    reasoning_tokens: int = 0


class Price(BaseModel):
    """A model's list price in USD per 1M tokens (ADR-0004)."""

    model_config = ConfigDict(extra="forbid")

    input_per_mtok: float = Field(ge=0, allow_inf_nan=False)
    output_per_mtok: float = Field(ge=0, allow_inf_nan=False)

    @property
    def blended_per_mtok(self) -> float:
        """One number to compare models by, weighted 3 input : 1 output (ADR-0004 §2)."""
        return (3 * self.input_per_mtok + self.output_per_mtok) / 4


class CallCost(BaseModel):
    """What one call to one agent cost."""

    agent_id: str
    role: str
    usage: Usage | None
    cost_usd: float | None
    billed: bool = True  # False: an equivalent API cost, paid by a subscription (ADR-0007 §3)
    model: str | None = None  # the model that answered; None if the agent didn't say
    instead_of: str | None = None  # the configured model, if another one answered


class CostReport(BaseModel):
    """What one answer cost, call by call."""

    calls: list[CallCost]
    total_usd: float | None  # None as soon as one call's cost is unknown
    known_usd: float  # the part that is known, so it can be shown


class Assignment(BaseModel):
    """Which agent fills one slot, and why (ADR-0004 §6 step 5)."""

    slot_id: str
    role: str
    agent_id: str
    pinned: bool
    score: float
    terms: dict[str, float]
