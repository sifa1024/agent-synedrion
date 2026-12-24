# ADR-0004: Model tiers, labels and role assignment

- **Status:** Accepted (amended 2026-12-21, 2026-12-22, 2026-12-23)
- **Date:** 2026-12-15
- **Related:** ADR-0001, ADR-0002, ADR-0003, ADR-0005, ADR-0007
- **V1 scope:** §1–§6 without the `tier_preferred` term (effort presets are V2). Weights come from `config/agent_synedrion.yaml`. Multi-role rules (judge/producer conflict, reuse and capacity penalties) are V2.

## Context

Modes must put the right agent in the right role. A STORM expert cannot research without a search tool; a synthesizer should be strong; a debate benefits from different providers. Users bring arbitrary sets of models (ADR-0002), from one local model to a dozen frontier APIs, so assignment must work for any set, and it must be explainable ("why did this model play the critic?").

## Decision

### 1. Model profile

For each model, agent-synedrion builds a profile from LiteLLM's model metadata (`get_model_info`), then applies any overrides from `models.yaml`:

- **price:** input and output cost per token
- **context:** maximum input tokens
- **capability flags:** function calling, reasoning, vision, structured output (response schema)
- **provider**

### 1a. Pricing precedence

Three sources can supply a model's price, tried in this order, and `pricing_source`
records which one won:

1. **`pricing`** in `models.yaml` — a manual override, in USD per 1M input/output
   tokens. Always wins; the user said so explicitly.
2. **`pricing_ref`** — a LiteLLM model key to price *this* model as, for when the
   configured `litellm` string isn't a real LiteLLM model id (every CLI backend,
   ADR-0007: `codex_exec`, `acp`, `claude_print` report a model that LiteLLM has never
   heard of under that exact string).
3. **`litellm`** — look the model's own `litellm` string up directly in LiteLLM's price
   map, as before.

When none of the three resolves a price, `price_reason` says why
(`not_mapped`: LiteLLM has no entry for that string; `missing_provider_prefix`: the
string has no `provider/` prefix and none could be inferred, e.g. a typo like
`gemini-4-Neon`; `mapped_without_price`: LiteLLM knows the model but ships no price for
it; `lookup_error`: anything else, surfaced rather than silently swallowed), and
`price_suggestions` offers up to 3 close matches from LiteLLM's own map — suggestions
only, never applied automatically.

