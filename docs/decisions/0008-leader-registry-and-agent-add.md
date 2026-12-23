# ADR-0008: Leader registry, card refresh, and `agent add`

- **Status:** Accepted
- **Date:** 2026-12-21
- **Related:** ADR-0001, ADR-0002, ADR-0004
- **V1 scope:** all of it. Assignment scoring itself (ADR-0004 §6) and the real `Mode`
  implementations (single, delegate) are out of scope here — see §5.

## Context

M3 builds the leader side: itself an A2A server, an allowlist of agents it may call
(the registry), a pool of A2A clients to reach them, and `agent-synedrion agent add` to
import external agents. `tests/test_architecture.py` enforces a hard red line
(AGENTS.md §3): `agent_synedrion.leader` and `agent_synedrion.agent` never import each
other. That rules out the registry "locally rebuilding" an internally-generated agent's
card by calling `agent.profile.build_profiles`/`agent.card.build_agent_card` directly —
the only way to learn an internal agent's labels and skills is the same way any other
A2A client would: fetch its card over HTTP.

## Decision

### 1. One discovery path for both internal and external agents

The registry fetches every agent's card over HTTP (`GET .well-known/agent-card.json`),
whether the agent was generated from `config/models.yaml` (internal) or imported by
`agent add` into `config/registry.yaml` (external):

- **Internal** agents: the base URL is computed, not stored — `config/models.yaml`'s
  agent ids plus `config/agent_synedrion.yaml`'s `agent_host.bind`/`port`
  (`http://{bind}:{port}/agents/{id}/`). The leader never reads `models.yaml`'s model
  fields (`litellm`, `key_env`, pricing) — only the id, to know which URL to ask.
- **External** agents: the base URL is `config/registry.yaml`'s `card_url`, entered once
  at `agent add` time.

This is simpler than two code paths, and it is also the only option the import red line
leaves: the leader cannot have privileged, in-process knowledge of an internal agent's
card that an external agent couldn't also, in principle, provide over the wire.

### 2. Refresh once at leader startup, never in the background

