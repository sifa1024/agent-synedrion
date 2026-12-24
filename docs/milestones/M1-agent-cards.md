# M1: Agent host and generated Agent Cards

## Goal

Each model in `config/models.yaml` now becomes a real agent: agent-synedrion derives its labels
(tier/provider/cap) from LiteLLM's metadata, builds its Agent Card, and serves that card
over a real A2A host, auth-gated and loopback-only. `agent-synedrion agent list` shows every agent
and its labels without needing anything running. A fake backend lets a task be sent to an
agent and completed end to end, with no network call and no key.

## Picture it first

```mermaid
sequenceDiagram
    participant C as a2a client (e.g. the future leader)
    participant M as LoopbackAndAuthMiddleware
    participant H as Agent host (Starlette, mounted per agent)
    participant E as SynedrionAgentExecutor
    participant B as Backend (FakeBackend in M1)

    C->>M: GET /agents/{id}/.well-known/agent-card.json
    M->>M: check Host/Origin are loopback, check bearer token
    M->>H: forward (or reject: 401/403)
    H-->>C: Agent Card (labels as skill tags)

    C->>M: POST /agents/{id}/  (message/send, agent_synedrion.role + agent_synedrion.role_prompt)
    M->>H: forward (same checks)
    H->>E: execute(context, event_queue)
    E->>B: complete(role, messages)
    B-->>E: output text + Usage + cost_usd
    E-->>H: Task artifact + agent_synedrion.usage / agent_synedrion.cost_usd metadata, state COMPLETED
    H-->>C: Task
```

## What changed

| File | Why it exists |
|---|---|
| `common/labels.py` | Validates `namespace:value` labels; rejects unknown namespaces (ADR-0004 §3). Since M4.9 in `config.py`. |
| `common/schemas.py` | `Usage`: the one schema M1 needs on the A2A boundary (ADR-0002 §5). |
| `common/metadata.py` | The `agent_synedrion.*` metadata key names, as constants instead of bare strings. |
| `common/settings.py` | `ModelEntry`/`PricingOverride`: parses `config/models.yaml`, never reads a key's value. |
| `agent/profile.py` | Builds each model's profile from LiteLLM metadata + overrides; relative tier ranking across the whole set (ADR-0004 §1-§2). |
| `agent/card.py` | Turns a profile into a real `AgentCard`, labels as skill tags (ADR-0001 §3, ADR-0004 §4). |
| `agent/backends/base.py` | `Backend` interface: `complete(role, messages) -> BackendReply`. |
| `agent/backends/fake.py` | Deterministic, scripted-by-role backend; no network, no keys. |
| `agent/executor.py` | `SynedrionAgentExecutor`: reads `agent_synedrion.role`/`agent_synedrion.role_prompt`, calls the backend, writes `agent_synedrion.usage`/`agent_synedrion.cost_usd` onto the result artifact. |
| `agent/host.py` | Mounts one Starlette app per agent under `/agents/{id}`; one shared middleware enforces the bearer token and rejects non-loopback Host/Origin. |
| `cli.py` | `agent-synedrion agent list`: reads `models.yaml`, prints id/provider/labels. No network, no host needed. |
| `tests/test_agent_card.py` | The M1 checklist, as real tests (see below). |

## Why this way

- **`agent-synedrion agent list` never starts a host.** It only needs `profile.py`'s pure output. Starting
  a server to answer "what would my agents be" would be slower and harder to test for no benefit;
  `agent-synedrion serve` (M5) is what actually runs the host.
- **One Starlette app per agent, mounted under the host's root app, one middleware.** Starlette's
  `Mount` forwards requests to a sub-app only after the root app's middleware has run, so loopback
  and bearer-token checks apply uniformly without repeating them per agent.
- **Plain Starlette, not FastAPI.** `a2a-sdk`'s route builders return plain Starlette routes;
  `add_a2a_routes_to_fastapi` only adds OpenAPI metadata we don't need yet, and pulling in FastAPI
  as a dependency for that would need its own ADR update for no present benefit.
- **The executor fully round-trips through the fake backend**, not just a stub, because the
  roadmap lists "fake backend" as an M1 deliverable in its own right — a backend nothing calls
  would not be a delivered behaviour.
- **Tier overrides are an explicit `tier:` field on the model entry**, not a `labels_add` entry,
  because a label added alongside a derived `tier:*` label would just produce two conflicting tier
  labels instead of replacing one.

## Try it

```bash
cp config/models.yaml.example config/models.yaml   # edit with a real model id
uv run agent-synedrion agent list
```

Shows each configured model's id, provider and derived labels. Nothing is called over the
network; LiteLLM's model-metadata lookup is a local price-map read.

## Tests that show it

All in `tests/test_agent_card.py`:

- `test_card_generated_per_model` — one Agent Card per configured model.
- `test_labels_derived_correctly` — cap/tier/provider labels match ADR-0004 §2-§3, including the
  single-priced-model → `tier:standard` (`tier:frontier` since M3.5) and zero-priced →
  `tier:local` cases.
- `test_card_never_contains_a_secret` — an env var's value, and its name, never appear in a card
  even when the key is set in the environment while the card is built.
- `test_host_card_route_auth` (parametrized) — missing/wrong bearer token → 401; non-loopback
  `Host` or `Origin` → 403; the correct token → 200.
- `test_agent_executes_task_with_fake_backend` — a real `message/send` call over the ASGI
  transport completes the task and carries the fake backend's reply, usage and cost.

## Read in this order

1. `docs/decisions/0004-model-tiers-labels-and-role-assignment.md` — the tiering and label rules
   `profile.py` implements.
2. `src/agent_synedrion/agent/profile.py` — how a model entry becomes a profile with labels.
3. `src/agent_synedrion/agent/card.py` — how a profile becomes an Agent Card.
4. `src/agent_synedrion/agent/host.py` — how cards and tasks are actually served, and the auth gate.
5. `tests/test_agent_card.py` — all of the above, exercised through real A2A calls.
