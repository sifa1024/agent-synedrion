# Roadmap

> **We are not building the rest of this**: [why](why-we-stop-here.md). Everything marked ✅ works. What
> isn't marked, and V1.1 to V3, is what we had planned.

## V1: delegate mode, cost, Agent Card input

Interface: terminal chat (`agent-synedrion chat`). Agents reason and write. The only tool is web search, and only if you turn it on.

One branch per milestone, kept after merging, so each stage can be reviewed on its own.
Each branch builds on the one listed before it here, which is the order they were built in.

| Milestone | Branch | Delivers | You learn |
|---|---|---|---|
| **M0** ✅ | (on `main`) | Skeleton, AGENTS.md, ADRs, architecture tests | Project layout and red lines |
| **M1** ✅ | (on `main`) | Agent host serving one generated Agent Card per model, fake backend, `agent-synedrion agent list` | Agent Cards, A2A server side |
| **M2** ✅ | `M2-litellm-backend-and-cost` | LiteLLM backend, cost in `agent_synedrion.*` metadata, `agent-synedrion doctor` | Metadata, cost tracking |
| **M3** ✅ | `feat/leader-a2a-server` | Leader as A2A server, registry/allowlist, client pool, `agent-synedrion agent add` | A2A client side, discovery, trust |
| **M2.5** ✅ | `feat/claude-print-backend` | CLI backend `claude_print` (ADR-0007) | Subscription-based backends, provider terms |
| **M3.5** ✅ | `feat/single-mode-and-chat` | First usable version: single mode (ADR-0005), assignment, price on the card, budget cap and call limit, `agent-synedrion serve`, `agent-synedrion chat` | Running the pieces together, limits, cost reporting |
| **M4** ✅ | `feat/delegate-mode` | Delegate mode: a main agent that answers itself or hands out work, parallel workers, and a check of their results that can ask for more (ADR-0004, 0005, 0006 amendments), `auto` as the default mode, choosing the main agent (`chat --main`), external agents in any role once their model is named, another model taking over when one fails, asking first if that may cost money (ADR-0003 amendment), follow-up questions that remember the conversation (ADR-0001 amendment), streaming progress, cancellation, per-task usage log | Task lifecycle, conversations across tasks (`contextId`), streaming, cancellation |
| **M4.1** ✅ | `feat/work-roles` | Work roles: the main agent says what kind of work a subtask is (`programmer`, `researcher`, `worker`), and the user's own table says which models do it, with turns and replacements (ADR-0001, 0004, 0005 amendments) | Separating what a task needs from who does it |
| **M4.2** ✅ | `feat/codex-exec-backend` | CLI backend `codex_exec`: GPT models through Codex and the user's ChatGPT login (ADR-0007 amendment). Moved forward from M6, so that a team can mix providers | A second CLI behind the same interface |
| **M4.3** ✅ | `feat/cross-check` | Cross-check: another model, best from another provider, looks for faults in an answer before you get it, and the main agent repairs them. The main agent decides which answers are worth it, or you with `chat --check` (ADR-0009). Moved forward from V1.1. Longer time limits (ADR-0003 amendment) | Untrusted text between agents, keeping a result when a later step fails |
| **M4.5** ✅ | `feat/interactive-cli` | `chat` as a full interactive CLI (ADR-0010): earlier questions, multi-line input, slash commands (`/cost`, `/usage`: how much of your subscriptions is used, `/agents`, `/mode`, `/check`, `/new`), and `/model`: choose the main agent, or add models by picking from the list your key, Claude Code or Codex login offers | Terminal UI |
| **M4.6** ✅ | `feat/web-search` | Web search for Claude Code and Codex models, off by default (ADR-0011). Moved forward from V2 | The first tool: what it can leak, and what it lets in |
| **M4.7** ✅ | `feat/review-results` | The main agent reviews what the workers made and sends faulty results back to them, once. Workers come from another provider than the main agent if they can (ADR-0006) | How a result goes back into a conversation that is already there |
| **M4.8** ✅ | `feat/prompt-cache` | With Claude Code, earlier turns of a conversation come from Anthropic's cache instead of being paid in full again, and every answer shows how much came from a cache (ADR-0007 amendment) | What a prompt cache compares, and why a conversation may only grow at its end |
| **M4.9** ✅ | `feat/simpler-delegation` | Less machinery for teams, after a review of the whole design: two reasons for a team instead of three, sending results back off by default, work for others marked as such, no team of one, finished conversations of workers forgotten (ADR-0001, 0004, 0005, 0006, 0009, 0010 amendments) | What to take out again once you have measured |
| **M4.10** | `feat/eval-harness` | The smallest eval harness: the same questions answered by one agent, by one agent with a check by another provider, and by a team. For each: how much is right, time, cost and number of calls. You start it, after an estimate of what it costs. Moved forward from V1.1 | Measuring instead of guessing |
| **M5** | `feat/init-and-first-run` | `agent-synedrion init`: guided first setup, using M4.5's model list; end-to-end with one real key | Onboarding |
| **M6** | `feat/more-cli-backends` | CLI backend `acp` (ADR-0007). Antigravity works on subtasks only; as the main agent only behind an experimental flag, off by default | Other CLIs behind the same interface |

