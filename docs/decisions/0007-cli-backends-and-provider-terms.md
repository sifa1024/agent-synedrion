# ADR-0007: CLI backends and provider terms

- **Status:** Accepted
- **Date:** 2026-12-21
- **Related:** ADR-0001, ADR-0002, ADR-0004
- **V1 scope:** all of it: `claude_print` as milestone **M2.5**, `codex_exec` and `acp` as **M6** (see roadmap).

## Context

ADR-0002 assumes a user has at least one API key. In practice, the maintainer has no
Claude API credits — what's actually available is subscription CLI agents (Claude Code,
Codex CLI, Gemini CLI/Antigravity's `agy`). For this project to be usable day to day,
those CLIs need to be a first-class `Backend` (ADR-0002 §4), not an afterthought. That
raises two separate questions this ADR answers together: how a CLI process fits the
existing `Backend` interface, and what each provider's terms actually allow a project
like this one to do with a subscription login (see `docs/provider-terms.md`).

## Decision

### 1. CLI backends implement the same `Backend` interface

No new interface: `codex_exec`, `acp`, and `claude_print` each implement `Backend`
(ADR-0002 §4) exactly like `litellm_sdk` does — one process call in, one `BackendReply`
out. The rest of the system (executor, cost reporting, assignment) doesn't know or care
whether a reply came from an API call or a subprocess.

