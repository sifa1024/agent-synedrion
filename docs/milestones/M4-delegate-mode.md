# M4: Delegate mode

## Goal

Several agents work on one question together, if that helps. The main agent decides: it answers
a simple question itself, and for a broad one it hands out parts to workers, checks what they
did, and answers. You just ask: nothing has to be labelled or chosen, but you can choose if you
want to.

## Picture it first

```mermaid
sequenceDiagram
    actor U as You (chat)
    participant L as Leader
    participant M as Main agent (your best model)
    participant W as Workers

    U->>L: question (A2A task, streamed)
    L->>M: question
    alt simple
        M-->>L: the answer
    else worth splitting
        M-->>L: plan: subtasks, each easy or hard
        L->>L: valid? else back to the main agent, once
        L->>L: assign: easy -> cheap agent, hard -> best agent
        L-->>U: progress: "Thinking: done (4s)"
        par at the same time
            L->>W: subtask 1
            L->>W: subtask 2
        end
        W-->>L: results + cost
        L->>M: every result, in full
        opt something is missing or wrong, once
            M-->>L: more work, also for a worker that goes on
            L->>W: subtask 3
            W-->>L: result
            L->>M: the new result
        end
        M-->>L: one answer
    end
    L-->>U: answer + cost per agent
    Note over U,W: Ctrl-C: chat cancels the question, the leader cancels every agent
```

## What changed

| File | Why it exists |
|---|---|
| `leader/modes/delegate.py` | The flow above. |
| `leader/modes/auto.py` | Picks the mode per question: what you asked for, or else delegate with two or more agents and single with one. |
| `leader/plan.py` | Fills in the main agent's prompt, tells an answer from a plan, and refuses a plan that can't be used. |
| `leader/handoff.py` | Marks text from others as data, with a random marker that the text can't contain. |
| `leader/usage_log.py` | One line per call in `data/usage.jsonl`: numbers and names, never text. |
| `a2a/client.py` | Runs a task on another server: follows its updates, and cancels it if nobody waits any more. The leader and `chat` share it. |
| `tiers.py` | The rule that turns a price into a tier. The agent host and the leader share it. |
| `agent/host.py`, `agent/executor.py` | Keep each conversation, for all agents of the host together. |
| `leader/conversation.py` | What an agent missed when it joins a conversation: an external one, or yours after an external one. |
| `leader/assignment.py` | Leaves quality out for easy subtasks; sees the whole team; knows which slots the main agent fills. |
| `leader/budget.py`, `leader/run.py` | Keep money and one call for the answer; check limits when a call's turn comes; report each step. `run.py` also lets another agent take over when one fails, and asks you first if that may cost money. |
| `leader/executor.py` | Streams progress. Asks you something in the middle of a question (A2A's `input-required`). On a cancellation, waits until every agent has stopped, then says what was spent. |
| `leader/client_pool.py` | A call's time starts when its turn comes. Works out an external agent's cost from its tokens. |
| `leader/registry.py`, `cli.py` | `agent add` asks which model an external agent runs; its tier follows from that. |
| `agent/backends/claude_print.py` | Reports which model really answered. Claude Code may no longer switch models by itself. |

## Why this way

- **The main agent decides whether it needs help.** It gets your question first, and a simple one
  is answered with one call. If it hands out work, it reads the results before you do, and can
  send for more: once, so that it doesn't go on forever (`limits.max_rounds`; since
  [M4.7](M4.7-review-results.md) it can send faulty results back instead, which is off by default
  since [M4.9](M4.9-simpler-delegation.md)). Reading them and
  writing the answer is one call, so checking costs nothing extra (ADR-0005 amendment).
- **It is one agent all the way**, with one conversation: what it planned, what came back and
  what it told you. A worker that is asked to go on has its own, and remembers its part.
- **The main agent judges difficulty, not you.** A rule-based router would be free, but the one
  LiteLLM has only understands English: it rates hard Chinese questions as easy
  (ADR-0004 amendment).
- **Nothing is shortened.** If the main agent can't turn the results into an answer, you get all
  of them in full, with the reason. Paid work is never thrown away (ADR-0006 amendment).
- **You decide whether there is a budget.** By default there is none: a cap that suits every
  question doesn't exist, and a low one throws away paid work. The number of calls, subtasks
  and seconds is always limited (ADR-0003 amendment).
- **If you set one, 30% of it is kept for the answer.** Otherwise workers could use it up, and leave you
  with parts and no answer (ADR-0003 amendment).
- **The budget limits your bill, so a subscription doesn't use it up.** Its calls are limited by
  their number and by the timeouts instead. An external agent always counts, whatever it says
  about being billed (ADR-0003 and ADR-0007 amendments).
