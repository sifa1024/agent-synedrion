# M3: Leader as A2A server, registry, client pool, `agent add`

## Goal

The leader is now itself an A2A server. It keeps a registry (allowlist) of every agent
it may call -- internal agents generated from `config/models.yaml`, and external agents
imported by `agent-synedrion agent add <card-url>` -- refreshed once at startup, with a
failing agent marked unavailable rather than blocking the rest. A `ClientPool` sends A2A
messages to registered agents with a per-agent concurrency cap and a per-call timeout,
never raising on a failed or unavailable agent. None of this runs a real multi-agent
conversation yet: the leader's `Mode` interface is defined, but the only mode in this
milestone is a test double. Delegate mode (planner, assignment, synthesizer, budget) is
M4.

## Picture it first

```mermaid
sequenceDiagram
    participant S as agent-synedrion serve (future, M5)
    participant R as Registry
    participant H as Agent host (internal)
    participant X as External agent
    participant CLI as agent-synedrion agent add
    participant C as ClientPool
    participant E as LeaderAgentExecutor
    participant U as A2A client (e.g. CLI chat)

    Note over CLI,X: Importing an external agent (any time before/after leader startup)
    CLI->>X: GET card_url (refuses plain http to non-loopback first)
    X-->>CLI: Agent Card
    CLI->>CLI: write config/registry.yaml (trust: external)

    Note over S,X: Leader startup
    S->>R: build_registry(models.yaml, registry.yaml)
    par every agent, concurrently
        R->>H: GET .well-known/agent-card.json (internal token)
        R->>X: GET card_url (external agent's own token_env, if any)
    end
    H-->>R: Agent Card
    X--xR: unreachable -> available=False (isolated, doesn't block the rest)

    Note over U,E: One question
    U->>E: message/send (A2A, bearer token)
    E->>E: mode.run(question, registry, client_pool)
    E-->>U: task completed, answer artifact
```

## What changed

| File | Why it exists |
|---|---|
| `leader/registry.py` | `RegistryEntry`/`Registry`/`build_registry()`: fetches every agent's card over HTTP -- internal and external alike, since the leader cannot import `agent_synedrion.agent` to rebuild a card in-process (AGENTS.md §3). A failing fetch produces `available=False` without stopping the rest. `candidates(requires)` filters to available agents whose tags are a superset of `requires` (reused by M4's real assignment). |
| `common/settings.py` | `ExternalAgentEntry`/`load_external_agents()`: parses `config/registry.yaml`'s `external_agents` list, mirroring `ModelEntry`/`load_model_entries`. |
| `leader/client_pool.py` | `ClientPool`/`ClientReply`: one httpx client (and A2A client) per agent id, built lazily and reused; a per-agent `asyncio.Semaphore` cap and a per-call timeout via `asyncio.wait_for`. A failed, timed-out, or non-completed send never raises -- it comes back as `ClientReply(succeeded=False, error=...)`. |
| `leader/modes/base.py` | `Mode`: the one-method interface (`question + registry + client_pool -> answer`) that lets the server/executor/registry/client-pool chain be built and tested before a real mode exists. |
| `leader/executor.py` | `LeaderAgentExecutor`: same `_updater`/`execute`/`cancel` shape as `agent/executor.py`, but runs an injected `Mode` instead of a `Backend`. |
| `leader/server.py` | `build_leader_app()`: the leader's own small Agent Card (one skill, "answer") and a duplicated `LoopbackAndAuthMiddleware` -- duplicated, not imported, because `agent_synedrion.leader` and `agent_synedrion.agent` must stay independently buildable. |
| `leader/card_import.py` | `fetch_card_for_import()`/`write_external_agent()`: the fetch-and-validate-and-write half of `agent add`. Refuses plain `http://` to a non-loopback host before making any request. |
| `cli.py` | `agent-synedrion agent add <card-url>`: shows the fetched card's name/skills/tags, prompts for a registry id, labels (validated the same way as `models.yaml`'s), and an optional `token_env`. |
| `tests/test_registry.py`, `test_client_pool.py`, `test_leader_server.py`, `test_agent_add.py` | New. See "Tests that show it". |
| `docs/decisions/0008-leader-registry-and-agent-add.md` | New ADR recording the decisions below. |

## Why this way

- **Internal and external agents are discovered by the exact same HTTP card-fetch path.**
  Not a simplification chosen for its own sake -- `tests/test_architecture.py` enforces
  that `agent_synedrion.leader` never imports `agent_synedrion.agent`, which rules out
  the registry calling `agent.profile.build_profiles`/`agent.card.build_agent_card`
  directly to "locally rebuild" an internal agent's card. The registry computes an
  internal agent's URL from its `models.yaml` id and the agent host's own base URL
  instead, and fetches it exactly like an external one.
- **Refresh happens once, at leader startup, not on a timer or a manual `agent refresh`
  command.** Simpler, and matches the one thing V1 actually needs: a question shouldn't
  wait on a background poll, and a registry that's stale for a whole process lifetime is
  an acceptable V1 limitation (asked, not assumed -- see ADR-0008 §2).
- **A failing card fetch isolates that one agent (`available=False`), never raises out of
  `build_registry()`.** The same per-item-failure philosophy `doctor` already uses: one
  misconfigured or unreachable agent must not take down the whole registry.
