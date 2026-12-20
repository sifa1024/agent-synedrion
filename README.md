# agent-synedrion

Formerly named agora.

A self-hosted chat where several AI agents work on your question together, connected by the [A2A protocol](https://a2a-protocol.org). Bring your own models.

> **Status: pre-alpha (milestone M1, agent hosts and Agent Cards).** See [docs/roadmap.md](docs/roadmap.md).

## Three ideas

- **Model**: what thinks. You add your own (any provider LiteLLM supports, or a local model). agent-synedrion ships with none.
- **Mode**: how the team works. V1 has **delegate**: split the question into subtasks, hand them to different agents, merge the results.
- **Cost**: every answer shows what it cost, broken down by agent.

## Planned quick start (V1)

```bash
cp .env.example .env          # add at least one key, and set AGENT_SYNEDRION_TOKEN
uv sync
uv run agent-synedrion init             # pick the models your keys can use
uv run agent-synedrion serve            # starts everything on 127.0.0.1
uv run agent-synedrion chat             # ask a question
```

## For contributors and coding agents

- [AGENTS.md](AGENTS.md): the rules for working in this repository
- [docs/architecture.md](docs/architecture.md): how the pieces fit
- [docs/decisions/](docs/decisions/): why things are the way they are