To see one stage's changes: `git diff <previous branch>..<branch>`, for example
`git diff feat/leader-a2a-server..feat/claude-print-backend`.

Reading files, running commands and opening web pages stay in V2.

**Paused until M4.10 shows a need for them:** more work roles, choosing the mode automatically, effort
presets, scoring that learns from results, and the per-task cost table. One agent that answers and
another one that checks did better than all teams we tried (ADR-0005), so work goes there first:
using different models easily, switching between them, going on with a conversation, and knowing the cost.

### V1 is done when

1. With one key, `agent-synedrion init` then `agent-synedrion chat` works.
2. A simple question is answered with one call. One that needs a team (ADR-0005) is split into at most N subtasks, assigned, run, checked, and turned into one answer. An answer where a mistake would matter is checked by another model.
3. Every answer shows its cost with a per-agent breakdown; unknown prices show as "unknown".
4. An external agent added by card URL works on subtasks, and can be the main agent if you name its model.
5. Exceeding the budget cap, if you set one, stops the run and marks the answer budget-limited.
6. In `agent-synedrion chat`, a follow-up question can refer to an earlier answer.
7. All of the above is covered by tests that use the fake backend.

## V1.1

- Web UI with one live panel per agent
- `agent-synedrion demo` (no keys needed)
- Optional `litellm-proxy` backend
- Pre-run cost estimate
- **Eval harness, the rest** (ADR-0005; the start is M4.10): single-agent baseline measured against delegate mode
  under an equal total token budget (summed across subtasks from task metadata);
  rule-based scoring where a gold answer exists, otherwise an LLM judge from a
  different provider than the agent being judged; reports quality, cost and latency. Also:
  the same answer not checked, checked by its own model, and by another provider (ADR-0009).
- **Measuring when to hand out work** (ADR-0005): the main agent works alone unless it can't, after a
  few runs by hand. The eval harness shows whether that holds, also for newer models. It also decides
  whether sending results back stays (ADR-0006, M4.9).
- **Clarification** (ADR-0006): ambiguous questions get an A2A `input-required` round-trip before
  planning.
- **Per-task cost table** (ADR-0004 amendment): the eval harness aggregates the V1
  per-task usage log into average cost per task/model/category, which assignment uses
  when available instead of the list-price proxy. Every model is measured on the same set of
  questions; otherwise the one that got the hard ones looks expensive.

## V2

- Debate mode (Grok-style), with per-mode role planning
- Effort presets (ADR-0003)
- Multi-role rules: judge/producer conflict, reuse and capacity penalties
- `reviewer` role: a worker of its own that checks what another worker made. Since M4.7 the main agent
  does that (ADR-0006)
- Keeping conversations across restarts: the questions and the answers, if you want it (ADR-0010)
- Mode router (automatic mode choice)
- More tools, such as reading files, each with its own ADR. Off by default; the user turns it on.
  Work too large for one model needs them, and with them a result can go into the answer as it is
  (ADR-0012, deferred)
- Web search for API models (ADR-0011 has it for Claude Code and Codex). Its cost is already in
  what `litellm.completion_cost()` returns, so it must not be added again. Two gaps to close then (tried with the LiteLLM version we use): an OpenAI model called
  through Chat Completions counts as one search however many it made, so use the Responses API;
  and searches of a model LiteLLM doesn't know count as free, so a manual price needs one for them
- CLI backends with their other tools enabled, inside a sandbox (NVIDIA OpenShell is a candidate)
- Traces and replay
- Similar-task memory for assignment (ADR-0004 amendment, open question)

## V3

- STORM-style research mode
- `deep_research`: a provider's own long research run. Only started by the user, and only after
  they have seen an estimate of its cost. Later our own version, as a STORM mode
- Rewrite the leader in Go (agents stay Python; A2A makes this possible)
- Learn model quality from outcomes

## Open decisions

- **Decided, not yet applied:** add a `.claude/settings.json` rule denying
  `Read(./.env)` for coding agents working in this repo.
- A local document agent (separate A2A project, added with `agent add`) as a deferred,
  optional manual exercise -- not tied to a milestone number; M3 shipped without it,
  using in-process fake agent hosts for its own tests instead (ADR-0008).
- Should eval results (V1.1) also adjust a model's `Q(tier)` (ADR-0004 §6), beyond the
  existing "learning from outcomes" open question there?
