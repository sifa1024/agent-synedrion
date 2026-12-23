# ADR-0003: Effort presets

- **Status:** Deferred to V2, except the budget cap
- **Date:** 2026-12-15
- **Related:** ADR-0002, ADR-0004
- **V1 scope:** only the budget cap from §4 and the "during" enforcement from §5, using one fixed cap from `config/agent_synedrion.yaml` (`limits.budget_cap_usd`). No effort levels, no pre-run estimate.

## Context

A multi-agent answer has many cost and quality knobs: how many agents, how many rounds, which models, how much reasoning, how deep the research goes. Users should not tune these one by one for every question. They need one control that says how hard the team should try.

## Decision

### 1. One user-facing knob

`effort ∈ {low, medium, high, max}`, chosen per question in the UI. Default: `medium`.

### 2. Effort is a named preset, not code

Each level maps to a preset in `config/effort.yaml`, which users may edit. Effort is independent of mode: any mode can run at any effort. Each mode reads the knobs it uses and ignores the rest.

| Knob | low | medium | high | max |
|---|---|---|---|---|
| `team_size` (agents in the team) | 2 | 3 | 4 | mode maximum |
| `rounds` (debate) | 1 | 2 | 3 | mode maximum |
| `preferred_tiers` (ADR-0004) | fast, local | any | standard, frontier | frontier first |
| `cost_weight` λ (ADR-0004) | high | medium | low | 0 |
| `reasoning_effort` | off | low | medium | high |
| `max_output_tokens` per turn | small | medium | large | provider maximum |
| STORM `perspectives` / `turns` | 2 / 2 | 3 / 3 | 5 / 4 | mode maximum |
| `budget_cap_usd` per question | 0.05 | 0.25 | 1.00 | user-set (see §4) |
| `timeout` | 1 min | 3 min | 10 min | 30 min |

These numbers are starting points to tune from real usage, not commitments.

`preferred_tiers` is a preference, not a filter. If the user has no model in the preferred tiers (for example, one model classified `standard` at `low` effort), assignment uses the nearest tier and the UI says so.

### 3. Reasoning goes through LiteLLM

LiteLLM normalises a single `reasoning_effort` parameter and maps it to each provider's native thinking budget. `off` means the parameter is not sent. Models without reasoning support never receive it.

### 4. MAX means "cost does not pick the models", not "no limits"

At `max`, cost plays no part in choosing models (λ = 0) and every quality knob is at its maximum. Safety limits still apply:

- **Round and team caps** per mode, so debates always end.
- **A wall-clock timeout.**
- **A budget cap set by the user.** It can be set to `unlimited`, but only through an explicit setting, never by default.

These limits exist to stop runaway loops and prompt-injection-driven spending, not to save money.

### 5. Estimate before running; enforce while running

- **Before:** the leader estimates cost as the sum, over planned turns, of expected tokens × the assigned model's price. Version 1 uses fixed token guesses per role; later versions use moving averages of real usage per mode and role. At `high` and `max`, or whenever the estimate passes a threshold, the UI shows the estimate and asks for confirmation.
- **During:** the leader adds up the actual `cost_usd` that agents report (ADR-0002). When the next turn would exceed the cap, it launches no more turns, asks the synthesizer to conclude with what it has, and marks the answer *budget-limited*.

### 6. Effort is recorded

The chosen level, the resolved preset values and the actual cost are stored in task metadata. The UI can then show "answered at HIGH · $0.38", and presets can be tuned from history.

## Alternatives considered

| Option | Why not |
|---|---|
| Expose every knob in the UI | Too many decisions per question. Kept in `effort.yaml` for power users. |
| Automatic effort selection | Useful later (a router could *suggest* a level), but surprising when it raises cost. Not in the MVP. |
| MAX with no limits at all | A loop or an injected instruction could spend without bound. |

## Consequences

- ✅ One understandable control with a predictable cost envelope per level.
- ✅ Presets are data, so tuning needs no code change.
- ⚠️ One table may not suit every mode; per-mode overrides in `effort.yaml` are allowed.
- ⚠️ Early estimates will be rough until there is usage history.

## Amendment (2026-12-22)

How the V1 limits work when a cost is unknown or not known in advance (M3.5).

- **The cap is checked against money already spent.** V1 has no pre-run estimate (§5), so
  "the next turn would exceed the cap" means: known spend has reached
  `limits.budget_cap_usd`. The last call launched can overshoot by its own cost.
- **An unknown cost cannot count towards the cap**, and is never treated as 0. So there is
  a second, independent limit: `limits.max_calls_per_question`. It applies to every call,
  whatever the backend, which also covers the max-CLI-calls limit in ADR-0007 §3.
- **A call that fails or times out counts as one call with unknown cost**: it may have
  been paid for.
- **Modes cannot bypass this.** They reach agents only through `leader/run.py`'s
  `QuestionRun`, which checks both limits before every call.

## Amendment (2026-12-22, after code review)

**One deadline covers the whole call.** The leader stopped waiting after its timeout, but the
agent did not know that: LiteLLM's retry and calls queued behind `claude_print` still ran, and
were paid for, with nobody to read the answer.