- **What matters about an external agent is its model, not who runs it.** Once you name the
  model it can be the main agent like your own. Its card's own claims don't count
  (ADR-0001 and ADR-0008 amendments).
- **An agent is a place in a conversation; the model in it can be replaced.** If one runs out of
  quota or fails, the next best one goes on where it stopped, whichever model that is. The
  agent host keeps the conversation, so nothing has to be handed over. Only an external agent,
  which keeps its own, is told once what it missed (ADR-0001 amendments).
- **A subscription never turns into a bill by itself.** Before an agent that may cost money takes
  over from one that doesn't, `chat` asks you (ADR-0003 amendment).
- **Your choice is never replaced silently.** If the agent you chose fails, the answer says who
  took over and why. If it wasn't available to begin with, the question fails and says so.

## Try it

With two or more models in `config/models.yaml`:

```bash
uv run agent-synedrion serve
uv run agent-synedrion chat "Let several agents find out: should a small shop use PostgreSQL or SQLite?"    # another terminal
```

You see each step, then the answer and its cost. This is from a run with a stand-in for
Claude Code, so times and amounts are not real:

```
Thinking (my-opus) ...
Thinking: done (2s)
Working on: Strengths of PostgreSQL (my-haiku) ...
Working on: Which one to choose (my-opus) ...
...
Checking the results (my-opus) ...
Checking the results: done (2s)
<the answer>
Cost: $0.0620 equivalent API cost, not billed
  my-opus (claude-opus-5-5) as main: 900 in, 200 out, $0.0200
  ...
```

Then try:

```bash
uv run agent-synedrion chat --main my-haiku "..."    # this one is the main agent
uv run agent-synedrion chat --mode single "..."      # one agent, no workers
uv run agent-synedrion chat --budget 3 "..."         # stops at $3; without it: no limit on money
```

Ask something simple too (`"What is 1 + 1?"`): you should see only `Thinking`.

To always use the same main agent, set `assignment.pins` in `config/agent_synedrion.yaml`.
Press Ctrl-C during an answer: every agent stops, and you see what it has cost so far.

Without a question, `chat` keeps asking for the next one, which can refer to earlier answers
("say more about the second point"). Leaving `chat` starts a new conversation next time.

## Not yet

- The prompts in `config/roles/` are drafts, so a model may split too often or too rarely. With
  Claude Sonnet 5.6 as the main agent, eight sample questions (three broad, five not) were all
  handled as intended. Nobody has measured yet whether delegate mode
  gives *better* answers than single mode; that needs the eval harness (M4.10).
- An external agent that doesn't stream can't be cancelled: the id of a task only comes with
  its result. It is sent our deadline, but may ignore it.
- Workers that start together can overshoot the budget together: none of their costs is known
  yet.
- The answer appears all at once. Showing it word by word and `/model` come with M4.5.
- Conversations are in memory: restarting `serve` forgets them. A long one is sent in full with
  each call, so its later questions cost more.
- Which quota is used up isn't remembered: each new question tries that agent first again.
- An external agent that takes no notice of `contextId` knows only the last message.
- While `chat` waits for your yes or no, the time of the question (600 seconds) runs on.
- With real models, only Claude Code has been tried, with one broad question from start to end.
  A real "limit reached" message and a real second round haven't been seen yet.
- `agent list` still shows only your own models, not external agents.

## Tests that show it

- `tests/test_delegate_flow.py`: the whole flow, answering without workers, asking for more,
  difficulty, bad plans, failed workers, the limits, unmerged results, taking over, asking
  before it costs money, follow-up questions, `auto`, `--mode`, `--main`, `--budget`, progress and the usage log.
- `tests/test_budget.py`, `tests/test_client_pool.py`: what counts towards the budget.
- `tests/test_plan.py`: what counts as a plan, which are refused, and what the main agent may be told.
- `tests/test_stopping.py`: stopping a question stops every agent, through real servers.
- `tests/test_deadline.py`: waiting for a turn doesn't use up a call's time.
- `tests/test_agent_add.py`, `tests/test_registry.py`, `tests/test_assignment.py`: an external
  agent's model, price, tier, and who may lead.
- `tests/test_serve_end_to_end.py`: Ctrl-C in a real `chat` stops a real process.

## Read in this order

1. `leader/modes/delegate.py`: `run()` is the whole flow.
2. `leader/plan.py`: what happens to untrusted model output before it is used.
3. `leader/run.py`: `call()`, for what happens when an agent fails.
4. `leader/assignment.py`: `assign()`, and what `easy` and `leads` change.
5. `a2a/client.py`: a task's life, from sending it to cancelling it.
6. `leader/executor.py`: `cancel()` and `_end()`, for who ends a task, and when.
