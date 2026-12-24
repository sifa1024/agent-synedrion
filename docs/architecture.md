# Architecture (V1)

## Pieces

```mermaid
flowchart LR
    CLI["agent-synedrion chat<br/>(A2A client)"] -->|A2A + token| L["Leader<br/>A2A server<br/>no keys"]
    L -->|A2A + token| H["Agent host<br/>/agents/{id}<br/>reads keys"]
    L -.->|A2A, trust: external| X["External A2A agent"]
    H --> LL["LiteLLM SDK"] --> P["Model providers<br/>or local Ollama"]
    H --> CLI2["Official CLIs: claude, codex<br/>your own login, no tools<br/>but web search, if you turn it on"] --> S["Your subscription"]
```

- **Agent host**: one process serving one agent per model (model + tools), each with its own Agent Card. Keeps the conversations of all its agents, by `contextId`, in memory: the one with you as long as it runs, those of workers and verifiers as long as their question can take. The only place keys are read.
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
    participant M as Main agent
    participant W as Workers
    participant V as Verifier

    U->>L: question (streaming)
    L->>M: task: role=main, contextId of the conversation with you
    alt it answers itself, as it normally does (ADR-0005)
        M-->>L: answer + cost
    else it needs a specialist, or you asked for a team
        M-->>L: Plan (validated, at most max_subtasks): a role per subtask + cost
        L->>L: assign: your table first, then the best score (ADR-0004)
        par subtasks
            L->>W: task: role=programmer, subtask 1, its own contextId
            L->>W: task: role=researcher, subtask 2, its own contextId
        end
        W-->>L: results + cost
        L->>M: the results, same contextId as before
        loop only if you turned it on (max_revise_rounds), and it finds faults
            M-->>L: which results are faulty, and why (validated)
            L->>W: the faults, to who wrote it, same contextId as before
            W-->>L: new result + cost
            L->>M: the new result
        end
        M-->>L: answer + cost
    end
    opt the main agent or you want it checked (ADR-0009)
        L->>V: task: role=verifier, question and answer, its own contextId
        V-->>L: faults, or NO PROBLEMS
        L->>M: the faults
        M-->>L: repaired answer
    end
    L-->>U: final answer + cost per agent
```

The leader process itself doesn't think: whatever needs a model is done by the main agent, over
A2A. Together they are what you would call the leading agent: the main agent is its brain and
has its context, the leader process carries out what it decides, within your limits.

Work for others is only what the main agent marks as such: its reply starts with `DELEGATE:`. Any
other reply is the answer, whatever JSON is in it. With a single agent there is nobody to hand
anything to, so then it always answers itself.

The main agent reviews the results against your question, and puts right what is wrong. With
`limits.max_revise_rounds` above 0, a faulty one goes back to the worker that wrote it, with the same
`contextId`, so that worker knows what it did. Nothing new is handed out then. You are told what was
sent back and why. See [M4.7](milestones/M4.7-review-results.md).

## Who does what

Two separate decisions, so that neither side needs to know the other's:

| Decision | Who takes it | Where it comes from |
|---|---|---|
| What kind of work is this part? | the main agent | the role files with `for_subtasks: true`: their `description` |
| Which agent does that kind of work? | the leader | your table, `assignment.pins`; for a role you left open, the score: cheap for easy parts, strong for hard ones (ADR-0004) |

The main agent is not told which agents or models there are. A role it makes up becomes `worker`.
Several agents listed for a role take turns. See [M4.1](milestones/M4.1-work-roles.md).

## When an agent fails

It ran out of quota, timed out or gave an error: the leader sends the same message, with the
same `contextId`, to the next agent in your table for that role, or else the one with the best
score. That one has the whole conversation, because the agent host keeps it for all its agents
(ADR-0001, M4 amendments).

## What a long conversation costs

A model reads the whole conversation again on every call. The provider keeps what it read for a while
and charges far less for reading it back, as long as nothing before it changed. So a conversation
only grows at its end. Another model has a cache of its own: after a takeover, its first call reads
everything anew. See [M4.8](milestones/M4.8-prompt-cache.md).

```mermaid
sequenceDiagram
    actor U as You (chat)
    participant L as Leader
    participant A as my-opus (subscription)
    participant B as my-gemini (paid API)
    participant H as Conversations (agent host)

    L->>A: question (contextId c1)
    A->>H: c1: question, plan
    A-->>L: plan
    Note over L: workers do their parts
    L->>A: their results (c1)
    A-->>L: failed: limit reached
    L-->>U: input-required: my-gemini can take over, but that may cost you money. OK?
    U->>L: yes (a message for the same task)
    L->>B: their results (c1)
    H->>B: c1: question, plan
    B->>H: c1: ... results, answer
    B-->>L: answer
    L-->>U: answer. "my-gemini took over as main. my-opus: limit reached"
```

You are only asked when something that costs nothing would be replaced by something that may
(ADR-0003, M4 amendment). A yes counts for the whole conversation.

An external agent keeps its own conversations. When it joins this one, the leader tells it once
what it missed, and the other way round.

A follow-up question in the same `chat` is sent with `c1` too, so it knows all of this.

## Three identities

Borrowed from how agent workspaces such as Orca keep sessions straight:

| Identity | What it names | In agent-synedrion |
|---|---|---|
| Surface | where you see the work | an `agent-synedrion chat` session (later: a UI tab) |
| Conversation | what can be continued | an A2A `contextId`: one with you, and one per parallel worker |
| Run | one execution | an A2A task (`taskId`) |

Keeping them apart means a surface can reconnect without starting a new conversation, and a stale run cannot overwrite a newer one.

## Trust boundaries

- Keys exist only in the agent host process.
- External agents are untrusted: their output is data, their card's claims about tier and
  price don't count, and they may not report cost.
- Planner output is untrusted until it validates against `agent_synedrion.common.schemas.Plan`.
