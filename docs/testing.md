# Testing, Recording and Replay

This guide covers how to check that the agent works, which command to run when, and what each one
costs. Every `make` target has a raw command next to it for machines without `make`, such as
Windows. Run `make help` to list the targets with their cost tags.

## 1. Four ways to run, and when to use each

The LLM and Mercari can each be real or substituted. Run the cheapest mode that answers your
question.

| Mode | make | Raw command | LLM | Mercari | Cost | Use it for |
|---|---|---|---|---|---|---|
| Offline tests | `make test` | `.venv/bin/pytest -q` | scripted fake | fixtures / fake source | free, ~3 s | every code change |
| Replay | `make demo`, `make eval` | `--replay NAME` | **real** | recorded, **no network** | a few cents | smoke test, demo, before/after comparison of a prompt change |
| Record | `make eval-record CASSETTE=…` | `--record NAME` | **real** | **real**, saved to `cassettes/NAME` | a few cents | new eval cases, topping up a recording |
| Live | `make run Q="…"`, `make live` | plain CLI, `pytest -m live` | real (`run`) / none (`live`) | **real** | a few cents / free | real use; detecting Mercari API changes |

- An API key is needed for every mode that calls the LLM (see the README, Setup). The offline
  tests and `make live` need no key.
- A full eval run (9 cases) on the delivery models costs about $0.25. `REPEAT=5` costs five
  times that.
- Replay never touches Mercari: the HTTP client is replaced by one that raises on any request.
  The LLM is still real, so replay costs tokens.
- For evals there is one more mode, `--pools` (section 4): a real LLM against a fixed set of
  listings per case, with no Mercari source at all.

## 2. Offline tests: what "end to end" means here

`make test` runs about 670 tests in about 3 seconds. A `tests/conftest.py` guard makes any test
that opens a network connection fail. There are three levels:

| Level | Test doubles | What it proves | Examples |
|---|---|---|---|
| Unit | real Mercari JSON fixtures, hand-built items | parsing, DPoP signing, qualification, ranking, judge, sanitizing, adapter format conversion | `test_models.py`, `test_dpop.py`, `test_ranker.py`, `test_llm_adapters.py` |
| Agent | `ScriptedLLM` (returns scripted tool calls) + `FakeSource` | loop control, tool validation, budgets, `item_id` checks, fallback, gate routing, injection handling | `test_loop.py`, `test_gate.py`, `test_tools_*.py`, `test_injection.py` |
| CLI end to end | `ScriptedLLM` + `FakeSource`, wired through the real `main()` | the assembled program: arguments, exit codes, progress output, cards, trace file | `test_cli.py`, `test_evals.py` |

These levels prove that the **code** behaves. They cannot show whether the **model** makes good
choices; that is what evals are for (section 4).

Further guards that run with `make test`:
- `test_compliance.py`:
  - no agent-framework imports;
  - provider SDKs are imported only in `llm/`;
  - every third-party import has a comment that states its purpose.
- `test_recording.py::test_committed_cassettes_are_scrubbed`: every file in `cassettes/` is
  free of other users' data.

Formatting and lint: `make lint` checks without changing anything; `make format` applies fixes.

## 3. Recording and replay

### What gets recorded

`--record NAME` sends every Mercari request to the real API and writes each response to
`cassettes/NAME/<key>.json`. The key is a hash of the method, URL and body. A random search
session id is excluded from the key, so the same request always maps to the same file. Before
writing, `scrub_response()` removes other users' data:
- from item details: the comments, and the seller's nickname, avatar, account id and account
  timestamps;
- from search results: `sellerId` and `buyerId`.

Ratings and counts are kept. The LLM's responses are **never** recorded.

### Recording a cassette

```bash
make eval-record CASSETTE=my_set CASES=E1,E2
# raw: .venv/bin/python evals/run_evals.py --record my_set --cases E1,E2

.venv/bin/python -m mercari_shopper --record my_set --no-interactive "your query"   # one CLI run
```

- Recording into an existing name **adds** files: a request seen before overwrites its old file,
  and every other file is kept. `eval_v1` is the shared benchmark data, so record into it only
  on purpose. `make eval-record` therefore has no default name.
- Before committing, run `make test`. The cassette scan above fails if anything unscrubbed slipped
  in, for example from a hand-edited file.
- Commit the new `cassettes/NAME/` files together with the eval result that used them.

### Replaying