- **`codex_exec`** — runs `codex exec --json`. **First to implement.**
- **`acp`** — a generic Agent Client Protocol client over stdio, for any ACP-speaking
  CLI (e.g. Google's `agy acp`).
- **`claude_print`** — runs `claude -p` with `--output-format stream-json`.

### 2. Config: declared model, optional pricing reference

`model` is required for a CLI agent, same as any other (ADR-0002: no defaults), always
passed to the CLI explicitly rather than relying on its own default. An optional
`pricing_ref` names a LiteLLM model key to use for tiering and equivalent-cost (ADR-0004
§1-§2) when the CLI's own model name doesn't match a LiteLLM id. If the CLI reports
which model actually served the request, compare it to the configured model and flag a
mismatch rather than silently trusting either one.

### 3. Cost and limits without a bill

CLI backends don't generate a bill agent-synedrion can see, so:

- Show tokens plus an **"equivalent API cost (not billed)"** figure computed the same
  way `litellm.completion_cost()` would for that model. Never show `$0` — that would
  read as "this was free," which isn't knowable.
- Remaining subscription quota is unknown to this project. `init`, `doctor`, and the
  README must say so plainly, not imply the CLI backend reports it.
- The budget cap (ADR-0003 §4) applies to the equivalent-cost figure.
- Add a max CLI calls per question limit, and a per-CLI-backend concurrency cap
  (default 1) — subscription CLIs are a shared, rate-limited resource in a way a paid
  API key usually isn't.

### 4. Tools stay off, CLI sandboxing stays maximal

CLI agents ship their own tools (file edits, shell access). V1's "no tools" rule
(AGENTS.md §7) still applies operationally: run CLI backends in their most restrictive
mode — read-only, no access to the user's real files, an empty temporary working
directory. Anything beyond that (letting a CLI backend actually use its tools) needs its
own ADR; NVIDIA OpenShell is a candidate sandbox for that future work, not adopted here.

### 5. Provider defaults come from `docs/provider-terms.md`

Each provider's terms (checked 2026-12-21, see that document) shape what's on by
default versus behind a flag:

- `agy` (Antigravity) is **worker-only**: it receives a whole subtask's task description,
  never a role prompt, and never fills the planner, synthesizer or verifier slots.
  Enforced via a label assignment (ADR-0004 §3) checks, not by convention.
- No scheduled or unattended CLI backend runs by default (Antigravity's terms don't
  address this; Codex's automation story is the least settled of the three — see
  `docs/provider-terms.md`).
- Anything in the gray area for a given provider's terms stays behind an explicit
  experimental flag, off by default, with a doc warning explaining the risk.
- The README must never advertise "use your subscription for free." Terms change often
  and per-user eligibility varies; the user checks their own situation.

## Alternatives considered

| Option | Why not |
|---|---|
| A separate interface for CLI backends instead of reusing `Backend` | Would fork the executor, cost reporting and assignment code paths for no behavioral reason — a CLI call and an API call both reduce to "messages in, reply + usage out." |
| Treat subscription quota as a budget-trackable resource like API cost | Not knowable: these CLIs don't expose remaining quota. Equivalent cost is the closest honest substitute. |
| Let CLI backends keep their own tools enabled | Contradicts the V1 "no tools" rule and needs its own sandboxing ADR first; deferred, not decided against forever. |
| Allow `agy` into any role, not just worker | Antigravity's terms don't ban this, but nothing requires it either; worker-only is the conservative default until there's a reason to widen it. |

## Consequences

- ✅ The project is usable without any API credits, which is the actual situation it's
  being built under.
- ✅ CLI backends cost nothing extra to integrate into assignment, cost reporting or the
  executor — they're just another `Backend`.
- ✅ Defaults are conservative per-provider rather than uniformly maximal or minimal,
  which matches how differently Anthropic, Google and OpenAI's terms actually read.
- ⚠️ Equivalent cost is an estimate, not a bill; it can't be reconciled against anything
  the provider shows the user.
- ⚠️ `codex_exec` is the first backend implemented but has the least clear terms of the
  three (see `docs/provider-terms.md`) — worth re-checking before this ships broadly.
- ⚠️ Concurrency caps and the no-scheduling default trade throughput for staying
  inside unclear or conservative terms; a user who understands their own provider's
  terms better can loosen this via the experimental flag.

## Open questions

- Should the experimental flag be global or per-backend? Left for implementation.
- If a provider's terms change (they change often, per `docs/provider-terms.md`), does
  that require a new ADR amendment each time, or just a `docs/provider-terms.md` update?
  Leaning toward the latter unless the change affects a *decision* in this ADR, not just
  a fact it cites.

## Amendment (2026-12-21)

`claude_print` is implemented. Two corrections to §3's assumptions, found by running a
real `claude -p --output-format json` call before writing any parsing code against
guessed field names (not by implementing against the original text's assumption and
discovering the mismatch later).

**§3 said CLI backends "don't generate a bill agent-synedrion can see."** That's not
true for `claude -p --output-format json` on the installed version (2.1.353): it reports
its own `total_cost_usd`, computed at Anthropic's list price even when the session is
authenticated via a subscription rather than an API key, not a real subscription charge
either way. `ClaudePrintBackend` uses that figure directly as `cost_usd` rather than
recomputing one from `pricing_ref` via `custom_cost_per_token` the way `litellm_sdk.py`
does for a manual/`pricing_ref` price -- simpler, and at least as accurate, since the CLI
knows exactly which model, cache state and context window actually served the request.
`pricing_ref` still matters for this entry's *tier* (§2): `claude --model sonnet` isn't
itself a LiteLLM-resolvable id, so tiering still needs a real id to rank against. Other
CLI backends (`codex_exec`, `acp`) should each be checked the same way, not assumed to
behave like `claude_print` just because they're also "a CLI backend."

**Config needs a way to say which backend an entry uses.** §2 didn't mention this --
`ModelEntry` gained a `backend: Literal["litellm", "claude_print"] = "litellm"` field.
One dispatch point (`agent/backends/factory.py`) picks the implementation from it, used
by `doctor` and (once it exists, M5) `agent-synedrion serve`.

## Amendment (2026-12-22)

How `claude_print` meets §4's "most restrictive mode". An earlier draft of the amendment
above said `--restricted` was enough on its own. It is not; checked against `claude`
2.1.354:

- **Tools.** `--restricted` alone still offers the model about 20 tools (`WebSearch`,
  `Write`, `SendMessage`, `Skill`, ...) and still loads MCP servers. The backend now also
  passes `--tools ""` and `--strict-mcp-config`, which leaves none. Side effect: a
  one-line question went from 13,341 input tokens to 648, and from $0.053 to $0.003 in
  equivalent cost.
- **Prompt on stdin, not as an argument.** As an argument, a question starting with `-` is
  parsed as a flag, and one over about 128 KB can't be passed at all on Linux.
- **Environment allowlist.** `claude` inherits only what it needs to run and find its own
  login, not the provider keys and bearer token that `.env` puts in our environment. In
  particular `ANTHROPIC_API_KEY`, if inherited, takes precedence over the subscription
  login, so calls we describe as "not billed" would have been billed.
- **It uses the Claude Code login only.** M2.5 let a `claude_print` entry name a `key_env`
  to pay with an API key. M3.5 removed that: a normal LiteLLM entry
  (`litellm: anthropic/<model-id>`) already does it, without going through the CLI.
  A `key_env` on a `claude_print` entry is now a config error that says so.
- **Cancellation kills the process**, the same as a timeout does. Otherwise a cancelled
  question would keep using quota.

`codex_exec` and `acp` need the same five checks when they are built.

Still open from §2: flagging a mismatch between the configured model and the one that
served the request.

**"Not billed" travels with the cost (M3.5).** §3 requires equivalent cost to be labelled
wherever it is shown, but only the agent knows how a call was paid for. Each reply now
carries `agent_synedrion.cost_billed`, false when `claude` ran on the user's login, and
`chat` labels the amount from it. The max-calls limit in §3 is implemented as
`limits.max_calls_per_question`, for every backend (ADR-0003 amendment).

## Amendment (2026-12-22, M4)

**The answer says which model wrote it** (§2, open since M2.5). `sonnet` was Sonnet 5.5 when
M2.5 was built and is Sonnet 5.6 now. The tier was still computed from 5.5, and nothing on
screen showed the difference, although `claude` reports the model with every answer
(`modelUsage`).

- Each reply carries `agent_synedrion.model`, and `agent_synedrion.instead_of` when that is
  not the configured model. `chat` and `doctor` show both. LiteLLM backends report the first.
- An external agent's own claim is ignored: nobody could check it.
- **Aliases still work, with a note.** `agent list` and `doctor` recommend the full name.
  LiteLLM knows its price and capabilities, so `pricing_ref` is only needed for an alias, or
  for a model newer than our LiteLLM (Opus 5.6 and Sonnet 5.6 today).
- **Claude Code may not switch models by itself.** It retries on another model when the
  account can't use the configured one. The backend turns that off
  (`CLAUDE_CODE_DISABLE_MODEL_ACCESS_FALLBACK`), so the call fails with the reason. Its safety
  classifiers can still switch models; `instead_of` shows that.

**"Not billed" is not always true for Fable.** On some plans Fable is paid with usage credits,
which is real money, and `claude -p` spends them without asking (`docs/provider-terms.md`). The
output doesn't say how a call was paid, so a Fable call counts as billed, and `agent list` and
`doctor` say why. On a plan that includes Fable this overstates the bill; it never hides one.

**Why `agy` is worker-only, and what would change it.** §5 set this without giving the reason.
The terms don't mention roles, so it is our choice: if this project offered a use that got
somebody's Antigravity access suspended, that would be our responsibility.

- **A worker is on the safe side.** It gets a whole subtask and no role prompt, which is what
  the terms allow: being called "as a tool or subagent from another harness".
- **Planner and synthesizer are not clearly allowed.** There `agy` would be the model behind
  our own loop, which is close to the banned "raw model proxy for an external agent loop".
- So `agy` can only be the main agent behind the experimental flag: off by default, with a
  warning that Antigravity access may be suspended. Without the flag, `chat --main` and
  `assignment.pins` refuse it and say why. M4's rule that a user may choose any agent as the
  main agent (ADR-0001 amendment) doesn't override this.

This is built together with the `acp` backend (M6).

## Amendment (2026-12-22, M4, budget)

**The budget cap no longer applies to the equivalent-cost figure** (replaces that line of §3).
With only a Claude Code login, a question was stopped after some $0.18 that nobody had paid. The
cap is there to limit a bill, and this is not one.

- What limits a subscription's use is the number of calls per question, one call at a time, and
  the timeouts. The remaining quota is still unknown to us.
- The equivalent cost is still shown, and still labelled as not billed.
- A Fable call counts, because it may be paid with usage credits (see above).

## Amendment (2026-12-22, how much of a subscription is used)

**The used share of a Claude subscription can be read** (corrects §3 and the table: "remaining
quota is unknown", "not knowable"). `claude -p "/usage" --output-format json` prints it. Checked
with `claude` 2.1.355 and the flags `claude_print` uses: it took 2 seconds, no tokens and no cost.

- It gives the percentage used of the 5-hour session and of the week, and when each resets. Not
  how many tokens are left.
- It is text for people, inside the JSON, and the documentation doesn't say that `/usage` works
  with `-p`. So it can change: show it as it is, and never fail a question because of it.
- The official CLI does it with its own login. We still read no credential file.
- According to the documentation these limits are shared by all Claude models, so another Claude
  model on the same login is no way out when one is reached.

`/usage` in our own CLI comes with M4.5. Codex and Antigravity have not been checked (M6).

## Amendment (2026-12-23, M4.2: `codex_exec`)

`codex_exec` moves forward from M6 to its own stage, M4.2, at the user's request; `acp` stays in
M6. Everything below was tried with Codex CLI 0.180.0 on Linux, without a login and without a
network: a stand-in for OpenAI's server recorded what Codex sends, and played a model that tries
to read files. The five checks listed for `claude_print` above:

- **Tools.** `--sandbox read-only` alone is not enough: the pretend model read a file outside the
  working directory, so it could have read `.env` too. There is no single switch for all tools.
  Two layers instead:
  1. *No tools:* `code_mode_host` (through it, current models reach the shell, web search and
     the rest), `shell_tool`, `view_image`, `apps`, `plugins` and `hooks` are turned off, and so are
     subagents and web search. The list of the user's skills isn't sent either.
  2. *No files, whatever is left:* a permission profile that contains no path of the user's. With
     every tool on, reading a file outside the working directory failed under it.

  `apply_patch` and an `exec` that always fails are still offered to the model. Neither can read or
  write a file. If a later Codex no longer knows one of these switches it refuses to start, which
  is what we want: better no answer than one with tools.
- **Prompt on stdin**, the same as `claude_print`. The role prompt replaces Codex's own (26,000
  characters about working on code), from a file in the temporary directory.
- **Environment allowlist.** No provider key and no token of ours.
- **It uses the ChatGPT login only.** Codex can also be signed in with an API key, and then every
  call is a bill. Before each call the backend asks `codex login status`, which takes 13 ms, and
  refuses anything but a ChatGPT login. Codex has a setting for this, `forced_login_method`, but it
  signs the user out when it doesn't match.
- **Cancellation** ends the process. SIGTERM first: Codex installed with npm is a small program
  that starts the real one, and only passes on a signal it can catch.

What differs from `claude_print`:

- **Codex reports tokens, not cost.** The equivalent cost is computed from LiteLLM's price for the
  model, or for `pricing_ref`, or from `pricing`. Without any of them it is unknown.
- **It doesn't say which model answered**, so we can't notice if it is another one.
- **`~/.codex/AGENTS.md` still reaches the model.** Codex has no switch for it. It is the user's own
  text, and there are no tools it could steer. `config.toml`, with its MCP servers, is not loaded.
- **Analytics are turned off.** Not loading `config.toml` would undo a user's own choice to turn
  them off.

**No experimental flag.** §5 wants one for gray areas. This isn't one: OpenAI documents running
`codex exec` from scripts with the saved login, on the user's own machine (`docs/provider-terms.md`,
read again today). It recommends an API key for automation, so nothing here runs on a schedule, and
nobody gets this backend without writing `backend: codex_exec` themselves. Codex may be the main
agent as well: OpenAI has no rule like Antigravity's against "a raw model proxy".

