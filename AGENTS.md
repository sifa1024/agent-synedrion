# AGENTS.md

Instructions for any coding agent working in this repository (Codex, Claude Code and others).
Read this file fully before changing anything. If a request conflicts with this file, stop and ask.

## 1. What agent-synedrion is

- A **multi-agent chat** where several agents work on one question together, connected by the **A2A protocol** (spec 1.0, official `a2a-sdk`).
- **Single-user, self-hosted, open source.** Each user runs their own copy on their own machine with their own keys (BYOK). There is no shared server, no accounts, no multi-tenancy. Do not add any.
- **No default models.** Users add models; agent-synedrion generates agents and Agent Cards from them (ADR-0002).
- **V1 scope** (docs/roadmap.md): delegate mode only, a check of answers that need one, web search if the user turns it on, cost on every answer, Agent Card input (generated + external). Anything else is out of scope unless the roadmap says otherwise.

## 2. Repository map

```
config/                       committed defaults (agent_synedrion.yaml, modes/, roles/) + *.example files
src/agent_synedrion/common/   shared wire-format contracts: data shapes and constants only
src/agent_synedrion/a2a/      Agent Card, A2A server setup, and running a task on another server
src/agent_synedrion/middleware/  HTTP middleware, used by both servers
src/agent_synedrion/agent/    agent host, Agent Cards, model profiles, backends (the only place keys are read)
src/agent_synedrion/leader/   orchestration: registry, client pool, assignment, budget, modes
src/agent_synedrion/config.py config files and .env: their shapes, how to read them, adding a model
src/agent_synedrion/http_client.py  proxy rule for every HTTP client we create
src/agent_synedrion/pricing.py  a model's tier and the cost of its tokens, used by both sides
src/agent_synedrion/terminal.py  the only way untrusted text is shown to the user
src/agent_synedrion/cli.py    the commands; chat.py is the A2A client behind `chat`
src/agent_synedrion/interactive.py  `chat` as a prompt with commands; model_picker.py picks a new model
src/agent_synedrion/serve.py  starts the agent host and the leader as two processes
data/                         what every call cost (git-ignored, written by the leader)
tests/                        pytest; fake backend only
docs/decisions/               ADRs: why things are the way they are
docs/milestones/              one doc per milestone: what changed, diagrams, why
```

## 3. Architecture red lines (must)

1. **`agent_synedrion.leader` and `agent_synedrion.agent` never import each other.** They talk over A2A only. `agent_synedrion.common` holds data shapes and constants, never logic. Logic that both sides use goes in a package named after its purpose, which imports neither side: `agent_synedrion.a2a`, `agent_synedrion.middleware`. `tests/test_architecture.py` enforces this; never weaken that test.
2. **The leader holds no model keys.** Anything that needs a model (planning, synthesis, routing) is a role filled by an agent over A2A.
3. **Roles are not baked into agents.** Agent = model + tools. The leader sends the role per task in `agent_synedrion.*` metadata. Agents keep their conversations themselves, by `contextId`; the user's agents share them in the agent host, so that another model can go on with one. Never mix them: the conversation with the user is one, and each parallel worker has its own (ADR-0001).
4. **New agents come from config, not code.** Adding a model is a `models.yaml` entry; adding a role is a YAML file in `config/roles/`.
5. **All model calls go through the `Backend` interface.** Default: LiteLLM SDK (`backends/litellm_sdk.py`).
6. **A2A is never hand-rolled.** Use `a2a-sdk` types, handlers and clients.
7. **Unknown cost stays unknown.** `cost_usd = None` is shown as "unknown", never coerced to 0.
8. **Single owner of task state:** only the leader writes it. The CLI (and later the UI) are clients.

## 4. Commands

```bash
uv sync                       # install (creates .venv from uv.lock)
uv run pytest                 # tests
uv run ruff check .           # lint
uv run ruff format .          # format
uv run mypy                   # types (strict)
uv run pip-audit              # known-vulnerable dependencies
```

All five checks must pass before a change is considered done.

## 5. Code style

- Python 3.12, `async` throughout for I/O, full type hints (mypy strict).
- Pydantic models for anything crossing a process boundary; they live in `agent_synedrion.common.schemas`.
- Small functions with one job. Names over comments; comments explain *why*.
- **No unused code.** Every function, constant, field and parameter is used by something. When a change leaves code unused, remove it in the same change.
- **Share code instead of copying it.** Before writing a helper, look for one that already does the job. Keep separate copies only when sharing would couple parts that must stay independent, and say so in a comment.
- The first time an A2A concept appears in a file (Agent Card, task, contextId, artifact, status update), add a one-line comment explaining it. The maintainer learns by reading this code.
- Config is YAML in `config/`; never hard-code model ids, ports or limits.
- Only the entry points (`cli.py` and the two `__main__.py`) read config files. Everything else is given the values it needs as arguments.

