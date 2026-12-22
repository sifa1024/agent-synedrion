# agent-synedrion

Formerly named agora.

A self-hosted chat where several AI agents work on your question together, connected by the [A2A protocol](https://a2a-protocol.org). Bring your own models.

> **Status: pre-alpha (milestone M3.5).** You can ask a question and one agent answers it, with its cost. Splitting a question across several agents is next (M4). See [docs/roadmap.md](docs/roadmap.md).

## Three ideas

- **Model**: what thinks. You add your own (any provider LiteLLM supports, or a local model). agent-synedrion ships with none.
- **Mode**: how the team works. Today there is **single**: the best agent answers. V1 adds **delegate**: split the question into subtasks, hand them to different agents, merge the results.
- **Cost**: every answer shows what it cost, broken down by agent.

## Quick start

```bash
uv sync
cp .env.example .env                                # set AGENT_SYNEDRION_TOKEN, and a key if a model needs one
cp config/models.yaml.example config/models.yaml    # add at least one model
uv run agent-synedrion doctor                       # can each model be reached? is its price known?
uv run agent-synedrion serve                        # leave this running
uv run agent-synedrion chat                         # in another terminal
```

A model can be an API model, a model on your own machine, or Claude Code signed in with your own account; `config/models.yaml.example` shows each. For Claude Code, costs are shown as an equivalent API cost, and your remaining quota is not visible to agent-synedrion.

## For contributors and coding agents

- [AGENTS.md](AGENTS.md): the rules for working in this repository
- [docs/architecture.md](docs/architecture.md): how the pieces fit
- [docs/decisions/](docs/decisions/): why things are the way they are
