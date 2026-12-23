# Provider terms for CLI backends

Checked 2026-12-21, OpenAI again on 2026-12-23. These are summaries of terms that change often — re-check the
primary source before relying on this for a real deployment; this is not legal advice.

This document exists because ADR-0007 adds CLI backends that run on a user's own
subscription login (Claude, Codex/ChatGPT, Antigravity/Gemini) instead of an API key.
Each provider's terms decide what that's allowed to look like.

## Anthropic (Claude)

**Sources:** [code.claude.com/docs/en/legal-and-compliance](https://code.claude.com/docs/en/legal-and-compliance) (fetched directly), [support.claude.com/en/articles/15036540](https://support.claude.com/en/articles/15036540) (fetched directly).

- "Advertised usage limits for Pro, Max, and Ultra plans assume ordinary, individual
  usage of Claude Code and the Agent SDK."
- OAuth login is "intended exclusively for purchasers of Claude Free, Pro, Max, Ultra,
  Team, and Enterprise subscription plans and is designed to support ordinary use of
  Claude Code and other native Anthropic applications."
- Developers building products should authenticate with an API key, not route requests
  through a Pro/Max/Ultra plan **on behalf of their users**, and may not collect, store
  or intermediate Claude.ai credentials or session tokens — sign-in must go through
  Anthropic's own flow.
- **This explicitly does not prevent an end user from signing in to the unmodified
  Claude Code binary with their own Claude subscription**, including when a third party
  hosts that unmodified binary — provided the binary isn't modified, no built-in
  authentication method is removed or restricted, each end user authenticates with their
  own credentials, and usage is billed to that user directly, never resold or
  intermediated.
- `claude -p` and the Agent SDK, when signed in with a Claude plan, draw from that
  plan's subscription limits, not a separate pool (support article, per its June 15 and
  Oct 7, 2026 updates).

**Reading for this project:** running the official, unmodified `claude -p` binary
locally, signed in with the user's own subscription, as one backend among several the
user configured themselves — fits the allowed pattern squarely. It would not fit if
agent-synedrion were a hosted service running `claude -p` on behalf of *other* people's
logins; it is not that.

## Google Antigravity (agy)

