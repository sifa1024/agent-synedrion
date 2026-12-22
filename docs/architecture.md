# Architecture (V1)

## Pieces

```mermaid
flowchart LR
    CLI["agent-synedrion chat<br/>(A2A client)"] -->|A2A + token| L["Leader<br/>A2A server<br/>no keys"]
    L -->|A2A + token| H["Agent host<br/>/agents/{id}<br/>reads keys"]
    L -.->|A2A, trust: external| X["External A2A agent"]
    H --> LL["LiteLLM SDK"] --> P["Model providers<br/>or local Ollama"]
```

- **Agent host**: one process serving one agent per model (model + tools), each with its own Agent Card. The only place keys are read.
- **Leader**: pure orchestration. Keeps the registry (allowlist), assigns roles, enforces limits, aggregates cost. Itself an A2A server.
- **CLI**: a client of the leader, like any other A2A client.

Everything binds `127.0.0.1` and requires the shared bearer token.

The agent host and the leader never import each other. Both use `common` (the data shapes
they exchange, no logic), `a2a` (building an Agent Card and an A2A server, running a task on
another one) and `middleware` (the token and loopback checks on every request).

`agent-synedrion serve` runs the agent host and the leader as two separate processes, and
removes model keys from the leader's environment before starting it.

## One question in single mode

One agent answers the whole question; see
[M3.5](milestones/M3.5-single-mode-and-chat.md) for the diagram. Used when only one agent is
available, or with `chat --mode single`.

## One question in delegate mode

The default with two or more agents; see [M4](milestones/M4-delegate-mode.md) for the details.

```mermaid
sequenceDiagram
    actor U as You (agent-synedrion chat)
    participant L as Leader
    participant P as Agent in planner slot
    participant W as Agents in worker slots
    participant S as Agent in synthesizer slot

    U->>L: question (streaming)
    L->>P: task: role=planner, own contextId
    P-->>L: Plan (validated, at most max_subtasks) + cost
    L->>L: assign: easy to a cheap agent, hard to the best (ADR-0004)
    Note over L,S: with one subtask, its result is the answer: no synthesizer
    par independent subtasks
        L->>W: task: role=worker, subtask 1, own contextId
        L->>W: task: role=worker, subtask 2, own contextId
    end
    W-->>L: results + cost
    L-->>U: progress: each step as it starts and ends
    L->>S: task: role=synthesizer, all results, own contextId
    S-->>L: answer + cost
    L-->>U: final answer + cost per agent
```

## Three identities

Borrowed from how agent workspaces such as Orca keep sessions straight:

| Identity | What it names | In agent-synedrion |
|---|---|---|
| Surface | where you see the work | an `agent-synedrion chat` session (later: a UI tab) |
| Conversation | what can be continued | an A2A `contextId`, one per role slot |
| Run | one execution | an A2A task (`taskId`) |

Keeping them apart means a surface can reconnect without starting a new conversation, and a stale run cannot overwrite a newer one.

## Trust boundaries

- Keys exist only in the agent host process.
- External agents are untrusted: their output is data, their card's claims about tier and
  price don't count, and they may not report cost.
- Planner output is untrusted until it validates against `agent_synedrion.common.schemas.Plan`.