**Calls count as a subscription's, with one warning.** After a plan's limit, Codex goes on with
credits the user bought earlier, without asking, and doesn't say so. Somebody without credits gets
an error, and another agent takes over. `agent list` and `doctor` say this. Fable is treated
differently (it counts as billed) because there credits pay from the first call.

## Amendment (2026-12-23, M4.2, after code review)

- **The login that is checked is the one that is used.** Codex can keep a login in a file (its
  default) or in the system's keyring. `codex exec` runs without the user's `config.toml`, but
  `codex login status` reads it, so the two could find different logins: one with ChatGPT, one with
  an API key. Both are now told to use the file. A login in the keyring isn't supported. Codex's
  `auto` would find either, but it can move the user's login from the file to the keyring.
- **Cancellation ends everything the CLI started**, not only the program we started. Each call has
  its own process group. This replaces "SIGTERM first" above: SIGTERM, then SIGKILL, both to all.
- **An answer needs a finished turn.** Without `turn.completed`, the last message is only a progress
  report. Without both token counts the cost is unknown.
- **`~/.codex/AGENTS.md` is the one exception to "no access to the user's real files"** (AGENTS.md
  §7). It is written for Codex and goes to the same provider as always, and the model can't open any
  other file. `doctor` and `agent list` say so now.

