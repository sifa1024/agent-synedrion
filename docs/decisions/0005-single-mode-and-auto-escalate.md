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

## Amendment (2026-12-22, M4)

**`leader.default_mode` is `auto`: the user doesn't have to choose a mode per question.** The
planner decides, by how many subtasks it returns:

- **One subtask: that worker's result is the answer.** There is nothing to merge, so no
  synthesizer runs. An easy question then costs less than in single mode, because a cheap model
  answers it (table in ADR-0004's amendment of the same date).
- **Several: the full team.**

`auto` means delegate mode when at least two agents are available, and single mode otherwise.
With one model there is no cheaper one to choose, so a planner would only add its own cost.
`chat --mode single` or `--mode delegate` overrides it for one question.

This is not §2's auto-escalate: no agent judges its own answer. It also answers the objection
to "default to `delegate` always" above. The overhead for a simple question is one short
planner call, not a whole team. Whether answers get *better* is still unproven until the eval
harness exists (V1.1).

**An invalid plan is retried once**, with what was wrong. If the second is invalid too, the
question fails and says so. Nothing from an invalid plan ever runs.

## Amendment (2026-12-22, M4, the main agent decides)

**The main agent decides whether workers are needed at all.** Until now `auto` only counted the
agents: with two or more, every question was planned and then given to at least one worker, so
"what is 1 + 1?" took two calls. Now the main agent gets the question and either

- **answers it itself**: one call, and that is the answer; or
- **hands out work**: it returns subtasks as JSON, and the workers' results come back to it.

**It sees the results before the user does, and can ask for more.** It writes the answer in the
same call in which it reads the results, so checking them costs nothing extra if they are good.
If something is missing or wrong, it hands out work again instead: to a new worker, or to one
that already worked on it (`continues`: the number of that subtask). That worker keeps its
conversation, so it knows what it did. `limits.max_rounds` says how often work can be handed
out for one question: 2, so once more after the first time. The call limit and the budget hold as
before, and a round is only offered if there is room for a worker and for the answer.

**One role, `main`, replaces `planner` and `synthesizer`.** It is one agent with one
conversation from the question to the answer. Before, the two were chosen separately. They came
out the same in every combination we tried, but nothing guaranteed it. Another agent only gets
the role by taking over (ADR-0001).

This replaces "One subtask: that worker's result is the answer" above: every result goes to the
main agent. `auto` still means single mode when only one agent is available.

This is close to §2's auto-escalate, with the same weakness: a model judges its own need for
help, which is known to be unreliable. We accept it because a wrong "I can do this" gives what
single mode gives, the best model's own answer, and a wrong "I need help" costs money but stays
within the limits. `--mode single` still forces one answer. How often it decides well is for the
eval harness (V1.1) to measure.

## Amendment (2026-12-23, M4.1, when to hand out work)

**The main agent looks at how a question is built, not at how hard it is.** "Can I do this
well?" is a question models answer badly. "Does it have parts that don't need each other?" is
one they can answer by reading it.

| Hand out work | Answer it yourself |
|---|---|
| two or more parts that can be answered independently | later steps depend on earlier results |
| parts that each need a lot of detail | one question, even a hard one |
| "Compare backup and restore in PostgreSQL, MySQL and SQL Server" | "Why is this SQL query slow?", "What is an index?" |

**What it costs is known; whether it is worth it is not.** One broad question was tried five
ways (2026-12-23, one run each, scored by one model from another provider that didn't know which
was which):

| | Score | Equivalent cost |
|---|---:|---:|
| Team, all Claude Sonnet | 93 | $0.370 |
| One Sonnet, asked to go into depth | 90 | $0.071 |
| Team, Haiku workers asked for depth | 87 | $0.267 |
| One Sonnet, as `--mode single` is now | 85 | $0.038 |
| Team, Haiku workers asked to be brief | 76 | $0.085 |

So a team of models that know the same things adds little. Work roles exist to give the parts to
models that differ. The eval harness (V1.1) has to show whether that is better.

## Amendment (2026-12-23, M4.2, parts that share something)

The table above looks at whether later steps need earlier results. It misses parts that can be
written at the same time but have to fit together. `config/roles/main.yaml` now also says:

- **Parts that share data, formats or an order of steps stay together**: the main agent answers
  itself, however much detail each part needs.
- **What parts have in common is decided first** and written into the instructions of each worker
  it concerns, with a few words on what the others do. Workers still don't see each other.
- **Results that don't fit together go back** to the worker that has to change something, instead
  of being listed for the user.

The reason is one design question with tightly coupled parts (a matching engine with cross margin;
2026-12-23, one run each, compared by a Claude model that could partly tell which was which). The
two reviews below found 15 real problems in the first answer:

| | Problems avoided | Equivalent cost | Time |
|---|---:|---:|---:|
| One Claude Sonnet | 0 of 15 | $0.12 | 79 s |
| It reviews its own answer, then repairs it | 11 | $0.46 | 267 s |
| GPT reviews it, then Claude repairs it | 14 | $0.40 | 279 s |
| A team, told to split the work, with these rules | 9 | $1.47 | 436 s |

The list comes from the two reviews, so it favours the two answers that were repaired with them.
Each review found real problems that the other one missed.

What the rules changed, as far as so few runs can show:

- The second one works: the main agent wrote one set of types, units and interfaces into every
  subtask. Before, workers were told neither that nor what the others did.
- It wasn't enough. The parts still had 9 conflicts between or inside them, 8 without the rules.
- The third one was not followed: the main agent could have sent work back, and listed the
  conflicts instead.
- The first one made no difference here: unless told to split this question, the main agent
  answered it itself with the old prompt too. Both prompts split the comparison of three databases.

So for one coupled piece of work, a second model that looks for faults did more than workers. That
is not a mode yet: it needs a place on the roadmap and a decision of its own.

## Amendment (2026-12-24, M4.7)

**After the results are in, the main agent can only send them back, not hand out new work** (replaces
"It sees the results before the user does, and can ask for more" of M4, with `continues` and
`limits.max_rounds`). See ADR-0006, amendment of the same date.

## Amendment (2026-12-24, the main agent works alone unless it can't)

**The main agent answers itself by default, also if a question is hard, long or has several parts.**
This replaces the rules for that above (the table of M4.1 and the first rule of M4.2). It hands out
work only if

1. a part needs something that it doesn't have and another agent does, such as web search;
2. the user asks for the work to be split; or
3. the answer can't be written in one go, like a program of many thousand lines.

What the parts have in common is still decided first and told to every worker it concerns.

**Why.** Each question that we gave to one agent and to a team (one or two runs each; points given by
a model, and the program also compiled and tested):

| Question | One agent | One agent, checked by another provider | A team |
|---|---|---|---|
| Compare three databases (Sonnet) | 90 of 100, $0.07 | – | 93, $0.37 |
| Look up 8 products on the web (Sonnet) | 24 of 24, $0.48, 58 s | – | 24, $1.02, 132 s |
| Design a matching engine (Sonnet) | 6 of 15, $0.14, 93 s | **12, $0.34, 228 s** | 11, $0.75, 725 s |
| Program a transaction engine (Opus) | 19.5 of 20, $0.85, 316 s | 20, $1.94, 663 s | 19.5, $2.15, 757 s |

- **The main agent is the bottleneck, not the workers.** For the program, its own part of the team,
  planning and turning the results into an answer, took 458 seconds and $1.76. That is more than Opus
  needed for everything. Workers that are free and instant would not have changed the result.
- **What did help is a second look by another provider** (ADR-0009): most with a cheaper model as the
  main agent. With Opus it found less, but one of those faults lost data without a word.
- It is what the studies in the context above say, too.

**What this gives up.** The team's comparison of the three databases had a little more detail. Whoever
wants that asks for a team, or asks the one agent to go into depth.

**Not tested: work that really doesn't fit into one model.** That is where a team should win, but
ours couldn't: the main agent reads every result in full, so it meets the same limit, and workers
can't read or write files. It needs file tools first (V2).

Case 2 is new in the prompt. Until now nothing in it said that the user's wish for a team counts; the
teams in our tests with the last two questions had that line added.

## Amendment (2026-12-24, M4.9, less machinery for teams)

A review of the whole design by another model came to the same conclusion as our tests: one agent that
answers, another one that checks, and a team only as an exception. Three things follow for this ADR.

**The third reason for a team is gone** ("the answer can't be written in one go", amendment above). It
promised something that we can't do: the main agent reads every result and writes the whole answer, so it
meets the same limit as before, and has more to read. Two reasons are left: a part needs something that
the main agent doesn't have, or the user asks for a team. The third one can come back when workers can
write files (V2).

**With only one agent there is no team.** If `--check` or `--mode delegate` started delegate mode, the
only agent could hand out work to itself. Nothing we measured speaks for that. It can still check its own
answer in a new conversation if the user asks for it, which did help (ADR-0009).

**Work for others starts with a line that says so**: `DELEGATE:` for subtasks, `REVISE:` for results that
go back (ADR-0006). It has to be the first thing in the reply. Until now the leader looked for JSON with
`subtasks` in the whole reply. An answer that explained such JSON with an example was therefore carried
out, or failed the question if the example didn't fit our schema. All 16 replies of this kind that we have
from real models had their JSON right at the start, and all `CHECK:` lines were in the first line, so
asking for that is not too strict. Any other reply is the answer, and is shown to the user as it is.
