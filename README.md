# agent-synedrion

Formerly named agora.

A self-hosted chat where several AI agents work on your question together, connected by the [A2A protocol](https://a2a-protocol.org). Bring your own models.

> **Status: pre-alpha (milestone M4.8).** You can ask questions in an interactive terminal, and one agent or a team answers them, with their cost. See [docs/roadmap.md](docs/roadmap.md).

## Seven ideas

- **Model**: what thinks. You add your own (any provider LiteLLM supports, or a local model). agent-synedrion ships with none.
- **Mode**: how the team works. **delegate**: the main agent answers itself, and hands out work only if a part needs something it doesn't have, such as web search, if you ask for a team, or if the answer is too long to write in one go ([why](docs/decisions/0005-single-mode-and-auto-escalate.md)). It reviews the results, sends faulty ones back once to who wrote them, and answers. **single**: the best agent answers, and can't hand out anything. The default is delegate as soon as you have two agents.
- **Role**: what kind of work a part is: `programmer`, `researcher` or `worker`. The main agent names it; your own table says which of your models does it (`assignment.pins` in `config/agent_synedrion.yaml`). For a role you leave open, easy parts go to cheap models and hard ones to strong models.
- **Check**: an answer where one mistake spoils the rest, such as a design, code or a calculation, goes to another model first, best from another provider. It looks for faults, and the main agent repairs them.
- **Web search**: off until you add `tools: [web-search]` to a model that runs through Claude Code or Codex. The provider searches; no page is opened from your machine. Words from your conversation can end up in a search ([ADR-0011](docs/decisions/0011-web-search.md)).
- **Context**: agents remember the conversation, so you can ask follow-up questions. If a model fails or runs out of quota, another one goes on with the same conversation, and you are told. If that could cost you money and the first one didn't, you are asked first.
- **Cost**: every answer shows what it cost, broken down by agent.

## Quick start

```bash
uv sync
cp .env.example .env                                # set AGENT_SYNEDRION_TOKEN, and a key if a model needs one
cp config/models.yaml.example config/models.yaml    # add at least one model
uv run agent-synedrion doctor                       # can each model be reached? is its price known?
uv run agent-synedrion serve                        # leave this running
uv run agent-synedrion chat                         # in another terminal; Ctrl-C stops an answer
```

In `chat`, Enter sends and `\` with Enter starts another line. `/help` lists the commands: `/model` chooses the main agent, `/model add` adds a model from what your logins and keys offer, `/usage` shows how much of your subscriptions is used, `/cost` what the conversation has cost.

`chat --main <agent id>` chooses the main agent, `chat --mode single` does without a team, `chat --check` has the answer checked (`--no-check`: never), and `chat --budget 3` stops a question at $3. Without it there is no limit on money, only on the number of calls and the time; `limits.budget_cap_usd` in `config/agent_synedrion.yaml` sets one for every question. Calls paid by a subscription don't count towards it.

A model can be an API model, a model on your own machine, or one you reach through Claude Code or Codex, signed in with your own account; `config/models.yaml.example` shows each. For those two, costs are shown as an equivalent API cost. Check for yourself that your plan's terms allow what you do with it; [docs/provider-terms.md](docs/provider-terms.md) has what we found.

## For contributors and coding agents

- [AGENTS.md](AGENTS.md): the rules for working in this repository
- [docs/architecture.md](docs/architecture.md): how the pieces fit
- [docs/decisions/](docs/decisions/): why things are the way they are
