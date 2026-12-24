# ADR-0001: One model can play many roles

- **Status:** Accepted
- **Date:** 2026-12-15
- **Related:** ADR-0002, ADR-0003, ADR-0004
- **V1 scope:** all of it, applied to delegate mode. The blind-first-round measure (§5) applies once debate mode exists (V2).

## Context

agent-synedrion answers a question with a *team* of agents working in a mode (debate, delegation, STORM-style research). A team needs several roles: debater, critic, researcher, moderator, writer, synthesizer.

Two facts shape the design:

1. **Many users start with one model.** A single API key, or one local model. The product must still work.
2. **Same-model teams work, with a known weakness.** Grok 4.20's multi-agent mode runs specialised replicas of one underlying model that discuss a question before a leader agent synthesises the answer. The weakness is correlated errors: replicas of one model share its blind spots.

## Decision

### 1. Agent and Role are separate things

- **Agent** = a model + its tools + call parameters, reachable over A2A. agent-synedrion generates one agent per model in `config/models.yaml` (ADR-0002). A user may add variants, e.g. the same model with and without web search.
- **Role** = a part to play in one question: a prompt, a stance, and the labels it requires or prefers (ADR-0004). Roles live in `config/roles/*.yaml`.

Roles are **not** baked into agents. The leader assigns roles per question and sends the role (id + prompt) to the agent inside the A2A task.

### 2. One agent may fill several role slots in the same question

Each slot gets its **own A2A `contextId`**, so the agent's conversations as "debater" and as "critic" never mix. This is how one model plays many roles. Agents share nothing except what the leader passes explicitly in a message.

### 3. One Agent Card per agent

Every agent has its own Agent Card. The card lists the roles the agent is suitable for and its labels as skill `tags` (ADR-0004). The leader only ever sees agents and their cards, never model configuration.

### 4. Many agents per host process

An agent host process mounts each agent under its own path (`/agents/{agent_id}`) and serves that agent's card at an explicit URL. The leader's registry lists card URLs explicitly, so several agents can share one host and one port without fighting over the root `/.well-known/` path.

### 5. Anti-collapse measures for same-model teams

- **Blind first round:** in debate, round 1 answers are produced independently; no agent sees another's answer until round 2.
- **Explicit stances:** each role prompt states its stance (e.g. the critic must attack the strongest answer, not agree with it).
- **Different sampling per role:** roles may set different parameters (e.g. temperature).

### 6. Prefer diversity when it is available

When the user has models from two or more providers, role assignment favours spreading the team across providers (the `diversity` term in ADR-0004). With one provider, the team still runs and the UI shows a "single-provider team" hint.

### 7. External A2A agents keep their own role

An external agent added by card URL (ADR-0002, level 3) has a fixed behaviour we do not control. It can only fill slots that match the `role:` tags on its card, and it may ignore the role prompt we send.

## Alternatives considered

| Option | Why not (for now) |
|---|---|
| Bake the role into the agent (one agent per role × model) | N roles × M models agents to generate and keep running; team composition frozen at config time. |
| One process or container per agent | Cleaner isolation, but many ports and containers for a single-user tool. Revisit if agents need different sandboxes. |
| One LLM call that role-plays the whole team | Cheapest, but no parallelism, roles leak into each other, and it skips the A2A boundaries this project exists to explore. |
| Require two or more providers | Better answers, but locks out users with one key. |

## Consequences

- ✅ Works with a single key or a single local model.
- ✅ Adding a role is a YAML change, not code.
- ✅ The leader handles every agent the same way, whatever model is behind it.
- ⚠️ Same-model teams have correlated errors; the measures above reduce this but do not remove it.
- ⚠️ Agents in one host process share its failure domain: if the host crashes, all its agents go down.
- ⚠️ Role prompts are sent over A2A, so they are visible to whoever runs the agent. Fine for self-hosted agents; keep in mind for external ones.

## Open questions

- Should a mode be able to demand "a different model from slot X" (hard diversity constraint), or only score it (soft)? Start soft.

## Amendment (2026-12-22, M4)

**An external agent can play any role, if the user says which model it is** (replaces §7's
"can only fill slots that match its `role:` tags"). What matters is how capable it is, not who
runs it. See ADR-0008's amendment of the same date for how the model is named. An agent whose
model is unknown only works on subtasks, unless the user pins it to another role.

**The user can choose the main agent**: the one that plans and merges (roles `planner` and
`synthesizer`). `chat --main <agent id>` chooses it for one question, `assignment.pins` for
every question, and separately per role if wanted. If the chosen agent isn't available, the
question fails with the reason. It never falls back to another agent silently.

## Amendment (2026-12-22, M4, conversations)

