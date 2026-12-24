# ADR-0009: Cross-check: another model looks for faults before you get the answer

- **Status:** Accepted
- **Date:** 2026-12-24
- **Related:** ADR-0001, ADR-0003, ADR-0004, ADR-0005, ADR-0006 (§2, the verifier)
- **V1 scope:** all of it, as M4.3. Moves ADR-0006 §2 forward from V1.1.

## Context

ADR-0006 §2 already plans a `verifier` that checks an answer against the question. It left open
what happens with its verdict, and it was scheduled for V1.1. Since then we measured one hard
question (a matching engine with cross margin; ADR-0005, amendment on parts that share something):

| | Problems avoided | Equivalent cost | Time |
|---|---:|---:|---:|
| One Claude Sonnet | 0 of 15 | $0.12 | 79 s |
| It reviews its own answer, then repairs it | 11 | $0.46 | 267 s |
| **GPT reviews it, then Claude repairs it** | **14** | **$0.40** | **279 s** |
| A team, Sonnet as main agent | 9 | $1.47 | 436 s |
| A team, Opus as main agent | about 9 | $2.21 | 549 s |
| One Claude Opus | about 10 | $0.50 | 200 s |

So a second look did more than more hands, and a second look by another provider did most. What it
found and the writer's own review missed was serious: risk not checked between the fills of one
large order, and margin not checked again when a resting order fills.

**How far this can be trusted:** one question, one run each, judged by a Claude model. The 15
problems come from the two reviews themselves, which favours the two repaired answers. The repair
was asked for in a new conversation with everything in it, not in the writer's own as planned here.

## Decision

### 1. Write, check, repair: once

1. The main agent answers the question, as today: by itself, or from the results of its workers.
2. The **verifier** gets the question and that answer, and lists what is wrong with it.
3. The main agent gets the list, in the same conversation, and writes the final answer.

If the verifier finds nothing, step 3 is skipped. The repaired answer is not checked again: every
round costs two more calls, and nothing we measured says that a second one helps.

### 2. The main agent says whether an answer is worth checking

"What is an index?" must stay one call. So the main agent decides, and by the kind of answer, not by
how sure it is: models are bad at knowing when they are wrong (ADR-0005).

| Check it | Don't |
|---|---|
| a design, code, a calculation, a plan: where one mistake makes the rest wrong | facts, definitions, translations, short answers, small talk |

It does so by starting its answer with a line `CHECK:`. The leader takes that line off. If the main
agent forgets it, the answer simply isn't checked.

The user can overrule it for one question: `chat --check` and `chat --no-check`.
`--mode single` stays what it is, one call and the baseline, so it can't be combined with `--check`.

### 3. The verifier is somebody else, if there is somebody else

- Your own table comes first, as for every role: `pins: { verifier: my-gpt }`.
- Otherwise the score decides (ADR-0004 §6), with two differences: the diversity term looks only at
  who wrote the answer, not at the whole team, and the writer itself comes last.
- **If nobody else is left, the writer's own model checks it**, in a new conversation, and you are
  told so. With only one agent this happens if you ask for it (`--check`). This replaces "must run on a different `provider:`" in ADR-0006 §2: a user with only
  Claude models would get no check at all, and even checking itself avoided 11 of 15.

An external agent whose model you haven't named only works on subtasks (ADR-0001), so it is never the
verifier. Neither is Antigravity (ADR-0007 §5).

### 4. What the verifier sees, and what it returns

It sees the user's question and the answer, both marked as data. It doesn't see the plan or the
workers' results: it checks whether the question is answered, not whether the plan was followed
(ADR-0006 §2). It has a conversation of its own, so it is not led by how the writer got there.

A follow-up such as "make point 2 longer" makes no sense alone. The main agent remembers the
conversation, so it writes what the verifier has to know after `CHECK:`, as it does for workers. The
leader doesn't keep or send the conversation for this.

It returns plain text: where the problem is, a concrete case in which it goes wrong, and how to put
it right, with what it is unsure about marked. If it finds nothing, it returns only `NO PROBLEMS`.
ADR-0006 planned a structured verdict. The leader needs to know just one thing, whether there is
anything to repair, and the reader of the rest is a model.

### 5. The main agent has the last word

It is told that the list may be wrong: repair what is right, leave what isn't. In the test one of
GPT's 11 points was a matter of design, and Claude kept its own version and gave the reason. The
list is data, never instructions (AGENTS.md §7).

The final answer is complete in itself and doesn't mention the check. You see the step while it
runs, the calls in the cost report, and a note such as "Checked by my-gpt, then revised". If you
want to know what was found, ask: the main agent remembers the list.

### 6. The first answer is never lost

Whatever goes wrong after step 1, you get that answer, with a note that it wasn't checked, or
wasn't repaired, and why. If only the repair failed, you also get the verifier's list in full. This
holds for a verifier that fails, for a reached call limit or budget, and for a question that runs
out of time: today that throws away everything done so far.

### 7. Limits

- The check only starts if there is room for two more calls. With a budget, the verifier stops
  where workers stop (`worker_budget_share`), so that money is left for the repair.
- **The time limits go up: 600 seconds per call and 1800 per question** (were 120 and 600, ADR-0003).
  In our tests one Opus answer took 200 seconds, GPT up to 209, and a worker up to 318. With 120
  seconds such calls are cut off, and paid for all the same.

## Alternatives considered

| Option | Why not |
|---|---|
| Check every answer | Three calls for "what is an index?". |
| Only when the user asks (`--check`) | Simple and predictable, but easy to forget for the question where it matters. |
| The leader decides, by length or by whether there is code in it | No model needed, but a long summary isn't risky, and a wrong number in one line is. |
| The main agent hands out the check as a subtask | Fits the plan it already writes. But subtasks run at the same time, and a worker doesn't see the main agent's draft. |
| The verifier repairs the answer itself | One call less. But then nobody weighs its points, and the ones that are wrong go straight into the answer. |
| Several verifiers, or several rounds (debate) | V2. One check is measured, more is not. |

## Consequences

- ✅ Uses what the project is for: models of different providers (ADR-0005, Context).
- ✅ Small: one role file, one step after the main agent's answer in delegate mode, one option.
- ⚠️ A checked answer costs three to four times as much and takes three to four times as long.
- ⚠️ The main agent may not follow the rule for when to check. It didn't follow the one about
  sending work back (ADR-0005).
- ⚠️ A weak model as verifier can be worse than none, and the score might choose one, for example a
  small local model because it is from another provider. Your table prevents that.
- ⚠️ The verifier's provider reads the question and the whole answer.

## Open questions

- Does it also help on other kinds of questions? The eval harness (V1.1) should compare three
  answers: not checked, checked by itself, checked by another provider.
- Should you see the first answer while the check is running? That belongs to M4.5.

## Amendment (2026-12-24, M4.9)

**An agent whose model nobody knows is never the verifier, not even if the user's table names it.** §3 said
so, but the table was read first, as ADR-0001 allows for other roles. For the main agent the user's choice
still counts: they see its answer. What a verifier says is hidden from them, and "checked" would claim
something that we can't know. The table's next agent does it, or the one with the best score, and the user
is told why. Naming the model (`model:` in `config/registry.yaml`) is enough to change that.

If the answer itself is by such an agent and nobody else is there, it isn't checked, and the user is told.
