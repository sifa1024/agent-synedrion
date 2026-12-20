# Roadmap

## V1: delegate mode, cost, Agent Card input

Interface: terminal chat (`agent-synedrion chat`). Agents have no tools: they reason and write only.

| Milestone | Delivers | You learn |
|---|---|---|
| **M0** ✅ | Skeleton, AGENTS.md, ADRs, architecture tests | Project layout and red lines |
| **M1** ✅ | Agent host serving one generated Agent Card per model, fake backend, `agent-synedrion agent list` | Agent Cards, A2A server side |
| **M2** ✅ | LiteLLM backend, cost in `agent_synedrion.*` metadata, `agent-synedrion doctor` | Metadata, cost tracking |
| **M2.5** | CLI backends: `codex_exec`, `acp`, `claude_print` (ADR-0007) | Subscription-based backends, provider terms |
| **M3** | Leader as A2A server, registry/allowlist, client pool, `agent-synedrion agent add` | A2A client side, discovery, trust |
| **M4** | Delegate mode: planner, assignment, parallel workers, synthesizer, budget cap, single mode (ADR-0005), handoff rules (ADR-0006), per-task usage log (ADR-0004 amendment) | Task lifecycle, streaming, cancellation |
| **M5** | `agent-synedrion init`, `agent-synedrion chat`, end-to-end with one real key | Putting it together |

### V1 is done when

1. With one key, `agent-synedrion init` then `agent-synedrion chat` works.
2. A question is split into at most N subtasks, assigned, run, and merged into one answer.
3. Every answer shows its cost with a per-agent breakdown; unknown prices show as "unknown".
4. An external agent added by card URL receives subtasks that match its tags.
5. Exceeding the budget cap stops the run and marks the answer budget-limited.
6. All of the above is covered by tests that use the fake backend.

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
- A local document agent (separate A2A project, added with `agent add`) as the M3
  validation case; maybe a `data:local-only` label.
- Agent Card import mechanics (M3): label interactively at `agent add` time, or by
  editing YAML afterward; refresh cards at startup, or only with a manual
  `agent refresh`; is V1 auth bearer-only, full stop?
- Should eval results (V1.1) also adjust a model's `Q(tier)` (ADR-0004 §6), beyond the
  existing "learning from outcomes" open question there?
