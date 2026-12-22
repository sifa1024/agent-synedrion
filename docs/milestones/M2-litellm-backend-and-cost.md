# M2: LiteLLM backend and cost

## Goal

An agent can now actually call its configured model through the LiteLLM SDK and report
real token usage and cost on the resulting task's metadata. `agent-synedrion doctor`
checks every configured model with one minimal call and reports whether it's reachable,
whether its price is known, and its labels — without the whole command hanging if one
model is misconfigured or unreachable. When a price isn't known, `agent list`/`doctor`
say why and suggest close matches instead of a silent `tier:unclassified`; manual
pricing (and the new `pricing_ref`, for CLI backends whose own model string isn't a real
LiteLLM id) now actually reaches the cost LiteLLM reports, not just the tier.

## Picture it first

```mermaid
sequenceDiagram
    participant D as agent-synedrion doctor
    participant B as LiteLLMBackend
    participant L as litellm.acompletion
    participant P as Model provider

    D->>B: complete(role="doctor", messages=[one-line probe])
    B->>L: acompletion(model, messages, api_key, timeout=15s, num_retries=0)
    L->>P: HTTPS request
    alt reachable
        P-->>L: response + usage
        L-->>B: ModelResponse
        B->>B: completion_cost() -> cost_usd (or None if unmapped)
        B-->>D: BackendReply
    else unreachable or misconfigured
        P--xL: error, or no response within 15s
        L-->>B: raises
        B-->>D: raises (caught, reported as "not reachable")
    end
```

## What changed

| File | Why it exists |
|---|---|
| `agent/backends/litellm_sdk.py` | `LiteLLMBackend`: calls `litellm.acompletion`, maps its response to `Usage`/`cost_usd`, passes `reasoning_effort` only when the model has `cap:reasoning`, and bounds every call with a timeout and a fixed retry count. `build_backend()` constructs one from a `ModelEntry` + its derived `ModelProfile`. |
| `common/settings.py` | `load_dotenv()`: a small, dependency-free `.env` loader (`KEY=VALUE` lines into `os.environ`, never overriding a value the shell already set). Needed so `doctor` (and later `init`/`serve`) can actually see the keys the README's quick start tells the user to put in `.env`. |
| `cli.py` | `agent-synedrion doctor`: loads `.env` and `models.yaml`, makes one minimal call per model, and prints a table of reachable / price known / labels. Failures are reported per-model, not raised. |
| `tests/test_litellm_backend.py` | Unit-level: usage/cost mapping, `reasoning_effort` gating, unmapped-model cost staying `None`. |
| `tests/test_cost.py` | End-to-end: the same two cost behaviours, but through a real A2A call (host → executor → `LiteLLMBackend`), not just the backend in isolation. Supersedes the M0-era placeholder docstring; the third bullet it used to list (ledger sums cost per answer/agent) is `leader/budget.py`, which is M4, not this milestone. |
| `tests/test_doctor.py` | The `doctor` CLI command itself: reachable and unreachable models are both reported without the command crashing or hanging, and a missing `models.yaml` exits cleanly. |
| `agent/profile.py` | `_lookup()` replaces the old `_model_info()`: distinguishes *why* a model has no price (`price_reason`: `not_mapped` / `missing_provider_prefix` / `mapped_without_price` / `lookup_error`) and suggests close matches (`price_suggestions`, via stdlib `difflib`). `_resolved_prices()` now implements the full ADR-0004 "Pricing precedence" chain (manual `pricing` > `pricing_ref` > `litellm` lookup) and records which one won as `pricing_source`. Also the one place that pins LiteLLM's price map to its bundled copy and quiets its console output — see "Why this way". |
| `common/settings.py` | `ModelEntry.pricing_ref`: a LiteLLM model key to price an entry as, for CLI backends (ADR-0007) whose own `litellm` string isn't a real LiteLLM id. |
| `cli.py` | `agent list`/`doctor` print the price-map source once per run, and a reason + suggestions line for any model whose price isn't known. |
| `tests/test_pricing.py` | The four `price_reason` cases, all three `pricing_source` precedence cases, manual pricing reaching the backend's actual cost call (not just the tier), and the no-console-noise guarantee. |