## Amendment (2026-12-24, M4.5: how much of a ChatGPT plan is used)

**The used share of a ChatGPT plan can be read too** (completes the amendment of 2026-12-22, which
left Codex open): `codex app-server`, method `account/rateLimits/read`. Checked with Codex CLI 0.180.0:
under a second, no tokens. It gives the used percentage of each window and when it resets, as JSON.
The same interface lists the models the login offers. How both are used is in ADR-0010.

- It is the interface behind OpenAI's own editor extensions, and OpenAI marks it as experimental. Only
  `/usage` and `/model add` need it, never a question.
- Codex does it with its own login. We still read no credential file, and start nothing that asks
  a model.

## Amendment (2026-12-24, M4.6: web search)

With `tools: [web-search]` a CLI runs with exactly one tool, web search at the provider. Everything
else in this ADR about tools and files stays. The flags, what was tried and why are in ADR-0011.

## Amendment (2026-12-24, M4.8: earlier turns come from the cache)

A model reads the whole conversation again on every call. Anthropic keeps what it read for a while,
and reading that back is far cheaper (for Sonnet 5.6 a twentieth), but only up to the first character
that differs, and only if an earlier call put a mark there. Until now no call could read anything back:

- the first question was sent as it is, the second call began with "Our conversation so far, as JSON";
- Claude Code puts its last mark behind a note about the environment. That note names the working
  directory, which is a new one for each call.