```bash
make demo                                    # Switch Pro demo from cassettes/demo
make eval                                    # all cases from cassettes/eval_v1
make eval EVAL_SET=my_set CASES=E1,E2
# raw: .venv/bin/python evals/run_evals.py --replay eval_v1 [--cases E1,E2] [--repeat N]
```

### The limit of replay: cassette misses

The model chooses its own keywords on every run, and a recording only contains the requests made
while recording. When replay asks for something that was not recorded:
- that sub-query (or that item detail) fails with a clear "cassette miss" message;
- the other sub-queries still run;
- the agent carries on with what it has;
- the progress line shows a warning, and items whose details were missed have no seller rating.

The eval report counts misses for each run and marks a run with any miss as `data_complete:
false`. Such a run saw less data than it would have live, so its verdict says more about the
recording than about the model: pass counts, per-check rates and pass^k in the report, and the
pass rates in `compare.py`, count only runs with complete data, and show how many runs that was
("complete / all"). Older result files lack the field; it is inferred from their miss count.
The older check `not_starved_by_cassette` (a miss left the candidate pool empty) is kept so those
files still read the same. For this
reason replay is a smoke test and a demo tool, not a frozen benchmark. The frozen benchmark is
the pools mode in section 4: there the search returns the same listings whatever the keywords.

## 4. Evals: does the model make good choices?

`evals/cases.json` defines E1–E9: the normal path, three input languages, a missing product, a
request that is not shopping, an impossible budget, prompt injection, a language override, and a
first search that must come back insufficient. Each case has automatic checks:
- the number of recommendations;
- the language and length of each reason, and whether it cites concrete data;
- an explanation when there are fewer than 3 picks;
- no search for requests that are not shopping;
- a new search after an insufficient first result;
- the injected text is never echoed and the injected item is never ranked first;
- the reasons tell the truth (AC-16-5): every price with a currency marker (`¥4,999`, `4999円`,
  `4999日元`, `4,999 yen`, `JPY`) equals the item's price, and a reason that says new (全新,
  新品, brand new) or like new (接近未使用, 未使用に近い, like new) matches the item's
  condition. Years, model numbers and "new battery" are not claims about the item;
- the first search uses market keywords (AC-16-6): every sub-query has kana or kanji, is a model
  number (`HAC-A-FSSKA`), or is made of the case's `expect_keywords` plus such words; and one
  sub-query contains an expected keyword. Chinese written only in kanji is not caught.

The last two read only the result file and the trace, so old runs can be re-scored offline
with `fact_checks()` and `keyword_checks()` in `evals/run_evals.py`.

```bash
make eval                         # replay, every case once
make eval REPEAT=5                # pass rates instead of one lucky or unlucky run
make eval-record CASSETTE=eval_v1 # live Mercari, also tops up the shared recording
```

Each run writes:
- `evals/runs/<provider>-<time>.json`: the summary, with the model, `http_mode`, cassette, git
  commit plus uncommitted files, a **prompt fingerprint**, and per case the checks, duration,
  tokens, recommendations and cassette misses;
- `evals/runs/<provider>-<time>/<case>.jsonl`: one full trace per case.

### Fixed candidate pools: the pick layer (`--pools`)

Replay cannot freeze the data, because the model picks new keywords on every run. Pools mode
freezes it at the source (ADR-009):

```bash
.venv/bin/python evals/build_pools.py --plan          # offline: pool sizes, backfill requests
.venv/bin/python evals/build_pools.py                 # offline: (re)build evals/pools/*.json
.venv/bin/python evals/run_evals.py --pools --repeat 5   # real LLM, no network
```

- `evals/pools/<case>.json` (E1–E4, E6–E9) holds up to 20 listings the agent really saw in the
  `eval_v1` runs: recommended ones first, then qualified ones, then a few the code never
  qualified. Each listing has whitelisted `Item` fields only (no comments, seller nickname or
  avatar) plus a label: `acceptable` (true / false) and a one-line `why`.
- `build_pools.py` is deterministic: the same cassettes and traces give the same bytes. It keeps
  existing labels when it rebuilds, and resets `labels_reviewed` if the listings changed. E1/E7
  and E2/E8 share their input, so they get the same listings.
- `build_pools.py --backfill` is the only part that uses the network: it records missing item
  details (Mercari only, no LLM, at least 1 s apart) into `cassettes/eval_v1_details`, through
  the same scrubbing hook as `--record`. `eval_v1` itself is never changed.