## Why this way

- **`doctor`'s probe uses `timeout=15s, num_retries=0`, not the backend's own defaults
  (`60s`, `1` retry).** Found by actually running `doctor` against a real (missing) key:
  without pinning `num_retries=0`, LiteLLM's default retry-with-backoff policy on a
  failed call multiplied the wait well past a minute for a single misconfigured model —
  exactly the failure mode `doctor` exists to catch quickly. `doctor` passes a shorter,
  zero-retry override through `build_backend(..., timeout=..., num_retries=...)` rather
  than `LiteLLMBackend` having two different personalities.
- **Every `LiteLLMBackend` call still gets *some* timeout (`60s` default) and retry
  budget (`1`, default),** not just `doctor`'s probe — a hung or flaky real task call is
  exactly as bad as a hung `doctor` check, just rarer to notice. Not yet
  user-configurable; a leader-level timeout arrives with M4 (ADR-0003 §4-§5), at which
  point this becomes one layer of defense among several, not the only one.
- **`.env` loading is a dependency-free 10-line function, not `python-dotenv`.** (No longer
  true: ADR-0002's 2026-12-22 amendment replaced it.) Adding
  a dependency needs an ADR (AGENTS.md §7); the README's documented quick start
  (`cp .env.example .env` then run a command) doesn't work unless something loads it,
  and the logic involved is small enough not to justify a new dependency for it.
- **Unknown cost is `None`, caught specifically on `ModelNotMappedError`**, not a bare
  `except Exception` around `completion_cost()` — a real bug in that call should be
  visible, not silently turned into "unknown."
- **`test_cost.py` re-does the A2A round trip test_litellm_backend.py already covers at
  the unit level.** AGENTS.md §6 asks for protocol behaviour to be proven through real
  A2A calls, not just internals; cost reaching task metadata through the executor is
  exactly that kind of behaviour, distinct from the backend computing the right number
  in isolation.
- **`litellm.suppress_debug_info`/the `LiteLLM` logger level/the price-map pin all live
  in `agent/profile.py`, not `litellm_sdk.py` (where the first one used to live).**
  `profile.py` is the one module every path to LiteLLM goes through — a backend can't
  even be built without a profile first — so it's the only place guaranteed to run
  before any LiteLLM call, on every path, including one that never touches
  `litellm_sdk.py` at all (e.g. `agent list`, or a future command that only reads
  profiles). Setting it in `litellm_sdk.py` alone left `agent list`/`doctor` printing
  LiteLLM's red "Provider List" banner whenever a model's id had no resolvable provider.
- **The price map is pinned to LiteLLM's bundled copy
  (`LITELLM_LOCAL_MODEL_COST_MAP=True`), not fetched remotely.** A failed remote fetch
  falls back to the bundled map silently, so the same `models.yaml` could tier
  differently between two runs on the same machine depending on network luck. Pinning
  trades "always the newest price" for "always the same answer"; `agent
  list`/`doctor` report which map is live so this is never a silent surprise. (Asked,
  not assumed — the user chose this over logging the source on every remote fetch.)
- **`price_reason` is one of exactly four values, each from a distinct, directly
  verified LiteLLM failure mode** (not guessed): a model string with no `/` fails inside
  `litellm.get_llm_provider()`, not `get_model_info()` — checked separately so it isn't
  confused with a resolvable-provider model LiteLLM simply has no price for
  (`not_mapped`). `price_suggestions` uses stdlib `difflib` against `litellm.model_cost`
  — no new dependency.
- **A manual/`pricing_ref` price reaches `LiteLLMBackend`'s own cost call via
  `custom_cost_per_token`** (LiteLLM's supported override, confirmed against the
  installed version's `completion_cost()` signature), not just the tier ranking —
  otherwise a user who hand-prices a local or CLI-backend model would see the right tier
  but a cost figure LiteLLM invented from an unrelated lookup.

## Try it

```bash
cp config/models.yaml.example config/models.yaml   # edit with a real model + key_env
cp .env.example .env                                # fill in the key(s) you use
uv run agent-synedrion doctor
```

Shows each configured model's reachability (one real, minimal call), whether its price
is known, and its labels. A model with no key or a bad model id is reported
`reachable: no` with the error printed above the table, in well under 15 seconds —
the rest of the table isn't held up by one bad model. A model id with a typo (e.g. no
`provider/` prefix) shows `price known: no` plus a `missing_provider_prefix` line with
close-match suggestions, and the console never prints LiteLLM's own "Provider List"
banner.

## Tests that show it

`tests/test_litellm_backend.py`:
- `test_complete_maps_usage_cost_and_key` — output text, usage and cost all come from
  the mocked response correctly; the resolved key value and mapped messages are what
  reach `litellm.acompletion`.
- `test_reasoning_effort_only_when_supported` — `reasoning_effort` is only passed when
  the backend was built with `supports_reasoning=True`.
- `test_reasoning_tokens_reported_when_present` — reasoning tokens from the response
  reach `Usage.reasoning_tokens`.
- `test_unmapped_model_cost_stays_unknown` — `ModelNotMappedError` from
  `completion_cost()` becomes `cost_usd=None`, never `0`.

`tests/test_cost.py`:
- `test_real_backend_cost_reaches_task_metadata` — the same cost figure appears on the
  task's `agent_synedrion.cost_usd` metadata after a real A2A `message/send` call.
- `test_unmapped_model_cost_is_unknown_not_zero` — same, for the unknown-cost case.

`tests/test_doctor.py`:
- `test_doctor_reports_reachable_and_unreachable` — one failing model doesn't stop the
  others from being checked and reported.
- `test_doctor_without_models_file_exits_cleanly` — a clear message and exit code 1,
  not a traceback.

`tests/test_pricing.py`:
- `test_not_mapped_reason_and_suggestions` / `test_missing_provider_prefix_reason_and_suggestions`
  / `test_mapped_without_price_reason` / `test_lookup_error_reason` — each of the four
  `price_reason` values comes from the specific LiteLLM failure it names, not a catch-all.
- `test_manual_pricing_wins_over_litellm_lookup` / `test_pricing_ref_used_when_no_manual_override`
  / `test_litellm_lookup_used_when_no_override` — the three-way precedence, and
  `pricing_source` recording which source won.
- `test_manual_pricing_feeds_backend_cost_not_just_tier` — a manual price reaches
  `LiteLLMBackend.complete()`'s own `completion_cost()` call via `custom_cost_per_token`.
- `test_build_profiles_never_prints_provider_list_banner` — the console-noise guarantee,
  independent of `agent list`'s own output formatting.

## Read in this order

1. `docs/decisions/0002-bring-your-own-models.md` §4-§5 — why keys are read only here,
   and why cost is never coerced to 0.
2. `docs/decisions/0004-model-tiers-labels-and-role-assignment.md` §1a "Pricing
   precedence" — the manual/`pricing_ref`/`litellm` chain and the price-map pin.
3. `agent/profile.py`'s `_lookup()`/`_resolved_prices()` — where that chain and the
   `price_reason`/`pricing_source` tracking actually live.
4. `agent/backends/litellm_sdk.py` — the real backend this milestone adds, including how
   a resolved price reaches `completion_cost()` via `custom_cost_per_token`.
5. `tests/test_litellm_backend.py` and `tests/test_pricing.py` — backend behaviour and
   pricing/reason behaviour in isolation.
6. `cli.py`'s `doctor` command and `tests/test_doctor.py` — how reachability surfaces to
   the user.
7. `tests/test_cost.py` — the cost guarantee, proven through a real A2A call.