So each call paid for storing the conversation (twice the normal price) and none used it.

**Claude Code gets the conversation as one block per turn, and our own mark on the last block**
(`--input-format stream-json`, `cache_control`). The next call sends the same blocks and adds new ones.
Each block is JSON, so a turn still can't pass for another one.

- **The agent keeps the conversation, as before** (ADR-0001). Nothing is stored on disk, and another
  model can still take over. The cache belongs to one model, so its first call reads everything anew.
- **It lasts an hour**, for our mark and for Claude Code's own (`CLAUDE_CODE_PROMPT_CACHE_TTL`). That
  is what Claude Code uses within a plan. They must not differ: the API refuses a longer one after a
  shorter one. Past a plan's limit Claude Code would choose five minutes, where storing is cheaper.
- **The API allows four marks, and all are used now**: three by Claude Code, one by us. If a later
  Claude Code uses one more, its calls fail and say so, and another agent takes over.

Checked with Claude Code 2.1.355: what it sends, with a stand-in for the API on the same machine; and
two real calls to Sonnet 5.6. The second one read 947 tokens back and stored 496, for $0.0026 instead
of about $0.0063. Some 390 of those 496 are the note about the environment, stored again each time.

`Usage.cached_tokens` says how much of a prompt was read back, for every backend that knows it, and
`chat` shows it. Without it, nobody would notice when this stops working.

**Not chosen:**

- `--resume`: it reads back as well, but keeps every conversation on disk, next to the one the agent
  has. When another model took a turn, the two would have to be brought together again.
- **The same for Codex.** It names the working directory before the question, and takes one text per
  call. Its calls go on as before.
- **A mark for Claude through an API key.** It makes storing cost a quarter more than a normal call,
  also for questions without a follow-up, and that is a real bill.