- **An external agent's own `token_env` is read at call time and sent only to that
  agent; the internal shared token is sent only to internal agents.** Both
  `registry.py`'s card fetch and `client_pool.py`'s message send set the Authorization
  header explicitly per call rather than relying on one shared `httpx.AsyncClient`'s
  default headers -- a shared client with a baked-in default would otherwise leak the
  internal bearer token to a third-party external agent.
- **`ClientPool.send()` never raises.** An agent's unavailability -- a timeout, a
  non-completed task, an external agent simply being untrusted and possibly flaky -- is
  data for whoever called `send()` to act on (M4's assignment/retry logic), not a crash.
- **`Mode` has no `budget` or progress-emitter parameter yet.** Adding them now, with
  nothing to plug into them until M4 has a real multi-subtask flow, would be exactly the
  unused-parameter pattern AGENTS.md §5 asks to avoid.
- **`leader/server.py` duplicates `agent/host.py`'s `LoopbackAndAuthMiddleware` rather
  than importing it.** The two are near-identical on purpose: the architecture red line
  means there is no shared module either side could import without breaking the other,
  and duplicating ~20 lines across that boundary is a smaller cost than weakening it.
  (Since M3.5 there is one: both import `middleware/loopback_auth.py`.)
- **`agent add` asks for labels interactively, right after showing the fetched card** --
  not a separate manual YAML-editing step. The same moment the user is already looking
  at the card's skills is the natural moment to decide what role labels it should carry.
- **`agent add` refuses plain `http://` to a non-loopback host before making any
  request.** A card import is the one place V1 lets the user point the leader at an
  arbitrary URL; a plain-http request to a real host can be redirected or intercepted in
  transit. An internal card is always loopback by construction, so this never affects it.

## Try it

```bash
cp config/models.yaml.example config/models.yaml   # at least one entry
cp .env.example .env
```

Run a real external agent somewhere (any A2A server serving a card at a URL), then:

```bash
uv run agent-synedrion agent add https://example.internal/.well-known/agent-card.json
```

Shows the card's name, description, and a table of its skills/tags, then prompts for a
registry id (defaulting to a slugified name), labels to add, and an optional env var
name for that agent's own bearer token. Writes the result to `config/registry.yaml`.

There is no `agent-synedrion serve` yet (M5) to see the registry and client pool running
against a real leader process end-to-end -- that wiring is proven by this milestone's
tests, which build the same pieces in-process.

## Tests that show it

`tests/test_registry.py`:
- `test_internal_and_external_agents_both_discovered` -- both kinds of agent end up in
  the registry, through the same code path.
- `test_external_agent_uses_its_own_token_not_the_internal_one` -- an external agent's
  `token_env` reaches its own card fetch, not the shared internal token.
- `test_one_failing_card_does_not_stop_the_rest` -- an unreachable external agent is
  `available=False`; the internal agent still loads.
- `test_candidates_filters_by_label` -- label-based filtering matches ADR-0004 §6 step 1.

`tests/test_client_pool.py`:
- `test_successful_send_maps_usage_and_cost` -- a real task's usage/cost metadata maps
  onto `ClientReply` correctly.
- `test_send_to_unregistered_agent_fails_without_raising` /
  `test_send_to_unavailable_agent_fails_without_raising` -- both failure modes come back
  as data, not an exception.
- `test_concurrent_sends_are_capped_per_agent` -- more concurrent sends than the cap
  queue instead of all running at once (asserted via a concurrency high-water-mark).

`tests/test_leader_server.py`:
- `test_leader_card_route_auth` -- bearer/loopback auth enforced exactly like the agent
  host's.
- `test_leader_runs_injected_mode_and_completes_task` -- a real A2A `message/send` runs
  the injected `Mode` and completes with its answer.

`tests/test_agent_add.py`:
- `test_fetched_card_name_and_skills_are_shown` -- the card's name/skills/tags reach the
  user.
- `test_entered_labels_are_validated_and_written` -- labels and `token_env` end up in
  `config/registry.yaml` correctly.
- `test_invalid_label_is_rejected_and_nothing_is_written` -- a bad label stops the
  command before anything is written.
- `test_plain_http_to_non_loopback_host_is_refused_before_any_request` -- the refusal
  happens before any network call (proven with an `httpx.MockTransport` that raises if
  called at all).

Manually verified once, end-to-end, against a real `uvicorn`-hosted card server on a
real loopback port (not part of the automated suite, consistent with AGENTS.md §6).

## Read in this order

1. `docs/decisions/0008-leader-registry-and-agent-add.md` -- the decisions behind this
   milestone's shape.
2. `leader/registry.py` -- the "two sources, one code path" discovery mechanism.
3. `leader/client_pool.py` -- how a message actually reaches an agent, and how its
   failure comes back as data.
4. `leader/modes/base.py`, `leader/executor.py`, `leader/server.py` -- the leader's own
   A2A server, built around the still-minimal `Mode` boundary.
5. `leader/card_import.py` and `cli.py`'s `agent add` command -- how an external agent
   gets into `config/registry.yaml` in the first place.
6. `tests/test_registry.py`, `test_client_pool.py`, `test_leader_server.py`,
   `test_agent_add.py` -- in that order, following the same build-up this milestone did.
