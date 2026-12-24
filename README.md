# agent-synedrion

Formerly named agora.

A self-hosted chat where several AI agents work on your question together, connected by the [A2A protocol](https://a2a-protocol.org). Bring your own models.

> **It works up to milestone M4.9, and we are not taking it further.** You can ask questions in an interactive terminal, and one agent or a team answers them, with their cost. Other tools already have what we were heading for: switching between models, a check by another provider's model, and agents that hand out work. And in our tests a team of agents, the idea we started from, was never the best choice: on questions that fit into one model, today's models are strong enough alone.

## What we found

| Question | One agent | One agent, checked by another provider | A team |
|---|---|---|---|
| Compare backups in three databases | 90 of 100, $0.07 | not tried | 93, $0.37 |
| Look up the versions of 8 programs | 24 of 24, $0.48, 58 s | not tried | 24, $1.02, 132 s |
| Find 11 mistakes in a manual | 11 of 11, $0.05, 32 s | not tried | 11, $0.71, 686 s; later $0.44, 488 s |
| Design a matching engine | 6 of 15, $0.14, 93 s | **12, $0.34, 228 s** | 11, $0.75, 725 s |
| Program a transaction engine | 19.5 of 20, $0.85, 316 s | **20, $1.94, 663 s** | 19.5, $2.15, 757 s |

- **A team cost 2 to 14 times as much as one agent, was slower wherever we timed it, and was never the best choice.** Its main agent has to plan, read and rewrite everything, which alone can take longer than doing the work.
- **A check by a model from another provider did help**, and you can have that without this project: for example with [OpenAI's Codex plugin for Claude Code](https://github.com/openai/codex-plugin-cc) or the [PAL MCP server](https://github.com/BeehiveInnovations/pal-mcp-server).
- These are one or two runs each, so take them as a direction, not as proof. Work that is really too large for one model was not tested.

[Why we are not taking this further](docs/why-we-stop-here.md) has all results, how far they can be trusted, and which tools do what.

## Seven ideas

- **Model**: what thinks. You add your own (any provider LiteLLM supports, or a local model). agent-synedrion ships with none.
- **Mode**: how the team works. **delegate**: the main agent answers itself, and hands out work only if a part needs something it doesn't have, such as web search, or if you ask for a team ([why](docs/decisions/0005-single-mode-and-auto-escalate.md)). Then it reviews the results, puts right what is wrong, and answers. **single**: the best agent answers, and can't hand out anything. The default is delegate as soon as you have two agents.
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
