# ADR-0010: `chat` as an interactive CLI

- **Status:** Accepted
- **Date:** 2026-12-24
- **Related:** ADR-0002 §6, ADR-0005, ADR-0007, ADR-0009
- **V1 scope:** M4.5. A full-screen terminal UI and a web UI are out of scope.

## Context

`chat` without a question reads one line at a time. You can't correct a line above the current one,
paste a question of several lines, or go back to an earlier question. The mode and the main agent can
only be chosen when it starts. The goal is a chat that works like the CLIs of the providers.

## Decision

### 1. One new dependency: `prompt-toolkit`

It reads the question: editing, several lines, earlier questions with the arrow keys, completion of
commands. It is the library behind IPython's prompt, is written in Python only, and brings one small
dependency (`wcwidth`). Rich keeps doing the output.

- **Enter sends.** `\` and then Enter starts a new line, as in Claude Code. So does Esc and then
  Enter. Pasted text keeps its lines.
- **An empty line does nothing.** `/exit` or Ctrl-D leaves. Until now an empty line did.
- **Earlier questions are kept in memory only**, like the conversation itself. Nothing you type is
  written to disk by `chat`.
- If `chat` isn't used in a terminal, but by a script, it reads plain lines as before.

### 2. Commands

`/model`, `/mode`, `/check`, `/agents`, `/cost`, `/usage`, `/new`, `/help`, `/exit`. A command
changes this chat only, never the settings. `/new` starts another conversation. A line is a command
if its first word is a `/` and letters; anything else is a question, so `/etc/hosts` is one.

The commands belong to the CLI. The leader still gets only what it got before: the question, the
conversation, and what you asked for in `agent_synedrion.*` metadata.

### 3. `/model add` picks from what your login or key offers

The full product needs a model list in `init` too (ADR-0002 §6), so picking one is a separate part.

| Where | How the list is made | Costs |
|---|---|---|
| Claude Code | `claude -p "/usage"` once per kind of model (`opus`, `sonnet`, `haiku`, `fable`): it reports the full name that kind stands for now | nothing |
| Codex | `codex app-server`, method `model/list` | nothing |
| API key | the provider's own list of models, through LiteLLM, for each `<PROVIDER>_API_KEY` that is set | nothing |

- Nothing is chosen for you, and you can always type a name that isn't in the list.
- The entry is added to `config/models.yaml` as one line. Your comments stay. If the file is written in a
  way that this can't be done safely, nothing is changed and you get the line to add yourself.
- **It works after `serve` is restarted.** The agent host and the leader read their agents at the
  start. Changing them while they run is a bigger step, for later.

### 4. `/usage` shows what the official CLIs say

- Claude Code: the text of `/usage`, as decided in ADR-0007 (amendment of 2026-12-22).
- Codex: `codex app-server`, method `account/rateLimits/read`: used share and reset time of each window.
  OpenAI marks `app-server` as experimental. If it changes, `/usage` and the list fail with a
  message, and nothing else does.

Both use their own login. We read no credential file.

## Alternatives considered

| Alternative | Why not |
|---|---|
| Python's `readline` | No editing across lines, not on Windows, no control over what Enter does |
| Textual | A full-screen application. Good for a UI with panels; much more than reading a question |
| Our own input handling | Terminals differ a lot; that is the work `prompt-toolkit` has done |
| Writing earlier questions to a file | Convenient, but then everything you ask is on the disk |
| `/model` changing `config/agent_synedrion.yaml` | A choice for one chat would silently become the default |
| Our own list of model names | Out of date with every release, and AGENTS.md §5 forbids model ids in the code |

## Consequences

- Choosing another main agent goes on with the same conversation: the agents share it (ADR-0001).
- `/agents` and `/model` show what is in your config files. If you changed them after `serve` was
  started, the leader doesn't know yet, and says so if you ask for such an agent.

## Amendment (2026-12-24, M4.9, what is kept)

§1 says that nothing you type is written to disk, §2 that a command changes this chat only. `/model add`
writes to `config/models.yaml` (§3). Precisely:

**In V1, questions, answers and the history of what you typed are kept in memory only. Commands affect the
current chat only, except `/model add`, which adds the model you chose to `config/models.yaml`.** What each
call cost is logged, without any text (ADR-0004). Keeping conversations across restarts is a decision of
its own, for later.
