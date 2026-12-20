# M2: LiteLLM backend and cost

## Goal

An agent can now actually call its configured model through the LiteLLM SDK and report
real token usage and cost on the resulting task's metadata. `agent-synedrion doctor`
checks every configured model with one minimal call and reports whether it's reachable,
whether its price is known, and its labels — without the whole command hanging if one
model is misconfigured or unreachable.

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
- **`.env` loading is a dependency-free 10-line function, not `python-dotenv`.** Adding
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

## Try it

```bash
cp config/models.yaml.example config/models.yaml   # edit with a real model + key_env
cp .env.example .env                                # fill in the key(s) you use
uv run agent-synedrion doctor
```

Shows each configured model's reachability (one real, minimal call), whether its price
is known, and its labels. A model with no key or a bad model id is reported
`reachable: no` with the error printed above the table, in well under 15 seconds —
the rest of the table isn't held up by one bad model.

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

## Read in this order

1. `docs/decisions/0002-bring-your-own-models.md` §4-§5 — why keys are read only here,
   and why cost is never coerced to 0.
2. `agent/backends/litellm_sdk.py` — the real backend this milestone adds.
3. `tests/test_litellm_backend.py` — its behaviour in isolation, including the
   timeout/retry story told in "Why this way" above.
4. `cli.py`'s `doctor` command and `tests/test_doctor.py` — how that behaviour surfaces
   to the user.
5. `tests/test_cost.py` — the same cost guarantee, proven through a real A2A call.