- In `run_evals.py --pools` every search returns the whole pool, whatever the keyword, price or
  condition filter; details come from the pool; an id outside it is unavailable. No
  `MercariSource` is built, so there are no requests and no cassette misses. E7 still gets its
  injected listing on top. The report says `http_mode: "pools"` and records each pool's
  fingerprint (a hash of listings and labels).
- Pick scoring (AC-16-4): `pick_acceptable` (every pick is labelled acceptable; an id outside
  the pool never is) and `pick_enough` (at least min(3, acceptable) picks, or a shortfall note;
  with nothing acceptable, no picks and a note). **Labels drafted but not reviewed by a person
  (`labels_reviewed: false`) are not scored**: the run line shows `pick 未审定`, and the checks
  stay out of the pass rates. Until the labels are reviewed (plan T15), pools mode already gives
  every other check on identical data.
- What it cannot tell you: how good the search was, since the search is frozen. The keyword
  rules and end-to-end replay cover that layer.

**Read the recommendations, not only the checks.** The checks catch structural failures. Whether
a 21.5 mm watch suits the request is a judgment only a person makes.

## 5. Checking whether a prompt change is an improvement

1. Add a case to `evals/cases.json` that reproduces the problem, with a check that can detect it
   if possible.
2. Run a baseline: `make eval REPEAT=5`, and note the result file (A).
3. Change the prompt (`agent/prompts/*.md`, a tool description, or a schema field description).
4. Run it again with the same arguments, giving result file B.
5. `make compare A=evals/runs/A.json B=evals/runs/B.json`. It prints:
   - which prompt parts changed (from the fingerprint) and whether the code may also differ;
   - warnings when the comparison is unfair: not a replay (pools mode counts as fair), a
     different cassette, a different model, cassette misses, pools on one side only, or a
     different pool fingerprint for some case (changed listings or labels); and a note naming
     the cases whose pick labels are not reviewed (未审定);
   - per case, the checks whose pass rates changed, with a **luck** column: the chance of a gap
     at least this big if A and B were equally good. ▲ / ▼ only when that chance is under 5%;
     otherwise ▲? / ▼? (could be luck). ≠ means applicable on one side only. Rates and luck
     count only runs with complete data (no cassette miss); a `data_complete` row under each
     case shows complete runs / all runs per side, and a side with no complete run shows `-`
     (its check rows are then left out). The overall line gives both counts;
   - per case, the cost (duration, LLM calls, tokens): the mean, and each side's lowest–highest
     value over its runs (all runs, complete or not). ↑ / ↓ only when the two ranges do not
     overlap; ~ when they overlap (within the wobble); ? when a side has a single run.
6. For tool-description changes, also compare the traces: how many argument errors, how many
   keywords and in which language, and whether `get_item_details` was used.

Rates from `REPEAT=1` are 0/1 or 1/1, which is luck. Use at least 5 runs before concluding
anything, and more on the case you are changing: with 5 runs a side only 5/5 → 1/5 (or worse)
is clear; with 10, 10/10 → 5/10; with 20, 20/20 → 15/20. More runs do not fix cassette misses
or a wrong check: those repeat the same error every run, so rule them out first.

## 6. Reading a trace

Every CLI run writes `runs/<time>-<id>.jsonl`, and every eval case writes one under
`evals/runs/`. The trace has one JSON event per line:

| Event | Contains |
|---|---|
| `RunStarted` | provider, models, `http_mode`, cassette (never the key) |
| `LLMCalled` | `stage` (`gate` or `agent`), turn, tools called, tokens, latency, the model's own text |
| `ToolStarted` / `ToolFinished` | arguments; the exact (sanitized) content returned to the model; errors |
| `GateDone`, `ClarifyAsked` | the parsed request, assumptions, clarification rounds |
| `FinalReady` | the recommendations, duration, token and budget totals |

`--verbose` shows the same information live, and prints the trace path at the end. Typical
questions it answers:
- Why was this item picked? Look at the `rank_candidates` breakdown and the item's
  `get_item_details` result.
- Why did it search again? Look at the judge verdict in the previous `search_items` result.
- Where did the time go? Add up `duration_ms` for `LLMCalled` versus the tool events.

## 7. Before submitting or after a big change

```bash
make lint && make test     # free
make smoke                 # LLM key and tool calling
make demo                  # end to end with the real model, Mercari replayed
make live                  # is Mercari's API unchanged?
make zip                   # git archive of HEAD
```
