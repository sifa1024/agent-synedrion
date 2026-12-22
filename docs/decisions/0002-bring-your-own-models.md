# ADR-0002: Bring your own models — no defaults, simple onboarding, cost on every answer

- **Status:** Accepted
- **Date:** 2026-12-15
- **Related:** ADR-0001, ADR-0003, ADR-0004
- **V1 scope:** §1–§6 and §8. Deferred to V1.1: demo mode (§7) and the optional `litellm-proxy` backend (§3).

## Context

agent-synedrion is open source, single-user and self-hosted: each user runs their own copy with their own keys (BYOK). We want:

- **Vendor neutrality:** no model, provider or key is assumed.
- **A first run measured in minutes**, not an afternoon of YAML.
- **Cost transparency:** a multi-agent answer can cost many times a single chat reply, so the user must see what each answer cost.

LiteLLM already solves "many providers, one API". It also ships a model metadata map (per-token prices, context windows, capability flags) and `completion_cost()`, which computes the cost of a call from its response.

## Decision

### 1. No default models

The code ships no model IDs as defaults. A model exists only after the user adds it. (Roles, modes and effort presets ship with defaults; models do not.)

### 2. Users add models; agent-synedrion builds agents

```yaml
# config/models.yaml — written by `agent-synedrion init`, editable by hand
models:
  - id: gemini-main                 # local alias used everywhere else
    litellm: gemini/<model-id>      # the model id shown by your provider
    key_env: GEMINI_API_KEY         # the NAME of the env var, never the key
  - id: local
    litellm: ollama/<model-name>
    # optional overrides when LiteLLM metadata is missing or wrong:
    pricing: { input_per_mtok: 0, output_per_mtok: 0 }
    labels_add: [role:critic]
  - id: codex-cli
    litellm: codex-exec-label        # a CLI backend's own id, not a real LiteLLM model (ADR-0007)
    pricing_ref: openai/gpt-5-codex  # which LiteLLM price entry stands in for tier + equivalent cost
```

From this file agent-synedrion generates one agent per model, with its Agent Card (ADR-0001). Users never hand-write an Agent Card. Importing an external A2A agent by card URL is an advanced feature (level 3 below).

### 3. LiteLLM is embedded; the proxy is optional

- **Default backend:** the LiteLLM Python SDK inside the agent host. No extra service to run.
- **Optional backend:** point agent-synedrion at an existing LiteLLM proxy (`backend: litellm-proxy`, `base_url: …`) for users who already run one and want its budgets, virtual keys and dashboard.

### 4. Keys live only where models are called

- Config files store env var *names*, never values. Values come from `.env`, which is git-ignored.
- Only agent hosts read keys. **The leader holds no keys.** Everything that needs a model, including synthesis and mode routing, is a role filled by an agent over A2A.
- Keys never appear in A2A messages, task metadata, Agent Cards, logs or the UI.

### 5. Cost on every answer

- After each model call, the agent computes cost with `litellm.completion_cost()` and attaches `usage` and `cost_usd` to its A2A task metadata.
- The leader sums cost per answer and per agent. The UI shows the total under each answer, with a per-agent breakdown on demand.
- If a model has no known price, cost is shown as **unknown**, never as $0, and the user is told how to add pricing in `models.yaml`. `agent list`/`doctor` also say *why* it's unknown (`price_reason`: `not_mapped`, `missing_provider_prefix`, `mapped_without_price`, `lookup_error`) and suggest up to 3 close matches from LiteLLM's own price map — suggestions only, never a silent rewrite of what the user configured.

### 6. Progressive onboarding

| Level | What the user does | What they get |
|---|---|---|
| 0 | `agent-synedrion init` with one key, or Ollama running | The full product; one model plays every role |
| 1 | Add more models | Cross-provider teams |
| 2 | Edit roles, labels, tools | Custom teams |
| 3 | Add external A2A agents by card URL | Third-party agents join the team |

What `agent-synedrion init` does:

1. Detect provider keys in the environment and probe for a local Ollama.
2. For each detected provider, list the models that key can actually use (the provider's model-list endpoint where one exists; manual entry otherwise). These are suggestions only; nothing is pre-selected.
3. Show each chosen model's derived tier and labels (ADR-0004) and let the user correct them.
4. Write `config/models.yaml`.

`agent-synedrion doctor` makes one minimal call per model and reports: reachable, price known, labels. The price map LiteLLM is using (`LITELLM_LOCAL_MODEL_COST_MAP` is pinned — see ADR-0004 "Pricing precedence") is reported once per run, so price changes are never a surprise between runs on the same machine.

### 7. Demo mode without keys

`agent-synedrion demo` replays recorded conversations through the real A2A stack using the fake backend, so a visitor can watch a debate in the UI before adding any key.

### 8. How the product explains itself

Concepts are disclosed progressively, like the setup:

- **Level 0–1 (README):** **Model** — what thinks. **Mode** — how the team works (debate, delegate, research). **Effort** — how hard the team tries (ADR-0003).
- **Level 2 (docs):** **Agent** — a model with tools, reachable over A2A. **Role** — a part an agent plays in one question.

Cost is taught by showing it under every answer, not by documentation.

## Alternatives considered

| Option | Why not |
|---|---|
| Ship a default provider and model | Breaks neutrality, risks surprise bills, goes stale quickly. |
| Require a LiteLLM proxy | One more service to run before the first answer. Kept as an option. |
| Users write Agent Cards directly | Exposes a protocol detail as a config format; easy to get wrong. |

## Consequences

- ✅ Vendor-neutral with no surprise defaults; one key is enough.
- ✅ The leader is pure orchestration and holds no secrets.
- ✅ Every answer carries its cost.
- ⚠️ The first real answer needs at least one key or a local model (demo mode softens this).
- ⚠️ Cost accuracy depends on LiteLLM's price map; brand-new models may need manual pricing.
- ⚠️ Model-list endpoints differ per provider, so `agent-synedrion init` needs per-provider code paths.

## Amendment (2026-12-22, after code review)

**A `key_env` that isn't set is an error** (§4). The call fails and names the variable.
Before, LiteLLM fell back to the provider's usual variable, so a call could be paid with a key
the user had not chosen. An entry without `key_env` still uses the usual variable.

**`.env` is read with `python-dotenv`** (§4), now a direct dependency. It was already
installed, because LiteLLM needs it. Our own ten-line parser kept quotes as part of a key,
ignored `export` lines, took a comment for part of the value, and used the first of two lines
for the same variable where every other tool uses the last. Its `${...}` expansion is off: a
key may contain those characters.

| Option | Why not |
|---|---|
| Fix our own parser | It would grow into a second `python-dotenv`, with its own mistakes. |
| Let LiteLLM load `.env` (it does so when imported) | It expands `${...}`, and the leader and `chat` read `.env` without LiteLLM. |