**Source:** [antigravity.google/terms](https://antigravity.google/terms), Section 6 (fetched directly 2026-12-21; revised roughly 2026-11-30 per secondary coverage).

- **Allowed:** "running the unmodified Antigravity harness through its supported
  interfaces" — named examples are wrapping it with a third-party UI via the agent
  client protocol (ACP), calling it as a tool or subagent from another harness, and
  using the Antigravity CLI in headless mode. Standard extension mechanisms (custom
  agents, MCP servers, skills, rules, hooks, plugins) are also allowed.
- **Banned:** using entitlements or credentials (OAuth tokens) "outside the official
  Antigravity runtime"; modifying or bypassing the runtime; "repurposing the Antigravity
  harness to act as a raw model proxy for an external agent loop or inference backend";
  sharing, pooling or reselling entitlements across multiple users.
- **Not directly addressed:** unattended or scheduled use. Section 4 separately notes
  agents can run "in a supervised or autonomous manner" and puts supervision
  responsibility on the user in production, but Section 6 doesn't give scheduled/cron
  runs their own rule.
- **Enforcement:** a violation suspends Antigravity access only, with an appeal path;
  "no impact on your broader Google account."
- **Conflicting signal, not yet resolved:** some Google forum staff replies (predating
  the ~2026-11-30 revision, per secondary coverage) said orchestrating headless `agy`
  from another third-party agent violates Section 6. The revised text above explicitly
  permits exactly that pattern ("calling it as a tool or subagent from another
  harness"). Treat the written terms as current; re-check if Google staff repeat the
  older guidance anywhere official.

**Reading for this project:** the `acp` backend calling `agy acp` as a subagent from
agent-synedrion matches the explicitly allowed pattern. A2A specifically (vs. ACP, or a
generic third-party harness) isn't named either way.

## OpenAI (Codex / ChatGPT)

**Sources**, read directly on 2026-12-23:
[non-interactive mode](https://learn.chatgpt.com/docs/non-interactive-mode),
[authentication](https://learn.chatgpt.com/docs/auth),
[pricing](https://learn.chatgpt.com/docs/pricing) and the
[Terms of Use](https://openai.com/policies/row-terms-of-use/) (effective 2026-01-01).

- **Scripts are a documented use of Codex, also with a ChatGPT login.** "Non-interactive mode lets
  you run Codex from scripts", and "`codex exec` reuses saved CLI authentication by default."
- **For automation, OpenAI recommends an API key**: "Use API key authentication for programmatic
  Codex CLI workflows, such as CI/CD jobs", and "Don't expose Codex execution in untrusted or
  public environments."
- **The Terms of Use** forbid sharing an account, getting around rate limits, and to "automatically
  or programmatically extract data or Output". They don't mention Codex or scripts. We read the last
  one as not meant for the program OpenAI itself offers for scripts, but no page says so.
- **After the plan's limit**, on Plus and Pro, "eligible requests can automatically use credits you
  already have". No page describes a way to turn that off.
- **"Sign in with ChatGPT" for other apps is something else**: a program for listed partners.
  agent-synedrion is not one of them and doesn't use it. Only the official CLI signs in.

**Reading for this project:** one person who runs the unmodified Codex CLI on their own machine,
with their own login, for questions they ask themselves, is inside what the documentation
describes. No page is about another program starting the CLI for them, neither for nor against. So:
no schedules, no shared logins, and only for users who configure it.

## What each CLI can tell us (checked 2026-12-22, Codex on 2026-12-23)

For choosing a model from a list (M4.5) and for the CLI backends. Claude Code (2.1.355) and Codex
(0.180.0, without a login) were tried on a real installation; Antigravity is from its
documentation only.

| | Claude Code | Codex CLI | Antigravity CLI |
|---|---|---|---|
| List the models | the `initialize` request the Agent SDK sends; no model call | `codex debug models` (JSON) | `agy models` (plain text) |
| Is the user signed in? | `claude auth status` | `codex login status` | `agy login --status` |
| Model that answered | yes, `modelUsage` | no | only the one asked for with `--model`; an unknown one is an error |
| Tokens / cost | both | tokens only | tokens only |
| A way to turn all tools off | yes, `--tools ""` | no single switch; what `codex_exec` does is in ADR-0007 (M4.2) | no switch: `deny` rules, for one run with `--settings` |
| One prompt, JSON result | `-p --output-format json` | `exec --json --ephemeral --ignore-user-config` | `-p --output-format json` |
| Paid extra after the plan's limit | Fable only, if you have usage credits | uses credits you already have | only if you turn on `useG1Credits` |

- **A list is not proof of access.** `claude` lists five models without any login. What a plan
  includes is on [claude.com/pricing](https://claude.com/pricing): Pro includes Opus, Sonnet
  and Haiku, and pays for Fable with usage credits. `claude -p` "bills it without asking"
  ([model configuration](https://code.claude.com/docs/en/model-config)).
- **The `initialize` request is documented only as part of the Agent SDK**
  (`supportedModels()`), not for use without it, so it can change. Its response also holds
  account details: take the model list, never store or log the rest.
- **Codex** retires models often, and what an account sees depends on its plan
  ([models](https://learn.chatgpt.com/docs/models.md)).
- **Antigravity is worker-only by our own choice**, so that nobody loses access because of this
  project (ADR-0007, M4 amendment). The terms don't mention roles. They allow "calling it as a
  tool or subagent from another harness", which is what a worker is. They ban using it as "a
  raw model proxy for an external agent loop" and don't say where that starts, so planning and
  merging are a gray area: only behind the experimental flag.
- **Codex's read-only sandbox can read every file the user can**, also outside its working
  directory. The documentation doesn't say so; a test did (ADR-0007, M4.2).
- **To try before building the `acp` backend** (M6): whether every tool is really off, and which
  files Antigravity can still read. AGENTS.md §7 requires both.
- **Gemini CLI is not worth a backend.** It stopped serving personal Google logins on
  2026-06-18 ([announcement](https://developers.googleblog.com/an-important-update-transitioning-gemini-cli-to-antigravity-cli/)).
  It still works with a paid API key, which LiteLLM already covers.

## What this means for defaults (see ADR-0007)

- Run the official, unmodified CLI only; never read, copy, log or parse its credential
  files (AGENTS.md §7).
- One person, one login: no account rotation, no credential pooling across users —
  banned outright for Antigravity, and exactly what Anthropic's "on behalf of their
  users" language targets.
- No scheduled/unattended CLI runs by default, given Antigravity's terms leave this
  unaddressed and OpenAI recommends an API key for automation.
- Gray-area behavior (anything not clearly inside the patterns above) stays behind an
  explicit experimental flag, off by default, with its own warning.
- Never advertise "use your subscription for free" — these terms change often and the
  user should check them for their own situation, not take this document as the final
  word.
