# Roadmap

## V1: delegate mode, cost, Agent Card input

Interface: terminal chat (`agent-synedrion chat`). Agents have no tools: they reason and write only.

| Milestone | Delivers | You learn |
|---|---|---|
| **M0** ✅ | Skeleton, AGENTS.md, ADRs, architecture tests | Project layout and red lines |
| **M1** | Agent host serving one generated Agent Card per model, fake backend, `agent-synedrion agent list` | Agent Cards, A2A server side |
| **M2** | LiteLLM backend, cost in `agent_synedrion.*` metadata, `agent-synedrion doctor` | Metadata, cost tracking |
| **M3** | Leader as A2A server, registry/allowlist, client pool, `agent-synedrion agent add` | A2A client side, discovery, trust |
| **M4** | Delegate mode: planner, assignment, parallel workers, synthesizer, budget cap | Task lifecycle, streaming, cancellation |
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

## V2

- Debate mode (Grok-style), with per-mode role planning
- Effort presets (ADR-0003)
- Multi-role rules: judge/producer conflict, reuse and capacity penalties
- Mode router (automatic mode choice)
- Tools, starting with web search, behind an egress allowlist
- CLI backends (Codex, Claude Code) running inside a sandbox

## V3

- STORM-style research mode
- Rewrite the leader in Go (agents stay Python; A2A makes this possible)
- Learn model quality from outcomes

## Open decisions

- License (choose before the first public push)
- Project name (`agent-synedrion` is a working name)