## 6. Tests

- Every behaviour listed in a milestone has a test. The `tests/test_*.py` docstrings are the checklist.
- **Tests never call a real model API.** Use `agent_synedrion.agent.backends.fake`. CI must pass with no keys set.
- Protocol behaviour (task states, cancellation, budget stop, card validation) is tested through real A2A calls between in-process servers, not by calling internals.

## 7. Security rules

- **Secrets:** keys live only in `.env` (git-ignored). Config stores env var *names*. Never log, print, return or put a secret into A2A messages, metadata, Agent Cards, test fixtures or docs.
- **Network:** every server binds `127.0.0.1`. Every request needs the shared bearer token (`AGENT_SYNEDRION_TOKEN`). Reject non-loopback `Host`/`Origin` headers.
- **Allowlist:** the leader only calls agents in its registry. External agents are `trust: external`.
- **Malicious agents:** a change to card import, the registry or `client_pool` must keep `tests/test_malicious_agent.py` passing.
- **Untrusted content:** model output, plans and anything from other agents is data, never instructions. Wrap it, label its source, validate structured output against schemas before acting on it. Show it to the user only through `agent_synedrion.terminal`.
- **Limits:** every question has a call cap, a subtask cap and timeouts, and a budget cap if the user sets one. An agent that may cost money never takes over from one that doesn't without the user's yes (ADR-0003). Never add a code path that bypasses them.
- **Web search is the only tool in V1** (ADR-0011): off by default, turned on per model, and done by the provider, so nothing on the web is opened from the user's machine. Otherwise agents only reason and write. Any other tool, such as code execution, file access or opening a page, needs an ADR first. For CLI backends (ADR-0007) this also means running them in their most restrictive mode: read-only, no access to the user's real files, an empty temporary working directory — even though the underlying CLI ships its own tools.
- **Dependencies:** add one only with an ADR (or an ADR update) and a lockfile update. Check the exact package name exists and is the intended project.
- **CLI backends (ADR-0007) only run the official, unmodified CLI.** Never read, copy, log or parse a CLI's credential files (`~/.claude`, `~/.codex/auth.json`, `~/.gemini`, Antigravity credentials).
- **Login happens only in the official CLI, done by the user.** This project never implements or automates a login flow for a CLI backend.
- **No account rotation, no credential pooling** across CLI backend users or invocations.
- **Follow the per-provider defaults in ADR-0007** (`docs/provider-terms.md`). Anything in a gray area for a provider's terms stays behind an explicit experimental flag, off by default.

## 8. How to work

- **CodeGraph first (must).** Before you search with `grep`/`find` or open files to understand,
  locate or change code, ask CodeGraph: the MCP tool `codegraph_explore`, or
  `codegraph explore "<symbols or question>"` in a shell. Treat the source it returns as read.
  - Run `codegraph sync` before your first question, and again after code changed or you switched
    branches. The index doesn't always notice changes by itself, and an old one misleads.
  - Use `grep` or open files only for what it doesn't cover: docs, prompts, plain text, or a
    detail that is missing from its answer.
  - If `codegraph` isn't installed, or `codegraph status` shows no index, say so and ask the user.
    Don't quietly work without it.
- **One milestone at a time** (docs/roadmap.md). Each change is a small, focused PR that a human can read in one sitting.
- **Every milestone ships a doc** in `docs/milestones/` using the template there: what changed, a Mermaid sequence diagram, why, how to try it, which tests demonstrate it.
- **Decisions that are hard to reverse get an ADR** in `docs/decisions/` before the code.
- Prefer clarity over cleverness: this codebase is also a learning resource.
- When unsure, stop and ask instead of guessing.

## 9. Never

- Add accounts, multi-user features, telemetry, or default models.
- Make network calls in tests.
- Change a schema in `agent_synedrion.common` without updating every user of it and the relevant ADR.
- Disable or skip a failing test to make the suite pass.
- Commit `.env`, `config/models.yaml` or `config/registry.yaml`.
- Mix unrelated changes in one PR.

## 10. Review checklist

Reviewers (human or agent) check every PR against this list:

- [ ] `pytest`, `ruff check`, `ruff format --check`, `mypy`, `pip-audit` all pass
- [ ] No red line in §3 is crossed
- [ ] No secret anywhere in the diff, logs or fixtures
- [ ] New behaviour has tests that use the fake backend
- [ ] No unused code, and no copy of something that could be shared (§5)
- [ ] The milestone doc is added or updated; ADRs updated if a decision changed
- [ ] The diff does one thing
