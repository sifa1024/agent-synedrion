# ADR-0005: Single mode and auto-escalate

- **Status:** Accepted
- **Date:** 2026-12-21
- **Related:** ADR-0001, ADR-0004
- **V1 scope:** §1 (single mode), which is also the eval baseline. Deferred to V1.1: §2
  (auto-escalate).

## Context

Three pieces of evidence, found after ADR-0001 was written, change how this project
should talk about its own value:

- **MAST** (arXiv 2503.13657) catalogs 14 recurring multi-agent failure modes across
  three groups (specification, inter-agent misalignment, verification) — adding agents
  adds new ways to fail, not just new capability.
- **Kim et al., *Nature Machine Intelligence* 8 (2026)** find that a single agent's own
  capability is the best predictor of whether multi-agent coordination helps at all;
  above a capability threshold, adding more agents rarely helps further.
- **Tran & Kiela (arXiv 2604.02460)** show that under an *equal total token budget*, a
  single strong agent matches or beats multi-agent setups except when one agent's
  context gets too long or gets corrupted — exactly the case multi-agent setups exist to
  avoid.

Put together: routing a question to the single strongest model available cannot be
reliably beaten by routing it through this system instead. This project's real value is
not "better answers than one model" — it is **cost** (cheap models handle easy
subtasks), **cross-provider verification**, **context isolation** (a corrupted or
overlong context in one slot doesn't poison the others), and **vendor independence**
(BYOK across providers, ADR-0002). Any claim that delegate mode is *better* than a
single strong model needs the eval baseline this ADR adds (V1.1, see roadmap) to back
it up — it is not assumed.

## Decision

### 1. Single mode (V1)

Add `single` as a mode alongside `delegate` (ADR-0001 §1 modes list): one worker slot,
no planner, no synthesizer. The question goes to one agent and its answer is the
answer. This is the same code path delegate mode uses with one slot, not a separate
implementation — it doubles as the eval baseline each future "does this help" claim
must be measured against.

The user picks `single` or `delegate` via a config default (`leader.default_mode` in
`config/agent_synedrion.yaml`) and a CLI flag that overrides it per question.

### 2. Auto-escalate (V1.1)

Start every question in `single` mode. The single agent's answer carries a structured
`{escalate: bool, reason: str}` alongside the answer text. If `escalate` is true, the
leader switches to `delegate` mode and hands the single-mode answer to the planner as
context (not discarded — it is a head start, not wasted tokens).

Self-assessment of "do I need help" is known to be unreliable, so: the user can always
force a mode regardless of what the agent reports, and the prompt asking for the
`escalate` judgment and the threshold for acting on it are tuned using the eval harness
(V1.1), not guessed.

`config/modes/single.yaml` (the mode's slot declaration, ADR-0001 §5) is a future M4
artifact — not created by this ADR.

## Alternatives considered

| Option | Why not |
|---|---|
| Default to `delegate` always, no `single` mode | Contradicts the evidence above; makes every question pay multi-agent overhead even when a single model would do. |
| Auto-escalate from V1 (skip the plain `single` mode) | Needs the eval harness (V1.1) to tune reliably; shipping it blind in V1 risks flip-flopping on noisy self-assessment. |
| Let the user hand-pick slots per question instead of a mode | More control, much more friction for the common case; modes remain the default unit (ADR-0001). |

## Consequences

- ✅ The project's value claim (cost, verification, isolation, independence — not
  "smarter answers") is now explicit and falsifiable against the eval baseline.
- ✅ `single` mode gives a cheap, fast path for questions that don't need a team, and
  doubles as the baseline every other mode is measured against.
- ⚠️ Auto-escalate adds a second model judgment (and its own failure mode) on top of the
  original question; it is deferred until the eval harness can tune it.
- ⚠️ Until the eval harness ships (V1.1), "delegate mode produces better answers" remains
  an unverified claim and should not be advertised as fact.

## Open questions

- Should `escalate` also fire mid-run in delegate mode (a worker reporting "the plan
  didn't cover this") in addition to the single-mode entry point? Left for when
  auto-escalate is actually implemented.

## Amendment (2026-12-22)

Single mode is implemented (M3.5), with two details §1 left open:

- **Its one slot uses a new role, `answerer`, not `worker`.** The worker prompt says
  "complete only the subtask below", which is wrong for a whole question and would make
  single mode an unfairly weak baseline.
- **`leader.default_mode` is `single` until delegate mode exists (M4).** The per-question
  CLI flag arrives with M4 too, when there is a second mode to choose.