A price from any of the three sources feeds both §2's tiering *and* the actual cost
figure `LiteLLMBackend` reports per call (via `custom_cost_per_token`, overriding
LiteLLM's own lookup) — a manual or `pricing_ref` price isn't cosmetic for tiering alone.

**LiteLLM's own price map is pinned to the bundled copy**
(`LITELLM_LOCAL_MODEL_COST_MAP=True`), not fetched remotely: fast, offline, and
deterministic — the same `models.yaml` always tiers the same way on the same machine.
The trade-off is a price that only updates when LiteLLM itself is upgraded, which is
an acceptable staleness window against "the same model silently changes tier between
two runs because a remote fetch happened to succeed or fail."

### 2. Tier: a relative ranking by price

> The split into thirds below was replaced on 2026-12-22 by a share of the highest price;
> see "Tiers follow the price gap" at the end. The rest of this section still applies.

```
blended_price = (3 × input_price + 1 × output_price) / 4      # USD per 1M tokens
```

The 3:1 weighting is the common way to blend prices, and it fits multi-agent turns, which read much more than they write.

- Models with a known price above 0 are sorted by `blended_price` and split into thirds: `frontier` (most expensive), `standard`, `fast`.
  - 1 paid model → `standard`. 2 paid models → `frontier` + `fast`.
- Price 0 → `local`.
- Unknown price → `unclassified` until the user sets a price or a tier.
- The user can override any tier in `models.yaml`.

**Why relative:** fixed price thresholds go stale as prices fall. Ranking within the user's own set always gives a usable spread.

**Known limitation:** price is only a proxy for capability. In late 2026, for example, Gemini 4 Hydrogen was cheaper than Gemini 4 Argon yet scored higher on some public indices. Manual overrides exist for exactly this; see also Open questions.

### 3. Labels

Labels are `namespace:value` strings.

| Namespace | Source | Examples |
|---|---|---|
| `cap:` | derived from model metadata | `cap:tools`, `cap:reasoning`, `cap:vision`, `cap:json`, `cap:long-context` (≥ 200k input tokens) |
| `tier:` | §2 | `tier:frontier`, `tier:standard`, `tier:fast`, `tier:local`, `tier:unclassified` |
| `provider:` | model metadata | `provider:gemini`, `provider:openai`, `provider:ollama` |
| `tool:` | the agent's configured tools | `tool:web-search` |
| `role:` | user, or role-library defaults | `role:critic`, `role:researcher`, `role:writer`, `role:moderator`, `role:synthesizer` |

`role:` labels mark suitability, not obligation: a model tagged `role:critic` is preferred for critic slots, but untagged models can still fill them.

### 4. Labels travel in the Agent Card

agent-synedrion writes each agent's labels into its Agent Card as skill `tags`. The leader reads tags only; it never inspects model configuration. Built-in and external A2A agents are therefore handled by the same code. An external agent without tags counts as `tier:unclassified` and only fills slots with no requirements, until the user labels it.

### 5. Modes declare slots

Each mode declares the slots it needs. `requires` lists only what a role cannot work without; everything else goes in `prefers`.

```yaml
# modes/debate.yaml
slots:
  - { role: debater,     count: 2..4, requires: [],                prefers: [cap:reasoning] }
  - { role: critic,      count: 1,    requires: [],                prefers: [cap:reasoning, role:critic] }
  - { role: synthesizer, count: 1,    requires: [],                prefers: [tier:frontier] }

# modes/storm.yaml
slots:
  - { role: moderator,   count: 1,    requires: [],                prefers: [cap:reasoning] }
  - { role: expert,      count: 2..5, requires: [tool:web-search], prefers: [] }
  - { role: writer,      count: 1,    requires: [],                prefers: [cap:long-context, tier:frontier] }
```

Ranged counts are resolved from the effort preset's `team_size` (ADR-0003).

### 6. Assignment algorithm

```mermaid
flowchart TD
    A[Question + mode + effort] --> B[Build candidates per slot:<br/>agents whose labels include all 'requires']
    B --> C{Any slot with<br/>no candidates?}
    C -- yes, required slot --> X[Stop: tell the user which label is missing]
    C -- yes, optional slot --> D[Drop that slot]
    C -- no --> E[Order slots by scarcity:<br/>fewest candidates first]
    D --> E
    E --> F[For each slot: score candidates]
    F --> G[Pick the highest score<br/>tie-break by agent id]
    G --> H[Record team + scores in task metadata]
```

**Step by step:**

1. **Filter.** A slot's candidates are the agents whose labels include every `requires` label.
2. **Order by scarcity.** Fill the slot with the fewest candidates first, so a constrained slot is not starved by an easy one.
3. **Score** each candidate for the slot:

   ```
   score = Q(tier) − λ · cost + μ · diversity + ν · prefers_matched + τ · tier_preferred
   ```

   | Term | Meaning |
   |---|---|
   | `Q(tier)` | frontier 1.0, standard 0.6, local 0.4, fast 0.3, unclassified 0.3 (configurable) |
   | `cost` | the candidate's blended price normalised to 0..1 across the user's models; local = 0; unknown = 1 (cautious) |
   | `diversity` | 1 if the candidate's provider is not yet in the team, else 0 |
   | `prefers_matched` | fraction of the slot's `prefers` labels the candidate has |
   | `tier_preferred` | 1 if the candidate's tier is in the effort preset's `preferred_tiers`, else 0 |

   λ comes from the effort preset (λ = 0 at `max`). μ, ν and τ are global defaults in config.
4. **Pick greedily.** Take the highest score; break ties by agent id so the same inputs always give the same team. One agent may fill several slots (ADR-0001); the `diversity` term already pushes the team toward different providers when they exist.
5. **Record.** Store the team and each pick's score breakdown in task metadata, so the UI can show who played what, and why.

**Fallbacks:** a required slot with no candidate stops the run with an actionable message, for example: "STORM needs an agent with `tool:web-search`. Enable web search on one of your models." An optional slot with no candidate is dropped and noted in the UI.

## Alternatives considered

| Option | Why not |
|---|---|
| Fixed price thresholds for tiers | Go stale as prices change. |
| Public benchmark scores as the main signal | External dependency, lags new models, and benchmarks may not reflect these roles. Possible later as an optional input. |
| Let an LLM pick the team | Not explainable or reproducible, and it costs a call before every question. |
| Exhaustive search for the best team | Overkill for single-digit slot counts; greedy by scarcity is predictable and easy to read. |

## Consequences

- ✅ Works for any set of models, from one to many.
- ✅ Explainable: every pick has a score breakdown.
- ✅ Deterministic: the same models, mode and effort give the same team.
- ✅ External A2A agents join through the same tags.
- ⚠️ Price is an imperfect proxy for quality; overrides need occasional attention.
- ⚠️ Weights (μ, ν, τ and the `Q` values) are guesses until tuned on real questions.

## Open questions

- **Learning from outcomes:** adjust a model's `Q` from evidence, such as how often its points survive the critic and the synthesizer.
- **Optional benchmark import:** let users load public index scores to refine `Q`.
- **Hard diversity constraints:** see ADR-0001.

## Amendment (2026-12-21)

Two clarifications, prompted by designing ADR-0007 (CLI backends) and the per-task
usage log. The Decision above still stands; this section only sharpens what "price" and
"cost" mean once CLI backends exist and usage is actually measured.

**Tiers also cover CLI backends.** §1-§2's relative-price tiering is not API-only: for a
CLI backend (ADR-0007), the user still declares which model is running underneath, and
that model's API list price is still what ranks it into a tier. A CLI agent is not
exempt from tiering just because no API bill is generated for it.

**The `cost` term in §6's score means cost *per task*, not price per token.** A model
that is cheap per token but needs many tokens to finish a task can cost more for that
task than an expensive-per-token model that finishes it in few. §6's `cost` term should
be read, and eventually computed, as a per-task figure, not the blended per-token price
used for tiering in §2 — those are related but not the same number.

This has three implementation consequences, none of them optional for V1:

- **V1:** every question logs per-task usage locally as JSONL in a git-ignored data
  directory: model, backend, mode, slot/role, tokens in/out, cost (or equivalent cost
  for CLI backends, ADR-0007), latency, and outcome. No secrets, and no prompt text by
  default.
- **V1.1:** the eval harness (ADR-0005's baseline, roadmap V1.1) aggregates that log
  into an average cost per task, per model, per task category. Assignment (§6) uses this
  average when it exists; otherwise it falls back to the §2 list-price proxy, as today.
- **V2+ (open, not decided):** an online "similar task" memory — estimate a new
  question's likely cost from similar past tasks before running it. Deferred: it needs a
  working notion of task similarity, has a cold start with no data, and goes stale as
  models change over time. Tracked in the roadmap's Open Decisions, not designed here.

## Amendment (2026-12-22)

§6's score needs each candidate's price, but §4 says the leader sees only the Agent Card,
and the card carried only a tier (M3.5).

**The card carries the price**, as an A2A extension
(`urn:agent-synedrion:extension:pricing:v1`, with `input_per_mtok` and `output_per_mtok`).
A card without it, or with an invalid one, has an unknown price. This is the normal case
for external agents.

**`cost` is the blended price divided by the highest blended price** among the available
agents. As in §6, `tier:local` counts as 0 and an unknown price as 1.

**`tier: local` without a price means a price of 0.** Ollama models already got 0 from
LiteLLM, but LM Studio, vLLM or any other OpenAI-compatible local server got the tier and
kept an unknown price, so they would have scored as the most expensive option. Declaring
`tier: local` is the user saying the model runs on their own machine, so this is not
unknown cost turned into 0. §1a's precedence becomes `pricing`, `pricing_ref`,
`tier: local`, then the `litellm` lookup. It comes before the lookup because a local copy
of an open model can share its id with a hosted, paid one. A local server the user has not
declared stays unknown, and `doctor` suggests `tier: local`.

**Tiers follow the price gap, not the position in a list** (replaces §2's split into
thirds). Each model's blended price is compared with the highest one:

| Price, as a share of the highest | Tier |
|---|---|
| 60% or more | `frontier` |
| 30% to 60% | `standard` |
| under 30% | `fast` |

Splitting a sorted list into thirds always produced a spread, whether or not there was one:

- Two models at the same price became `frontier` and `fast`, decided by their order in
  `models.yaml`. So did three: one of each.
- A single paid model was `standard`, so next to a local model it lost: `Q` 0.6 minus its
  cost 0.5 is below the local model's 0.4. The leader sent questions to the local model.

Now the same price always means the same tier, and adding a cheaper model never changes
the others. It is still relative, so §2's reason for not using fixed prices holds. The two
cutoffs are a judgement: with LiteLLM's prices they split today's large / medium / small
line-ups (Opus 5, Sonnet 5.5, Haiku 4.5; Gemini 3.1 Pro, 3.6 Flash, 3.1 Flash-Lite) into
three tiers, and avoid the common price ratios 1/2, 1/3 and 1/4.

Known limitation: one extremely expensive model pushes all the others down to `fast`. A
model with its own `tier:` in `models.yaml` is left out of the comparison, so setting one on
the expensive model restores the others.

## Amendment (2026-12-22, after code review)

**The user's labels win, and an external card doesn't grade itself.** §4 has the leader read
every agent's tags the same way. But `tier:`, `provider:` and the price decide how often an
agent is picked, and an external card is written by somebody else: claiming `tier:frontier`
and a price of 0 was enough to be sent every question.

- From an external card, `tier:` and `provider:` tags and the price are ignored. The user sets
  the first two with `labels_add`; without a tier the agent is `unclassified`, and its price
  counts as unknown. Its other tags, such as `role:` and `cap:`, still count.
- A `tier:` or `provider:` in a model's own `labels_add` replaces the derived one. Before, the
  agent got both, and which one counted depended on the alphabet.

**A price of 0 no longer means `local`** (replaces §2's "Price 0 → `local`"). LiteLLM reports
a missing price as 0, so hosted models it has no price for became `tier:local` and free. A
model is `local` if it is an Ollama model or has `tier: local` in `models.yaml`; both are
priced at 0. For every other model:

- **No price in LiteLLM's map: unknown**, so `unclassified`, and each call's cost is unknown.
  Exception: when LiteLLM can still work out a cost above 0 for a call, because the model is
  priced in another way than per token, that cost is used.
- **A listed or configured price of 0: `fast`**, with a cost of $0. It is free, but it is
  still somebody else's server.

## Amendment (2026-12-22, M4)

**Easy subtasks go to cheap models.** §6 gives every slot the best score, so with Opus, Sonnet
and Haiku all three workers were Opus: about 5 times the price of one answer, and the "cheap
models handle easy subtasks" of ADR-0005 never happened.

- The planner marks each subtask `easy` or `hard`. Without a valid mark it is `hard`.
- For a hard subtask the score is unchanged. For an easy one the `Q(tier)` term is left out, so
  the cheapest suitable agent wins.
- The user never has to mark anything.

Estimated cost of one question, with assumed token counts and without reasoning tokens (one
Opus answer: $0.040):

| Question | Team | Cost |
|---|---|---|
| Easy | planner, one cheap worker | $0.021 |
| Hard, not worth splitting | planner, one strong worker | $0.053 |
| Broad: one hard part, two easy | planner, three workers, synthesizer | $0.13 |

**LiteLLM's `complexity_router` was considered** for judging difficulty: it is free, local and
needs no proxy. It scores English keywords, though. "Design a distributed database across three
regions..." is in its hardest class in English and in its easiest in Chinese, and a hard
question without technical words is easiest in both. Its other classifiers cost a model call,
which the planner already is.

**The usage log is `data/usage.jsonl`, one line per call.** It has everything the 2026-12-21
amendment lists except the backend: the leader writes it, and doesn't know which backend an
agent uses. `agent_id` says which entry of `models.yaml` it was, and `billed` whether a
subscription paid. Reasons for failures are left out: they can repeat what the user wrote.

**`diversity` counts the whole team.** The planner is picked before the plan exists and the
workers after it, and the second pick used to start again without knowing the first.

## Amendment (2026-12-22, M4, labels)

- **New label namespace `billing`** (§3). `billing:subscription` means that calls are paid by a
  subscription and don't cost extra. What it is for: ADR-0003's amendment of the same date.
- **A single paid model is `frontier`**, not `standard` as in §2. It follows from comparing with
  the highest price, but was not written down.

## Amendment (2026-12-22, M4, the main agent decides)

The main agent now answers easy questions itself (ADR-0005, amendment of the same date). In the
cost table above, "Easy" and "Hard, not worth splitting" become one call to the main agent, about
the $0.040 of one Opus answer. Easy questions with long answers cost more than with a cheap
worker ($0.021), hard ones less ($0.053). It is one call instead of two, so it is also faster.
Someone who wants the cheap way chooses a cheaper main agent. Within a question that is split,
easy subtasks still go to cheap models.

## Amendment (2026-12-23, M4.1, the user's table)

**The user can say which models do which kind of work. The formula fills in the rest.** The
score in §6 knows prices and labels. It doesn't know that one of the user's models writes better
code than another. The user may.

`assignment.pins` already named one agent per role. Its value can now be a list:

```yaml
pins:
  researcher: my-gemini
  programmer: [my-opus, my-gpt]
```

- **The subtasks of a role take turns**, in the order of the list: with two agents, the first and
  the third subtask go to the first one. Each question starts at the beginning. Agents that are
  not available, or lack a label the subtask requires, are left out.
- **If an agent fails, the next one in the list takes over**, and after the last one whoever has
  the best score in §6. The user is told who took over, and why.
- **Difficulty doesn't matter for a role in the table.** Easy or hard only changes the score.
- **A role without an entry uses the formula**, as before.
- **A role or an agent that doesn't exist is a config error**: `serve` and `doctor` say so
  before anything is started or paid for. `doctor` also shows the table.

Two rules stay as they are:

- **Naming an agent in the table is not a yes to paying for it in place of a free one.** If it
  would take over from an agent that costs nothing, the user is asked first (ADR-0003).
- **`main` and `answerer` are never replaced silently at the start** (ADR-0001, M4). If none of
  the agents listed for them is available, the question fails and says so. For a subtask that
  would throw away the rest of the team's work, so there the formula steps in, with a note.

## Amendment (2026-12-23, after code review of M4.1 and M4.2)

**A slot has no `count`** (§5). Nothing read it: `single` fills one slot, and in `delegate` the main
agent decides how many workers there are. A setting that does nothing misleads whoever edits it. The
first mode with a team size of its own brings it back. For the same reason a role has no `function`.

## Amendment (2026-12-24, M4.7)

**`diversity` of a worker is 1 if its provider isn't the main agent's** (for workers, replaces "not yet in
the team"). The main agent reviews what they make, and a model overlooks more in work of its own kind
(ADR-0006, amendment of the same date). Everybody else is scored as before.

## Amendment (2026-12-24, M4.9)

**Slots are filled in the order they are given** (replaces step 2 of §6, "order by scarcity"). The order
made no difference: one agent can fill any number of slots, so nobody takes an agent away from another
slot. Workers are scored against the main agent's provider (amendment above), the main agent and the
verifier are chosen one at a time. If a mode ever limits how often one agent can be used, scarcity comes
back with it.

**`requires` is only for what `role` can't say.** The main agent is no longer offered a `role:` label if
there is a role file of that name: it names the role in `role`, and agents with that label are already
preferred for it (§3). As a hard requirement it only made plans impossible.

**A combination of labels that no single agent has is a mistake in the plan**, and goes back to the main
agent once, like any other. Before, each label was checked alone: `role:researcher` from one agent and
`tool:web-search` from another passed, and then the whole question failed. After a no to paying
(ADR-0003), agents that may cost money don't count here.
