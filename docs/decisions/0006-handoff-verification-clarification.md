# ADR-0006: Handoff, verification, clarification

- **Status:** Accepted
- **Date:** 2026-12-21
- **Related:** ADR-0001, ADR-0002, ADR-0005
- **V1 scope:** §1 (handoff), as part of M4 delegate mode. Deferred to V1.1: §2
  (verifier), §3 (clarification).

## Context

Delegate mode (ADR-0001) splits a question into subtasks and hands results between
roles. Three gaps surfaced while designing M4 that ADR-0001 didn't settle: how much of
the original question each role actually sees, who checks an answer before it reaches
the user, and what happens when the question itself is too ambiguous to plan against.

## Decision

### 1. Handoff carries the original question (V1, M4)

Every subtask message sent to a worker, and every result handed to the synthesizer,
carries the **original user question verbatim**, labeled and wrapped as untrusted data
(AGENTS.md §7), alongside the subtask itself. A worker never sees only its slice with
no idea what the overall question was.

The synthesizer receives **full worker artifacts**, not summaries — summarizing before
synthesis risks losing the detail the user actually asked for.

To bound cost and context size, add `limits.handoff_max_chars` to
`config/agent_synedrion.yaml`. Above that limit, the leader falls back to a summary plus
quoted excerpts instead of the full artifact, and **records that the fallback
happened** (so a degraded answer is traceable, not silent). Handed-off content, full or
summarized, stays wrapped and source-labeled per AGENTS.md §7 at every hop.

### 2. Verifier slot (V1.1)

A new role, `verifier`, checks a candidate answer **against the original question**, not
against the plan (checking against the plan would just confirm the plan was followed,
not that the question was answered). It returns a structured verdict with reasons, not
a bare pass/fail.

The verifier must run on a different `provider:` label (ADR-0004 §4) than the agent that
produced the answer it's checking. LLM-as-judge is known to be biased, and a model
tends to rate its own provider's output more favorably (self-preference bias);
cross-provider verification doesn't eliminate judge bias but reduces this specific one.

### 3. Clarification (V1.1)

If the leader (acting as planner) judges the question too ambiguous to plan against, it
returns the A2A `input-required` state and asks the user for clarification **before**
planning, rather than guessing and planning anyway. The CLI chat client must handle
`input-required` as a normal turn, not an error.

## Alternatives considered

| Option | Why not |
|---|---|
| Workers see only their subtask, never the original question | Cheaper per call, but workers silently drift from user intent with no way to notice. |
| Synthesizer gets summaries of worker output, not full artifacts | Saves tokens, but the summarization step is itself an uncontrolled point of information loss right before the answer ships. |
| Verifier allowed to share a provider with the producer | Simpler assignment, but gives up the one cheap defense against self-preference bias that cross-provider checking buys. |
| Leader guesses at ambiguous questions instead of asking | Faster, but risks planning and running an expensive multi-agent answer to the wrong question. |

## Consequences

- ✅ Every role keeps sight of what the user actually asked, not just its own slice.
- ✅ A degraded (summarized) handoff is always recorded, never silent.
- ✅ The verifier's cross-provider requirement gives a concrete, checkable mitigation for
  a known LLM-as-judge bias.
- ⚠️ Full-artifact handoff and a dedicated verifier both add tokens and cost over a bare
  delegate run; `handoff_max_chars` and the single-mode baseline (ADR-0005) exist partly
  to keep that honest.
- ⚠️ `input-required` support is a new CLI chat code path that didn't exist before V1.1.

## Open questions

- Should the verifier's verdict be allowed to trigger a retry (send the subtask back to
  a worker) in V1.1, or only surface the verdict to the user? Left for M4/V1.1
  implementation.

## Amendment (2026-12-22, M4)

**Results are never shortened** (replaces `limits.handoff_max_chars` and its summary fallback
in §1). A summary is one more paid call, and cutting text loses exactly what the user may have
asked for. Both would also rarely be needed: five results are some 10,000 tokens, and current
models read 200,000 to 1,000,000.

If merging fails for any reason, such as results too long for the synthesizer, a reached budget
or an unavailable agent, the user gets every result in full, unmerged, with the reason.

**Subtasks don't depend on each other.** An early sketch had `depends_on`, while the planner
prompt asks for subtasks that can be answered on their own. Steps that need each other ("find
the three most used databases, then compare their prices") belong in one subtask, done by one
worker. Dependencies can come back when a real question needs them.

**A failed worker doesn't fail the question.** The synthesizer gets the other results and is
told which part is missing. Only if every worker fails does the question fail.

## Amendment (2026-12-22, M4, the main agent decides)

**Results can be sent back** (answers the open question above for the main agent; the separate
verifier stays in V1.1). The main agent reads every result, in full, and can hand out work once
more before it answers: see ADR-0005, amendment of the same date. What the synthesizer does in
this ADR, the main agent now does.

If it can't answer after that, for any reason, the user still gets every result in full.

**If every worker fails, the main agent still gets to answer** (replaces "Only if every worker
fails does the question fail" above). It is told that there are no results, and can do the work
itself. The user is told which parts had no result, and why.

## Amendment (2026-12-24, M4.3)

**The verifier of §2 is built, earlier than planned: see ADR-0009.** Three things differ from §2 and
from the open question above:

- It should run on another provider than the writer, but it doesn't have to.
- It returns text or `NO PROBLEMS`, no structured verdict.
- What it finds goes back to the main agent, once, which repairs the answer.

Clarification (§3) stays in V1.1.