**A conversation outlives the model that is working on it.** Until now every call was a new
conversation: an agent forgot everything, a model that ran out of quota took its part of the
answer with it, and a follow-up question knew nothing of the answer before it.

- **The agent host keeps every conversation**, by A2A `contextId`, which is what the protocol
  has it for. All its agents share them. The leader continues one with another model by sending
  the same `contextId` to that model's agent: nothing has to be moved.
- **If an agent fails, for whatever reason, the next best one takes over** in the same
  conversation, whichever model that is (replaces "the question fails with the reason" for a
  chosen main agent that stops working). It is never silent: the answer says who took over, and
  why. An agent that was not available to begin with, or doesn't exist, still fails the question.
- **There is one conversation with the user, and one per parallel worker** (replaces "each slot
  gets its own `contextId`" in §2). Planning, merging and follow-up questions share the first.
  So does the only worker of a question that isn't split: its result is the answer, and the
  next question may be about it. Parallel workers still know nothing of each other's work.

What this does not do:

- What a model had not finished, and its hidden reasoning, are lost. A turn is kept when it ends.
- Conversations are in memory only. Restarting `serve` forgets them, and nothing the user wrote
  is stored on disk.
- An external agent keeps its own conversations, or none. We can't hand those to another agent.
- The next model can belong to another provider, which then reads the whole conversation, and it
  can cost money where the first one didn't. `chat --budget` and `limits.budget_cap_usd` limit
  the second; not adding a model is the way to prevent the first.

## Amendment (2026-12-22, M4, joining a conversation)

**An agent that joins a conversation is told once what it missed** (replaces "We can't hand
those to another agent" above). Agents keep their conversations themselves; that doesn't change,
and the leader sends only what is new. But an external agent that took over had not heard what
was said before, and its answers were missing for whoever came next.

- The leader notes each turn of a conversation, and which of them each place that keeps
  conversations has: the agent host is one place, every external agent is its own.
- If the next agent's place misses some turns, they are sent along with the message, marked as
  data (ADR-0006 §1). From then on that place has them too. Among the user's own agents nothing
  is ever missing, so nothing is sent twice.
- Results that could not be merged are handed on in the same way: no agent has them.

An external agent that plans, merges or answers alone therefore gets to read the conversation,
and so does whoever runs it. It has to remember it by `contextId`, which A2A allows but doesn't
require: one that doesn't knows only the last message.

## Amendment (2026-12-23, M4.1, work roles)

**A subtask has a role that says what kind of work it is.** Until now every subtask went to the
same `worker`, with the same prompt, whether it was to write a script or to compare products.

- **The main agent names the role of each subtask.** It chooses from the roles that have
  `for_subtasks: true` in `config/roles/*.yaml`, by their `description`, which says when to use
  the role. V1 has `programmer`, `researcher`, and `worker` for everything else. `main` and
  `answerer` lead a question, so they are not on offer.
- **A new role is a new YAML file**, and nothing else: the list the main agent sees is made from
  the files. The prompt of a role states working standards, not a persona.
- **A role that doesn't exist, or none at all, becomes `worker`**, and the user is told. The
  rest of the plan is fine, and asking for a new one would cost another call.
- **The main agent never sees which model does what.** It says what the work is; the user's
  table and the formula choose who does it (ADR-0004, amendment of the same date).
- A subtask that continues an earlier one keeps that one's role: it is the same worker.

`role:` tags on an agent's card work as ADR-0004 §3 describes them: an agent tagged
`role:researcher` is preferred for research, and any other can still do it. The rule for external
agents from the first M4 amendment stays: what counts is whether the user has named the model.

## Amendment (2026-12-23, after code review of M4.1 and M4.2)

- **A worker does one thing at a time.** With three rounds or more, two subtasks can go on from
  different subtasks of the same worker. Both would then use one conversation at the same time. Such
  a plan is sent back, like any other unusable one.
- **Only a subtask with a result can be continued.** If its agent failed, the main agent does that
  part itself or hands it out again. Before, the agent that had failed was asked once more.
- **A blank answer is a failure**, so another agent takes over. What the call cost still counts.

## Amendment (2026-12-24, M4.9)

**The agent host forgets what workers and verifiers said.** Each of them gets a new conversation for
every question, and nobody can go on with it afterwards. Until now they stayed in memory for as long as
`serve` ran. The leader now says until when such a conversation can still be needed: until the question's
own time limit. The conversation with the user has no such end and stays, as before.

The same goes for finished A2A tasks: the SDK's store kept every message and result of each of them. Our
servers now drop them ten minutes after they ended.

**A verifier is the exception to "unless the user pins it to another role"** (amendment of 2026-12-22,
M4): see ADR-0009, amendment of the same date.
