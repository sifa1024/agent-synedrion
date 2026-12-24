# ADR-0012: A worker's result can go into the answer as it is

- **Status:** Deferred: written down, not built
- **Date:** 2026-12-24
- **Related:** ADR-0001, ADR-0005, ADR-0006 (§1, handoff), ADR-0009
- **V1 scope:** none

## Why it is deferred

It makes the most expensive step of a team cheaper, but a team still loses. With it, planning and
answering would cost the main agent about $0.90 to $1.05 for the question below, before any worker is
paid. Opus alone answered it for $0.85. And since the main agent now works alone unless it can't
(ADR-0005, amendment of 2026-12-24), this step has become rare.

Take it up again when workers can write files (V2): then results are files, and pointing to one is the
natural way to hand it over.

## Context

After a team has worked, the main agent writes the whole answer. If the answer is the workers' code,
that means writing the same code a second time.

Measured with one question, a transaction engine in C++, with Opus as main agent and five subtasks
for GPT:

| Step | Equivalent cost | Time |
|---|---:|---:|
| Opus plans | $0.42 | 154 s |
| Five subtasks, up to four at a time | $0.40 | 299 s |
| Opus reads the results and writes the answer | $1.34 | 304 s |
| – of that, reading 57,000 tokens | $0.43 | |
| – of that, writing 45,000 tokens | $0.91 | |

96% of that answer was copied line by line. What changed was almost only comments: the workers'
files compile and pass the same tests without the main agent's version of them.

**This is not the usual case.** The share of the answer that was copied, in the eight answers from
workers' results that we kept:

| Question | Answers | Copied |
|---|---:|---:|
| A database manual | 5 | 0% |
| Design of a matching engine | 2 | 16% and 23% |
| The program above | 1 | 96% |

A manual or a design is really put together anew. So this only helps where the results are the answer:
code, scripts, configuration, chapters that stand on their own.

## Decision, if it is built

### 1. The main agent points to a result instead of copying it

Where a result belongs in the answer as it is, the main agent writes one line:

```
[[result 2]]
```

The leader puts the result of subtask 2 there, word for word and in full. So an answer can look like
this, and the user gets all of the code in the right places:

```
The engine has two files. Compile them with `g++ -std=c++20 test.cpp`.

[[result 1]]

[[result 2]]

What I am unsure about: ...
```

The main agent decides this for each result. What it wants to change, shorten or merge it writes
itself, as today.

### 2. It still reads and reviews every result

Nothing changes there. A result with a fault goes back to who wrote it (M4.7), and the line then
stands for the new version. That is also why reading stays in the cost.

### 3. Whole results only

No "lines 10 to 80" and no "result 2, but with this change". The main agent plans the subtasks, so it
can plan them so that a result is a file or a chapter. Its instructions then say that the user will
read the result as it is, so that the worker leaves out remarks for the main agent.

### 4. The leader fills in, and does nothing else

- It only looks for the line in what the main agent wrote, and only for results of this question. A
  result that contains such a line itself is not searched: it is data (AGENTS.md §7).
- If there is no such result, the line stays, and a note tells the user.
- The leader keeps nothing new. It has the results in hand while the question runs, as today, and
  the main agent remembers them in its own conversation (ADR-0001).

### 5. The check sees the complete answer

The verifier (ADR-0009) gets the answer with everything filled in. When the main agent then repairs
it, it can point to the results again, and writes out only the ones it has to change.

## Alternatives considered

| Option | Why not |
|---|---|
| Leave it as it is | It is one case in eight. But it is the one where a team costs most, and the change is small. |
| The main agent sends changes, such as "replace this line by that one" | Also covers small corrections. But a change that doesn't match exactly breaks the answer, and in our run there was nothing worth changing. |
| Point to single files in a result | Needs a format for files that every worker keeps to. Whole results need none. |
| The leader puts all results together without the main agent | Nobody would review them or explain how they fit together. |
| Workers write files into a shared folder | File access is a tool, with its own risks and its own ADR. |
| Every result is an A2A artifact of its own in the answer | Better for the web UI later. Today `chat` shows one text, and this doesn't stand in its way. |

## Consequences

- ✅ For the program above, the last step should cost $0.50 to $0.65 instead of $1.34, and the whole
  question $1.30 to $1.45 instead of $2.15. This is an estimate: we don't know how much of the
  writing was thinking.
- ✅ Code arrives as the worker wrote it. Copying can't lose or change a line.
- ✅ Small: some lines in the main agent's prompt and one function in the leader. No new setting, no
  new dependency, no change to the messages between agents.
- ⚠️ **It doesn't make a team the cheapest way.** Opus alone answered the same question for $0.85.
- ⚠️ The style can change from one part to the next.
- ⚠️ A slip in a result that goes in as it is needs a second round, or the main agent has to write
  that result out after all.
- ⚠️ The main agent may not use it, or use it where it should have written something itself.

## How we find out whether it works

Without new worker calls: the results of the run above are kept, so only the last step is asked
again, with the new prompt. That is one call. The program must still compile and pass the same tests,
and the manual must still be written anew instead of being glued together.

## Open questions

- The repair after a check also writes the whole answer again: $1.04 of $1.94 for the same question.
  There the changes were large, so pointing to unchanged parts may save less. Not part of this.
