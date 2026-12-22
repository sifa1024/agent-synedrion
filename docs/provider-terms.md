# Provider terms for CLI backends

Checked 2026-12-21. These are summaries of terms that change often — re-check the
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

**Sources:** OpenAI's developer pricing page and help articles (not independently
fetched line-by-line; summarized from search results, so treat with more caution than
the two entries above — re-check directly before relying on this).

- **"Sign in with ChatGPT" plan usage is a named-partner program, not a general
  mechanism.** Announced 2026-09-29 (DevDay) with roughly 16 launch partners (e.g.
  Cognition's Devin, Notion, Vercel). Plus/Pro users can spend their plan allowance
  inside a *participating* third-party app; unlisted developers must apply to join.
  agent-synedrion is not a listed partner, so this pathway does not apply to it.
- **Codex CLI itself is different from that program.** Signing in to Codex with a
  ChatGPT account is governed by the ordinary ChatGPT Terms of Use, which don't address
  scripted/automated `codex exec` runs one way or the other.
- **OpenAI's own docs point automation at the API-key tier, not the plan-login tier**:
  the developer pricing page recommends the API-key tier "for automation in shared
  environments like CI," while Plus/Pro plan login is framed around ordinary,
  interactive use.

**Reading for this project:** of the three providers, OpenAI's terms give the least
explicit guidance for `codex_exec` specifically. Nothing found says scripted `codex exec`
on a personal Plus/Pro login is banned, but nothing blesses it either the way Anthropic's
and Google's terms do for their CLIs. Despite `codex_exec` being the first CLI backend
implemented (ADR-0007), its automation story is the least settled of the three — treat
it as the one most likely to need a second look as OpenAI's terms evolve.

## What each CLI can tell us (checked 2026-12-22)

For choosing a model from a list (M4.5) and for the backends in M6. Claude Code was tried on a
real installation (2.1.355); the other two are from their documentation only.

| | Claude Code | Codex CLI | Antigravity CLI |
|---|---|---|---|
| List the models | the `initialize` request the Agent SDK sends; no model call | `codex debug models` (JSON) | `agy models` (plain text) |
| Is the user signed in? | `claude auth status` | `codex login status` | `agy login --status` |
| Model that answered | yes, `modelUsage` | not documented | only the one asked for with `--model`; an unknown one is an error |
| Tokens / cost | both | tokens only | tokens only |
| A way to turn all tools off | yes, `--tools ""` | no single switch: `web_search = "disabled"`, and probably `features.shell_tool = false`; none found for `apply_patch` | no switch: `deny` rules, for one run with `--settings` |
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
- **Codex: use an API key for automation**, its docs recommend. A ChatGPT login also works
  with `codex exec`; nothing found forbids it for one's own scripts
  ([authentication](https://learn.chatgpt.com/docs/auth)).
- **To try before building either backend** (M6): whether every tool is really off, and whether
  Codex's read-only sandbox can still read files outside its working directory. The docs don't
  say, and AGENTS.md §7 requires both.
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
  unaddressed and Codex's leave automation unclear.
- Gray-area behavior (anything not clearly inside the patterns above) stays behind an
  explicit experimental flag, off by default, with its own warning.
- Never advertise "use your subscription for free" — these terms change often and the
  user should check them for their own situation, not take this document as the final
  word.
