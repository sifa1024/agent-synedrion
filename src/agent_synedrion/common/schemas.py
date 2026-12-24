"""Pydantic models for agent_synedrion data that crosses the A2A boundary.

V1 shapes:

- Plan / Subtask: the work the main agent hands out; always validated before anything runs.
- Usage: prompt / completion / reasoning tokens.
- Price: list price per 1M tokens, carried on an Agent Card. No Price means unknown.
- CallCost / CostReport: what each call of one answer cost. `None` means unknown and must stay
  unknown; never coerce to 0.
- Assignment: slot (role + index) -> agent id, plus the score breakdown (ADR-0004 §6, step 5).

A plan is untrusted model output: parse it into these models or reject it.
"""

from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field


def _easy_or_hard(value: Any) -> str:
    return "easy" if value == "easy" else "hard"


def _text_or_none(value: Any) -> str | None:
    return value if isinstance(value, str) else None


class Subtask(BaseModel):
    """One part of a question, for one agent. Anything but a clear `easy` is hard: a strong
    model on an easy part costs a little more, a weak one on a hard part spoils the answer.
    `role` is what the main agent wrote, which may be no role at all (ADR-0001, M4.1).
    """

    title: str = Field(min_length=1)
    role: Annotated[str | None, BeforeValidator(_text_or_none)] = None
    instructions: str = Field(min_length=1)
    difficulty: Annotated[Literal["easy", "hard"], BeforeValidator(_easy_or_hard)] = "hard"
    requires: list[str] = []


class Plan(BaseModel):
    """The work the main agent hands out (ADR-0005, M4 amendments)."""

    subtasks: list[Subtask] = Field(min_length=1)


class Fault(BaseModel):
    """What is wrong with the result of one subtask, named by its number."""

    subtask: int
    problem: str = Field(min_length=1)


class Revision(BaseModel):
    """What the main agent sends back after its review of the results (ADR-0006, M4.7)."""

    revise: list[Fault] = Field(min_length=1)


class Usage(BaseModel):
    """What one backend call used (ADR-0002 §5)."""

    prompt_tokens: int
    cached_tokens: int = 0  # the part of `prompt_tokens` read from the provider's cache (ADR-0007)
    completion_tokens: int
    reasoning_tokens: int = 0
    web_searches: int = 0  # ADR-0011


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
    """What one call to one agent cost, and how it went. `stopped`: nobody waited for the end."""

    agent_id: str
    role: str
    usage: Usage | None
    cost_usd: float | None
    billed: bool = True  # False: an equivalent API cost, paid by a subscription (ADR-0007 §3)
    model: str | None = None  # the model that answered; None if the agent didn't say
    instead_of: str | None = None  # the configured model, if another one answered
    seconds: float = 0
    outcome: Literal["done", "failed", "stopped"] = "stopped"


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
