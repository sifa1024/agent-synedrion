# Roadmap

## V1: delegate mode, cost, Agent Card input

Interface: terminal chat (`agent-synedrion chat`). Agents have no tools: they reason and write only.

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
| **M4** ✅ | `feat/delegate-mode` | Delegate mode: a planner that judges how hard a question is and splits it, parallel workers, synthesizer (ADR-0004, 0005, 0006 amendments), `auto` as the default mode, choosing the main agent (`chat --main`), external agents in any role once their model is named, streaming progress, cancellation, per-task usage log | Task lifecycle, streaming, cancellation |
| **M4.5** | `feat/interactive-cli` | `chat` as a full interactive CLI: follow-up questions that remember the conversation, input history, multi-line input, slash commands (`/cost`, `/usage`: how much of your subscription is used, `/agents`, `/mode`), and `/model`: choose the main agent, or add models by picking from the list your key or Claude Code login offers | Conversations across tasks (`contextId`), terminal UI |
| **M5** | `feat/init-and-first-run` | `agent-synedrion init`: guided first setup, using M4.5's model list; end-to-end with one real key | Onboarding |
| **M6** | `feat/more-cli-backends` | CLI backends `codex_exec` and `acp` (ADR-0007). Antigravity works on subtasks only; as the main agent only behind an experimental flag, off by default | Other CLIs behind the same interface |

To see one stage's changes: `git diff <previous branch>..<branch>`, for example
`git diff feat/leader-a2a-server..feat/claude-print-backend`.

**M4.5 needs an ADR first**, for two decisions: how a conversation is remembered (who keeps
it, how much is sent again with each question, and what that costs), and whether to add a
dependency for terminal input. It comes after M4 because it shows M4's streaming progress
and uses its cancellation. Agents still have no tools: reading files and running commands
stay in V2.

### V1 is done when

1. With one key, `agent-synedrion init` then `agent-synedrion chat` works.
2. A question is split into at most N subtasks, assigned, run, and merged into one answer.
3. Every answer shows its cost with a per-agent breakdown; unknown prices show as "unknown".
4. An external agent added by card URL works on subtasks, and can plan and merge if you name its model.
5. Exceeding the budget cap, if you set one, stops the run and marks the answer budget-limited.
6. In `agent-synedrion chat`, a follow-up question can refer to an earlier answer.
7. All of the above is covered by tests that use the fake backend.

## V1.1

- Web UI with one live panel per agent
- `agent-synedrion demo` (no keys needed)
- Optional `litellm-proxy` backend
- Pre-run cost estimate
- **Eval harness** (ADR-0005): single-agent baseline measured against delegate mode
  under an equal total token budget (summed across subtasks from task metadata);
  rule-based scoring where a gold answer exists, otherwise an LLM judge from a
  different provider than the agent being judged; reports quality, cost and latency.
- **Auto-escalate** (ADR-0005): single mode escalates to delegate mode when the agent's
  own answer reports it should, using the eval harness to tune the prompt and threshold.
- **Verifier role and clarification** (ADR-0006): a cross-provider verifier checks
  answers against the original question; ambiguous questions get an A2A
  `input-required` round-trip before planning.
- **Per-task cost table** (ADR-0004 amendment): the eval harness aggregates the V1
  per-task usage log into average cost per task/model/category, which assignment uses
  when available instead of the list-price proxy.

## V2

- Debate mode (Grok-style), with per-mode role planning
- Effort presets (ADR-0003)
- Multi-role rules: judge/producer conflict, reuse and capacity penalties
- Mode router (automatic mode choice)
- Tools, starting with web search, behind an egress allowlist
- CLI backends with their own tools enabled, inside a sandbox (NVIDIA OpenShell is a
  candidate) — basic, no-tools CLI backend support ships earlier at M2.5 (ADR-0007)
- Traces and replay
- Similar-task memory for assignment (ADR-0004 amendment, open question)

## V3

- STORM-style research mode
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