Every registered agent's card is (re-)fetched once when the leader starts. A card that
fails to fetch marks that agent `available: false` with a reason, and does not stop the
rest of the registry from loading — the same per-item-failure philosophy `doctor`
already uses for model reachability. No polling, no `agent refresh` command: starting
the leader again picks up any change (a new model in `models.yaml`, a new external
agent, a provider's card update). A V1, single-user, self-hosted tool restarts cheaply
enough that this is simpler than invalidation.

### 3. `agent add` labels interactively, at import time

```
agent-synedrion agent add https://example.internal/.well-known/agent-card.json
```

fetches the card, shows its name/skills/tags, then prompts for optional
`labels_add` (validated against the same `cap:`/`tier:`/`provider:`/`tool:`/`role:`
namespaces as `models.yaml`'s agents, `common.labels.validate_label`) and an optional
`token_env`, then writes one entry to `config/registry.yaml` with `trust: external`.
One command, not "import, then go edit YAML" — the user is looking at the card's own
skills right there and is in the best position to decide its labels immediately.

### 4. Refuse plain `http://` to a non-loopback host

Before ever making the request: an internal agent's URL is always loopback by
construction (computed, never user-supplied); an external agent's URL is user-supplied
and `agent add` is the one place that takes an arbitrary URL from the user and makes a
request to it. Plain `http://` to anything other than `localhost`/a loopback address is
refused outright (credentials and task content would cross the network in the clear) —
`https://` to any host, or plain `http://` only to loopback, are both fine.

### 5. The `Mode` interface exists; no concrete mode yet

`leader/executor.py` takes a `Mode` by constructor injection and calls
`mode.run(question=..., registry=..., client_pool=...)`. M3 defines only this interface.
There is deliberately no `budget` or progress-streaming parameter yet: nothing in M3
has more than one subtask to report progress on or a real budget ledger to enforce
(`leader/budget.py` is still a stub). M4, which adds `DelegateMode` (parallel subtasks,
a synthesizer, a budget cap), is what gives those parameters something real to do —
adding them now would be two unused parameters threaded through test-double code.
Likewise `common.schemas` gains no `Plan`/`SubtaskResult`/`Assignment` here: M3's
`ClientPool.send()` returns its own minimal local reply type, because nothing yet
produces a real subtask.

### 6. Auth stays bearer-only

AGENTS.md §7 already fixes this ("every request needs the shared bearer token"); this
ADR closes the roadmap's "is V1 auth bearer-only, full stop?" open question rather than
reopening it. The leader's own A2A server and its outbound calls to internal agents
share the one `AGENT_SYNEDRION_TOKEN`; calls to an external agent use that agent's own
`token_env`, if set, read at call time, never cached to disk.

## Alternatives considered

| Option | Why not |
|---|---|
| Registry imports `agent.profile`/`agent.card` to build internal cards in-process | Forbidden by the leader/agent import red line; also would make internal and external agents behave differently for no real benefit. |
| Background polling / periodic card refresh | More moving parts (a scheduler, partial-failure-mid-run semantics) for a single-user tool that's already restarted often during V1 development; revisit if long-lived `serve` sessions make staleness a real problem. |
| `agent add` only writes YAML; labeling is a manual follow-up edit | Simpler to implement, but splits one mental step (look at the card, decide its labels) into two, and across files. |
| Allow plain `http://` to any host for `agent add` | Lets a task's content and the shared bearer token for calling the agent travel in the clear; no real use case justifies it over `https://`. |

## Consequences

- ✅ One card-fetch code path for every agent, internal or external.
- ✅ A single bad agent (unreachable, bad card) never blocks the rest of the registry
  from loading.
- ✅ `agent add` is one step from "here's a URL" to "this agent is usable."
- ⚠️ The leader needs the agent host actually running and reachable at its own startup
  to pick up internal agents — there is no fallback to locally-known model config.
- ⚠️ No live update: an agent added, changed, or removed while the leader is already
  running needs a leader restart to be reflected.

## Open questions

- A local document agent as a manual, real (not automated-test) validation case for
  `agent add` — deferred, not tied to a milestone number (see roadmap).
- Should the leader eventually watch for registry/model config changes and refresh
  without a restart? Revisit once `serve` is a long-lived process (M5+).

## Amendment (2026-12-22)

M3.5 adds `serve` and the first real mode.

- **`serve` runs the agent host and the leader as two processes**, started in that order
  because the leader fetches every card at startup (§2). ADR-0002 §4 says the leader holds
  no keys; a separate process makes that true of its environment as well. `serve` removes
  every variable named in `.env` or in a `key_env` before starting the leader, except the
  shared token and the external agents' `token_env`s.
- **§5's `Mode` interface becomes `run(question=..., run=...)`.** The `QuestionRun` holds
  the registry, the client pool and the budget ledger for one question. A mode gets it
  instead of the raw client pool so that no mode can skip the limits.
- **Costs reported by agents are validated.** A negative, non-finite or non-numeric
  `cost_usd` is treated as unknown; a negative one would otherwise raise the budget cap.

## Amendment (2026-12-22, after code review)

- **The leader's environment is an allowlist.** The amendment above removed the variables
  named in `.env` or in a `key_env`. That missed a key exported in the shell for a model
  without a `key_env`: LiteLLM finds those by their usual name, so nothing in our config
  mentions them. `serve` now passes the leader only what Python needs to run, proxy and
  certificate settings, and the bearer tokens for calling agents.
- **§4 covers the whole card, every time it is fetched.** The card's own URLs decide where
  questions and tokens go, and they were not checked. Now every URL in a card must be
  `https`, or `http` on this machine, and the agent must answer on the server the user
  registered: same scheme, host and port. Otherwise the card is refused, also when the agent
  has no token, because the question itself would go there too. Cost: an agent whose card and
  API are on different servers can't be added. Redirects are not followed.
- **Requests to this machine never use a proxy.** `httpx` applies `HTTP_PROXY` to loopback
  addresses as well, which handed the shared token to the proxy.
- **Two agents can't have the same id.** The registry kept the last one, so an external agent
  whose card proposes the name of one of the user's models took its place. `agent add`
  refuses an id that is taken, and `serve`, `doctor` and `agent list` stop with a message
  that says where both are. This is a mistake in the config files, not one bad agent (§2), so
  it stops everything: the leader can't know which of the two was meant.
- **`agent add` asks for the token when the card needs one.** §3 fetches the card first and
  asks for `token_env` last, so an agent that shows its card only to somebody with a token
  could not be added. On a 401 or 403, `agent add` now asks for the variable's name and
  fetches the card again with that token, from the address the user typed and nowhere else.
  For every other agent the order is as before.
- **A card must have what the A2A spec requires.** The SDK turns any JSON object into a card
  and leaves out what it doesn't know, so `{}` was accepted. The SDK's own check for required
  fields now runs after each fetch.

## Amendment (2026-12-22, M4)

**`agent add` asks which model the external agent runs**, and requires an answer. Without it
its cost and tier can't be known, so it was always the last choice, however good it was.

- The user names the model. The card's own claim doesn't count (ADR-0004, amended after code
  review): whoever wrote it could claim anything.
- The name is looked up in LiteLLM's price map, with suggestions for a typo. The model and its
  price are stored in `registry.yaml`, because the leader doesn't use LiteLLM.
- Its tier compares that price with the user's own most expensive model. An external agent
  never changes the tier of the user's own models.
- `unknown` is a valid answer, but has to be typed. Such an agent stays `unclassified`, with an
  unknown price, and only works on subtasks (ADR-0001 amendment). Entries written before this
  amendment count as `unknown`.
- **Its cost.** If the agent reports tokens but no cost, the cost is tokens times the stored
  price, shown as an equivalent and not a bill: we don't know who pays for its calls. If it
  reports no tokens either, the cost stays unknown.

## Amendment (2026-12-23, after code review of M4.1 and M4.2)

- **An external agent can't have one of the user's own keys as its token.** `token_env` may not name
  a model's `key_env` or the shared token. The leader would hold that key, and send it to somebody
  else's server. `agent add` refuses it before it sends anything; `serve` and `doctor` refuse it in
  `registry.yaml`.
- `agent list` now also stops if a model and an external agent have the same id. Before, it only
  compared models.
- A card that can't be fetched is explained without its full address, which can have a password in it.
- `doctor` works with external agents only, like `serve`.