- Each request carries `agent_synedrion.deadline`: when the leader stops waiting, for this
  call or for the whole question, whichever comes first. The agent stops everything then,
  retries and queued calls included. It is a point in time rather than a number of seconds,
  so that time spent on the way to the agent counts too; both run on one machine and share
  its clock. External agents may ignore it.
- `limits.subtask_timeout_s` includes the time a call waits for its turn in the leader.
- A call that is interrupted because the question ran out of time is in the cost report with
  an unknown cost, like any other call that timed out. It used to be missing, so the question
  was reported to cost $0. The total is shown as "$0.0020 + unknown".

## Amendment (2026-12-22, M4)

**Part of the budget is kept for merging.** With one cap for everything, workers could use it
up, and their paid results could not be merged any more.

- Workers start only while known spend is below `limits.worker_budget_share` (0.7) of
  `limits.budget_cap_usd`, and one call of `limits.max_calls_per_question` is kept back too.
- Merging is checked against the full cap. If that is reached as well, no model is called: the
  user gets every result in full, unmerged, marked as budget-limited.
- A worker that has to wait for its turn is checked when the turn comes. Workers that start
  together can still overshoot together: none of their costs is known yet.

**A call's time starts when its turn comes** (replaces "`limits.subtask_timeout_s` includes
the time a call waits for its turn"). `claude_print` runs one call at a time, so five workers
on it had 120 seconds together, and the last ones timed out without having started.
`limits.question_timeout_s` still covers waiting, so nothing can wait forever. How many calls
a model runs at once can be set in `models.yaml` (`max_concurrent`); 1 stays the default for
`claude_print` (ADR-0007 §3).

## Amendment (2026-12-22, M4, budget)

**The default cap is $1.00** (was $0.25). By a rough estimate, three hard subtasks on a $4/$20
model plus merging cost about $0.41: the old cap stopped a normal question before its results
could be merged.

**The user can set it for one question**: `chat --budget 3`, sent as `agent_synedrion.budget_usd`.
The leader puts it through the same check as the value in the settings (more than 0, finite), so
it can't switch the cap off. A value that fails the check fails the question.

**Only money counts towards the cap.** Calls that the user's own subscription pays for don't
(ADR-0007 amendment of the same date). They are still in the cost report, and still limited by
`max_calls_per_question`, `max_subtasks` and the timeouts. Every call to an external agent
counts, also if it says "not billed": otherwise that claim would get it around the cap.

## Amendment (2026-12-22, M4, the budget is the user's choice)

**There is no default budget cap** (replaces the $1.00 above, and "never by default" in §4). It
is the user's money, and no single number suits every question. `limits.budget_cap_usd` sets one
for every question, `chat --budget` for one.

Without it a question still ends: at most `max_calls_per_question` calls, `max_subtasks`
subtasks, 120 seconds per call and 600 per question. That is what stops a runaway loop or an
injected instruction, the reason §4 gives for having limits. Every answer still shows its cost.

`chat --budget` can only set an amount. It can't switch off a cap that is in the settings.

## Amendment (2026-12-22, M4, asking before it costs money)

**A subscription is never replaced by something that costs money without asking.** There is no
default budget cap, and an agent that fails is replaced (ADR-0001 amendment). Together, a used-up
subscription could turn into a bill the user only sees afterwards.

- If an agent that costs nothing fails, and the next best one may cost money, the user is asked
  first. Yes counts for the rest of the conversation. After a no, nobody who may cost money is
  picked for the rest of that question; a local model or another subscription still can be.
- **What costs nothing:** a model with a price of 0, and one with the label
  `billing:subscription`, which `claude_print` gets by itself. Fable doesn't, because some plans
  pay for it with credits. An unknown price may cost money, and so may every external agent.
- Going from one paid agent to another isn't asked about, and neither is the normal choice of
  agents at the start: the user added those to be used.
- The leader asks with A2A's `input-required` state, which ADR-0006 §3 plans for unclear
  questions as well. The reply is a message for the same task, and the work done so far is kept.
- Without somebody to ask (`chat "..."` in a script) the answer is no.
- Waiting for the reply counts towards `limits.question_timeout_s`.

## Amendment (2026-12-23, after code review of M4.1 and M4.2)

**A no is about who takes over, not about who is already there.** An agent that may cost money and
was chosen at the start keeps its place after a no. Example: the user chose a paid main agent, and a
worker's subscription is used up. The main agent still writes the answer; without it, the work that
is already done and paid for would be lost.

## Amendment (2026-12-24, M4.3, more time)

**600 seconds per call and 1800 per question** (replaces 120 and 600 above). Measured on hard
questions: one Opus answer took 200 seconds, GPT up to 209, a worker up to 318. Such calls were cut
off, and paid for all the same. What stops a runaway loop is mostly `max_calls_per_question`, which
stays at 20.

**If time runs out while an answer is being checked, the user gets that answer** (ADR-0009 §6), not
only the message that time ran out.
