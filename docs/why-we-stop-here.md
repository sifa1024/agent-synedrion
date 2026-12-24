# Why we are not taking this further

*2026-12-24*

agent-synedrion works: you can ask questions in a terminal, one agent or a team answers them, another
model can check the answer, and you see what it cost. We are not building the rest of the
[roadmap](roadmap.md), for two reasons:

1. **Other tools already have what we were heading for**: switching between models, a check by another
   provider's model, and agents that hand out work. People use these tools anyway, and most can do more.
2. **The idea we started from, a team of agents, didn't pay off in our tests.** On questions that fit into one
   model, today's models are strong enough alone. A team cost 2 to 14 times as much, and was never the best
   choice.

## What exists already

Checked on 2026-12-24, in the documentation of each tool:

| What we built | Where you find it |
|---|---|
| Another provider's model checks the answer, and the first one repairs it | [Codex plugin for Claude Code](https://github.com/openai/codex-plugin-cc), by OpenAI: `/codex:review`, `/codex:adversarial-review`, and a gate that sends what it finds back to Claude. It uses your ChatGPT login or an API key |
| Models of several providers in one conversation, with your own keys or on your own machine | [PAL MCP server](https://github.com/BeehiveInnovations/pal-mcp-server): review and consensus by several models from within Claude Code, Codex or Gemini CLI. One of them can also start another |
| Choosing and switching the model, another model for each agent | [OpenCode](https://opencode.ai/docs/models/): many providers and local models, `/models`, and subagents with [a model of their own](https://opencode.ai/docs/agents/) |
| A main agent that hands out work to others with their own context | [Claude Code subagents](https://code.claude.com/docs/en/sub-agents) and [agent teams](https://code.claude.com/docs/en/agent-teams). Its documentation recommends a single session [for routine tasks](https://code.claude.com/docs/en/costs) too |
| Agents called over A2A, with a cost for each | [LiteLLM's agent gateway](https://docs.litellm.ai/docs/a2a) |

The coding tools among them also read files and run commands, which our agents can't. To catch up we would have to
build what they already have, and to use ours you would have to leave the tool you work in.

We don't know of one tool that has all of this together, and we didn't look for every small part of it,
such as asking you before a free model is replaced by a paid one. We don't think that is reason enough.

## What we compared

[ADR-0005](decisions/0005-single-mode-and-auto-escalate.md) never took for granted that a team gives better
answers than one strong model. We compared three ways to work:

- **One agent** answers alone.
- **One agent, checked**: a model from another provider looks for faults, and the first one repairs them.
- **A team**: a main agent splits the work, others do the parts at the same time, and the main agent
  turns the results into one answer.

## What we measured

Five questions, on 2026-12-23 and 2026-12-24, with Claude Sonnet 5.6, Claude Opus 5.6 and GPT 6.2 Sol. Costs are what
the calls would have cost through the API; they were paid by subscriptions. Where there were two runs,
the numbers are averages.

| Question | One agent | One agent, checked | A team |
|---|---|---|---|
| Compare backups in three databases (points of 100) | 85, $0.04; asked to go into depth 90, $0.07 | not tried | 93, $0.37 |
| Look up the current versions of 8 programs (24 facts) | 24, $0.48, 58 s | not tried | 24, $1.02, 132 s |
| Find 11 planted mistakes in a backup manual | 11, $0.05, 32 s | not tried | 11, $0.71, 686 s; with better prompts 11, $0.44, 488 s |
| Design a matching engine for an exchange (15 points) | Sonnet 6, $0.14, 93 s; GPT 9.3, $0.04, 64 s | **12, $0.34, 228 s** | 9.5, $1.24, 824 s; with better prompts 11, $0.75, 725 s |
| Program a transaction engine in C++ (20 points) | 19.5, $0.85, 316 s | **20, $1.94, 663 s** | 19.5, $2.15, 757 s |

### A team didn't pay

- **It was never the best choice.** On three questions one agent did as well. For the comparison the team
  got 3 points more for 5 times the price. For the design it beat Sonnet alone, but one checked agent got
  more for less than half the price.
- **The main agent is the bottleneck, not the workers.** For the C++ program, planning and putting the
  answer together took the main agent 458 seconds and $1.76. Alone, the same model did everything in 316 seconds
  for $0.85. Workers that are free and instant would not have changed that.
- **Parts that are written separately don't fit together by themselves.** In an earlier test with the
  matching engine there were 8 or 9 contradictions between or inside the parts. It worked in the C++ test, because
  the main agent wrote every interface down first, which is much of the work.
- **Models already do the obvious part themselves.** For the lookup, one agent searched for several things at
  the same time without being told to.

### A second look by another provider helped

- For the matching engine, it doubled what Sonnet got right: from 6 to 12 of 15.
- For the C++ program it gained only half a point, but an important one. With a damaged spot in its log, the
  first draft silently lost data that it had confirmed. After the check it refused to open the file. The
  versions by one agent and by the team still lost the data.
- It isn't free: a bit more than twice the price and time of one agent, so it is for answers where a
  mistake matters.

### How far this can be trusted

- One or two runs for each way to work. The same way could differ by 2 points between two runs, so small
  differences mean nothing.
- Claude models gave most of the points, and could often tell which answer came from a team. The C++
  programs were also compiled and put through the same tests: replaying every transaction, killing the
  process, a full disk, a slow snapshot.
- **We didn't test work that really doesn't fit into one model.** That is where a team should help most. Ours couldn't
  have: its workers can't write files, and the main agent has to read and write everything.
- The newest rules for the main agent (M4.9) were only tested with stand-ins, not with real models.

This agrees with the studies in [ADR-0005](decisions/0005-single-mode-and-auto-escalate.md): with the same
number of tokens, one strong model does as well as a team or better, unless its context gets too long.

## What you can still use

- **The program**, up to M4.9: see the [README](../README.md). `init` (M5), more CLI backends (M6), the
  eval harness (M4.10) and everything after that are not built. Don't count on updates, also of its
  dependencies.
- **The code as an example of A2A**: Agent Cards, streaming, cancelling, asking the user in the middle of
  a task, conversations that go on with another model, and how to treat agents you don't trust. Start
  with [architecture.md](architecture.md) and the [milestone docs](milestones/).
- **The decisions and tests**: [docs/decisions](decisions/) says why things are the way they are, also
  where we were wrong.

## What could change our mind

A task that is really too large for one model, and agents that can write their parts into files without
the main agent copying them ([ADR-0012](decisions/0012-results-as-they-are.md)). If you try that, measure one agent, and one
agent with a check, on the same task first.
