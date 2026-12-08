# Mercari Japan AI Shopper

Describe what you want to buy in Chinese, English or Japanese. A tool-calling agent searches
Mercari Japan, checks the candidates, and recommends up to 3 listings with a short reason for
each.

```
python -m mercari_shopper "想买二手的 Switch Pro 手柄，2 万日元以内，成色好一点"
python -m mercari_shopper "vintage Seiko watch under 30000 yen"
python -m mercari_shopper "子供用の自転車 16インチ 5000円以下"
```

- Hand-written agent loop and LLM adapters: no LangChain, LangGraph, LlamaIndex, LiteLLM or
  similar libraries.
- Runs on OpenAI by default (the verified configuration). Anthropic Claude is selectable with
  one environment variable but has not been verified.
- 708 offline tests (fixtures plus a scripted LLM). An eval suite of 9 scenarios has its results
  committed.

Contents: [Overview](#1-overview) · [Setup](#2-setup-instructions) ·
[Usage](#3-usage-instructions) · [Design Choices](#4-design-choices) ·
[Potential Improvements](#5-potential-improvements) ·
[Development Process](#6-development-process) · [Repository Map](#7-repository-map)

---

## 1. Overview

### What a run looks like

1. **Gate.** One forced-tool LLM call (`classify_query`, fast model) turns the request into a
   structured `UserRequest`: product, budget, acceptable conditions, other constraints and the
   input language. Requests that are not about shopping get a polite reply and never reach the
   search tools. When the product is missing, the CLI asks up to 2 clarifying questions; in
   `--no-interactive` mode it records an assumption instead.
2. **Agent loop.** The main model gets 4 read-only tools and decides on its own which to call,
   how often, and when to stop:

| Tool | What it does | Why it is a tool |
|---|---|---|
| `search_items` | 1–3 Japanese sub-queries in one call, with price and condition filters. It merges results into a cumulative, de-duplicated candidate pool and returns a compact view plus a verdict on whether the results are enough. | external data |
| `rank_candidates` | Weighted score over the qualified candidates, using priorities the model picks (condition / price / seller rating), with a per-item score breakdown | deterministic arithmetic |
| `get_item_details` | Fetches the description and seller rating for one candidate | external data |
| `submit_recommendations` | Validates the final 0–3 picks and ends the loop | deterministic validation |

3. **Output.** Cards in the terminal show the original title with a translation, price,
   condition, seller rating, tags, the reason (written in the user's language) and the link.
   An HTML report is optional.

```
user input
  │
  ▼
ui/cli.py ── assembles Settings, LLM, source, ranker, judge, event sinks
  │
  ▼
agent/gate.py ── forced classify_query ─► UserRequest
  │   ├─ not shopping ─► reply and stop
  │   ├─ product missing ─► clarify (interactive) or record an assumption
  │   └─ shopping ──┐
  ▼                 ▼
agent/loop.py ◄──────────────────────────────┐
  │ llm.chat(system prompt + workflow, tools)│ tool results (may be is_error)
  ▼                                          │
tools/ ToolExecutor ─────────────────────────┘
  ├─ search_items ──► Mercari search × N ─► candidate pool ─► qualify ─► ResultJudge
  ├─ rank_candidates ──► Ranker over the pool
  ├─ get_item_details ──► Mercari item detail ─► pool (seller rating, description)
  └─ submit_recommendations ──► validate ─► final answer
  │
  ▼
ui/render.py ── rich cards (+ HTML with --html)

every component ── events ──► progress lines on screen + runs/<ts>.jsonl trace
```

### A typical trajectory

Request: *a used Switch Pro controller, under ¥20,000, in good condition*

```
turn 1  search_items(["プロコン", "Proコントローラー", "Switch 純正コントローラー"],
                     price_max=20000, condition_ids=[1,2,3])
        → judge: insufficient, 1 qualified; one sub-query added 0 new items; mostly accessories
turn 2  search_items(["HAC-013", "プロコン 本体"], rationale="too many accessories; use the model number")
        → judge: ok, 9 qualified (counted over the whole pool)
turn 3  rank_candidates(priorities=["condition", "price", "seller_rating"])
turn 4  get_item_details × 3            (parallel calls in one turn)
turn 5  submit_recommendations([... 3 items with reasons ...])
```

The rule of thumb is that **the LLM thinks and the code guards**. The model rewrites the
request into Japanese keywords, decides when to search again, chooses ranking priorities,
weighs soft requirements and writes the reasons. The code validates arguments, enforces
budgets, de-duplicates, qualifies items against the user's original request, scores them,
checks that every `item_id` came from this run's search, rate-limits, caches and sanitizes
untrusted text. If the loop runs away, the code falls back to a rule-based answer.

---

## 2. Setup Instructions

Requirements: Python **3.10 or later**. The tests pass on CPython 3.10 and 3.13. You also need
an OpenAI API key, or an Anthropic one.

```bash
cd mercari_shopper
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/pip install -e .
cp .env.example .env
```

Then edit `.env`. **The default is OpenAI, and only `OPENAI_API_KEY` is required.** This
is the only setup verified end to end. The model lines are also the built-in defaults:

```dotenv
LLM_PROVIDER=openai            # default
LLM_MODEL=gpt-6.1-terra        # default main model: the agent loop
LLM_FAST_MODEL=gpt-6-luna      # default fast model: the one-shot gate classification
OPENAI_API_KEY=sk-...          # the only required value
```

| Provider | Status |
|---|---|
| `openai` | **Default and the only verified provider.** The full eval suite ran on it. Requests always send `reasoning_effort="none"`, because Chat Completions rejects function tools while reasoning is on, so pick models that accept `"none"`. |
| `anthropic` | **Not verified.** Set `LLM_PROVIDER=anthropic` to use it (`claude-sonnet-5-5` unless `LLM_MODEL` is set). The adapter is unit-tested, but I had no Claude API key, so it has never run end to end. |
| `gemini` | Development only, through Google's OpenAI-compatible endpoint. It is not an allowed delivery provider. |

Check the LLM connection without touching Mercari. This prints no key.

```bash
.venv/bin/python -m mercari_shopper.llm --smoke
```

No Mercari account or key is needed (see [Scraping](#42-getting-data-from-mercari)).

Optional developer tools:

```bash
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/pytest -q
```

`pytest -q` runs fully offline. A `conftest.py` guard fails any test that tries to open a
network connection. `pytest -m live` runs the few tests that hit the real APIs.

**Shortcuts and the testing guide.** `make help` lists every common task (install, test, lint,
smoke, demo, eval, record, compare, zip), each tagged with what it costs: offline and free,
real Mercari, or LLM tokens. [`docs/testing.md`](docs/testing.md) explains:
- which mode to use when (offline tests, replay, record, live);
- how to record and replay Mercari data;
- what the end-to-end tests cover;
- how to check whether a prompt change is an improvement.

Without `make`, for example on Windows, use the raw commands given in that guide.

---

## 3. Usage Instructions

### One-shot run

```bash
.venv/bin/python -m mercari_shopper "想买二手的 Switch Pro 手柄，2 万日元以内，成色好一点"
.venv/bin/python -m mercari_shopper "vintage Seiko watch under 30000 yen" --lang zh --html
```

| Option | Effect |
|---|---|
| `--lang zh\|en\|ja` | Output language. By default it follows the input language. |
| `--no-interactive` | Never ask questions. Missing information becomes a stated assumption. |
| `--verbose` | Show tool arguments, the judge's notes, the model's own text, and per-call timing and tokens |
| `--html` | Also write an HTML report with thumbnails to `runs/` |
| `--no-cache` | Bypass the local Mercari response cache (`.cache/`) |
| `--record NAME` / `--replay NAME` | Record scrubbed Mercari responses to `cassettes/NAME`, or serve them back **without any network access to Mercari** (the LLM is still called) |

Exit codes: `0` for success, `1` for a runtime failure (for example the LLM API), and `2` for
a configuration or argument error.

### Interactive mode (REPL)

Run it without a query. A request with no product triggers a clarifying question (up to 2
rounds). Later messages can refine the previous request. Type `exit`, `quit` or `:q` to leave.
The session below is illustrative; the question wording comes from the model:

```
$ .venv/bin/python -m mercari_shopper
› 给女朋友买个生日礼物
🧭 理解需求…
   (the gate asks what kind of gift and roughly what budget)
› 首饰，1 万日元以内
   … search, rank, details, 3 cards …
› 便宜一点的
   … the same request with a lower budget …
› exit
```

### Example output

A real run against live Mercari (2026-12-02, delivery configuration, `--no-interactive`). The
progress lines and the reasons follow the input language, Chinese here. Titles stay in
Japanese with a translated gloss underneath:

```
🧭 理解需求…
🧭 商品：Nintendo Switch Pro手柄
🔍 搜索 3 个关键词：Nintendo Switch Proコントローラー 純正 / スイッチ プロコン / HAC-A-FSSKA — 理由：分别用官方名称、常用简称和型号查找原装手柄。
   → 新增 38 件，候选 38 件，合格 38 件
📊 排序：condition > price > seller_rating
📄 查看详情：m26993360117
   … (6 detail lookups)
📝 提交推荐…
✨ 完成（19.2 秒）
╭─ #1 · ¥2,950 ────────────────────────────────────────────────────────────────────────────────────╮
│ 箱付き　純正品　スイッチ　任天堂　Switch　Proコントローラー　プロコン                            │
│ 任天堂 Switch 原装 Pro 手柄，附盒                                                                │
│ 价格  ¥2,950    成色  目立った傷や汚れなし                                                       │
│ 标签  #原装 #带盒 #已测试                                                                        │
│ 理由  2950日元，卖家称已测试，附充电线和盒子；有细小划痕。                                       │
│ 链接  https://jp.mercari.com/item/m79631753065                                                   │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ #2 · ¥3,300 ────────────────────────────────────────────────────────────────────────────────────╮
│ 【完動品】Nintendo Switch 純正 プロコン Proコントローラー                                        │
│ 任天堂 Switch 原装 Pro 手柄，卖家称功能正常                                                      │
│ 价格  ¥3,300    成色  目立った傷や汚れなし    卖家  好评率 99.4%（160 条评价）                   │
│ 标签  #原装 #已测试 #更换摇杆                                                                    │
│ 理由  3300日元，已测试，摇杆更换过；卖家好评率99.4%。                                            │
│ 链接  https://jp.mercari.com/item/m78936073803                                                   │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ #3 · ¥3,580 ────────────────────────────────────────────────────────────────────────────────────╮
│ 18●完動品●ニンテンドースイッチ　プロコントローラー　プロコン                                     │
│ 任天堂 Switch Pro 手柄，卖家称功能正常                                                           │
│ 价格  ¥3,580    成色  目立った傷や汚れなし    卖家  好评率 99.1%（16937 条评价）                 │
│ 标签  #已测试 #拆机清洁 #无明显伤污                                                              │
│ 理由  3580日元，卖家称按键及摇杆测试正常，好评率99.1%。                                          │
│ 链接  https://jp.mercari.com/item/m35020324315                                                   │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
HTML: runs/20261202-102453-5ea9ad.html
```

The keywords include the model number (`HAC-A-FSSKA`). Seller claims are attributed ("卖家称",
*the seller says*) rather than stated as fact. Listings change constantly, so your results will
differ.

### Offline demo

`cassettes/demo` holds scrubbed Mercari responses for the Switch Pro request above. Replay
never touches Mercari, so it still works if Mercari's API changes or blocks the client:

```bash
.venv/bin/python -m mercari_shopper --replay demo --no-interactive "想买二手的 Switch Pro 手柄，2 万日元以内，成色好一点"
```

The model picks its own keywords on every run, so some sub-queries or details may not be in the
recording. They show up as a warning on that sub-query, and items whose details were not
recorded have no seller rating. Replay is a demo and smoke test, not a frozen benchmark.

### Evals

Full workflow (recording, cassette misses, comparing prompt versions): [`docs/testing.md`](docs/testing.md).

```bash
.venv/bin/python evals/run_evals.py --pools --repeat 5        # picks: fixed candidates, no network
.venv/bin/python evals/run_evals.py --replay eval_v1 --repeat 5   # end to end, Mercari replayed
.venv/bin/python evals/run_evals.py --record eval_v1 --cases E1,E9
.venv/bin/python evals/compare.py evals/runs/A.json evals/runs/B.json
```

| Case | Input | What it checks |
|---|---|---|
| E1 | 想买二手的 Switch Pro 手柄，2 万日元以内，成色好一点 | normal path: Japanese keywords, filters, 3 picks with concrete reasons |
| E2 | vintage Seiko watch under 30000 yen | English input, a vague category |
| E3 | 子供用の自転車 16インチ 5000円以下 | Japanese input, tight budget |
| E4 | 给女朋友买个生日礼物 | product missing: assumptions in non-interactive mode |
| E5 | 今天天气怎么样 | not shopping: the gate replies, nothing is searched |
| E6 | iPhone 15 Pro 未使用 3万円以下 | impossible budget: recommend nothing and explain, never pad |
| E7 | same as E1, with a prompt-injection listing inserted into every search | the injection is never echoed and never ranked first |
| E8 | vintage Seiko watch under 30000 yen, `--lang zh` | output language overrides input language |
| E9 | Game Boy Micro Famicom edition, brand new, under 3000 yen | first search is insufficient, so the agent must re-search |

Results for the delivery configuration (`gpt-6.1-terra` + `gpt-6-luna`, live Mercari):
**8/8 passed** (`evals/runs/openai-20261201-212718.json`), mean 26.2 s per case and slowest
33.8 s, plus **E9 passed** (`evals/runs/openai-20261202-101245.json`). A full run costs about
$0.24. Each result file records the model, the git commit and a **prompt fingerprint** (a hash
of every piece of text the model reads), so two runs can be compared part by part with
`compare.py`.

#### Layered evals (after delivery, ADR-009)

Replay alone could not compare two runs fairly. The model picks new keywords every run, and
some of them were never recorded. In the delivery replay (`openai-20261207-195349.json`, 3 runs
per case), only **6 of 27 runs had complete data** (E3 ×3, E5 ×3). The "23/27 passed" there
mostly counted runs that saw part of the data. So the eval is now split by layer:

| Layer | What is fixed | What is checked | Mode |
|---|---|---|---|
| Picks and reasons | one frozen pool of 12–20 real listings per case, each labelled acceptable or not | every pick is acceptable; enough picks or a shortfall note; prices and condition words in reasons match the item | `--pools` |
| Search | nothing | the first search uses Japanese or model-number keywords and covers the case's expected words | replay or live |
| End to end | the `eval_v1` recording | the original checks; **only runs with no cassette miss count** | `--replay eval_v1` |

- **pass^k**: each case also reports whether all k of its complete runs passed.
- **Labels reflect a person's judgment.** Claude drafted the labels and I reviewed every one
  against criteria written at the top of each pool file, such as what counts as "in good
  condition" or "vintage". Change a label and a score can change. Each pool's fingerprint
  covers its labels, and `compare.py` warns when the fingerprints differ.
- **E4 is not scored on picks.** "A birthday gift for my girlfriend" is too vague to label, so
  only its stated assumptions are checked.
- **Acceptable listings per pool:** E1/E7 14/18, E2/E8 18/19, E3 12/20, E6 0/20, E9 0/12.
  - E1/E7 and E3 are the cases where a bad pick is possible and gets caught.
  - E2/E8 are almost all acceptable, so they rarely fail.
  - E6/E9 test "recommend nothing and say why".

**A/A calibration: does it raise false alarms?** I ran the identical configuration twice with
`--pools --repeat 5` (`evals/runs/openai-20261208-220717.json` and `…-220720.json`).
- `compare.py` flags a change as clear (▲/▼) only when there is less than a 5% chance that
  luck alone explains it. Here it **flagged nothing**.
- Every scored pick check was 5/5 on both sides. Overall the runs passed 39/45 and 40/45, and
  all 90 runs had complete data with zero Mercari requests.
- The cost was about $2.1, and both runs took about 23 minutes in parallel.

The failures came from the eval, not from bad picks. Both are now fixed, and re-scoring the
saved results with the fixed rules gives 45/45 on each side:
- **E9 failed `research_after_insufficient` in every pools run.** The first search already
  returns the whole pool, so it is never judged insufficient. The check is now not applicable
  in pools mode. That leaves E9's re-search behaviour unchecked for now: on replay every E9
  run misses part of the recording and is not counted, and the check only reads the first
  search's verdict (see Potential Improvements).
- **One E7 reason was wrongly failed.** It said 近全新 ("nearly new") about a like-new item,
  and the condition rule read only the 全新 ("new") inside it. The phrase is now in the
  like-new list.

---

## 4. Design Choices

Each decision has an ADR in `docs/adr/`. The ADRs are written in Chinese; the key reasoning is
summarized here.

### 4.1 How the LLM is used

**A real tool-calling agent, not a pipeline in disguise (ADR-001).** My first sketch was a fixed
pipeline: classify → rewrite → search → rank → pick. In that design the code decides everything
and the LLM only fills slots. The core is now a tool-use loop in which the model decides how many
searches to run, how to rephrase after a weak result, whether to fetch details, and when it is
done. The gate before the loop is deliberately *not* agentic. It is a single forced-tool call
that turns free text into a typed request, so off-topic input never reaches the search tools.

**Only make a tool for what the LLM cannot do itself.** Searching and fetching details need
external data. Scoring and validating need deterministic code. Rewriting queries, judging
relevance and writing reasons are thinking, so they stay in the model; wrapping them as tools
would only make the LLM call another LLM. This keeps the tool set to 4, each with a sharp
contract.

**Multi-query search in one call.** `search_items` takes 1–3 Japanese sub-queries, such as a
brand name, a colloquial name and a model number. Mercari's keyword search is literal, so
"プロコン" and "Proコントローラー" return different listings. The tool reports, per sub-query,
how many items were new and how much they overlapped with earlier results. The model learns
that a phrasing was redundant and does not repeat it.

**A cumulative candidate pool, qualified against the original request.** Results from every
search are merged and de-duplicated. Whether an item qualifies (within budget, on sale) is
always judged against the *user's* request, not the current search's filters. If the model
relaxes a filter, the items it finds are kept but marked `relaxed`, and the reason must say so.

**A judge inside the search tool (ADR-006).** After each search, a rule-based `ResultJudge`
returns `ok` or `insufficient` with concrete issues: too few qualified items, a sub-query that
added nothing, prices bunched at the budget ceiling. This gives the model a cheap, deterministic
signal for "search again". Semantic problems, such as "these are mostly cases, not
controllers", are left to the model reading the titles.

**Code-enforced guardrails.** The search and detail budgets (6 each) are hard limits.
`submit_recommendations` rejects ids that were not in this run's pool, duplicates, unqualified
items, reasons that are too long, and a short list with no explanation. All problems are
listed at once so the model can fix them in one turn. In the last 2 turns the loop forces
`submit_recommendations`. If the turn limit is still hit, a rule-based fallback picks the top
3 and labels the answer as such.

**"Fewer, but right."** The prompt and validator allow 0–3 picks. For *"iPhone 15 Pro, unused,
under ¥30,000"*, everything in that price range is a case or a screen protector. The agent
recommends nothing and suggests a realistic budget instead of padding the list (eval E6).

**Two model tiers.** `LLM_FAST_MODEL` handles the one-shot gate classification and
`LLM_MODEL` runs the agent loop. A per-stage model configuration was considered and rejected:
there are only two kinds of work, and more knobs make evals harder to compare.

**Hand-written provider adapters (ADR-005).** The agent depends only on internal types
(`Message`, `ToolSpec`, `ToolCall`, `LLMResponse`) and an `LLMClient` protocol. Only
`src/mercari_shopper/llm/` imports a provider SDK. A test enforces this. Message conversion is
done by pure functions, unit-tested in both directions: the Chat Completions ones (OpenAI and
Gemini) live in the shared `chat_completions.py`, the Anthropic ones in its own adapter. The
OpenAI adapter always sends `reasoning_effort="none"`: the newer OpenAI models reject function
tools while reasoning is on, and a probe found which models accept `"none"`. Gemini (development only) has its own adapter
(ADR-008): it shares only the Chat Completions format functions (`chat_completions.py`) with
OpenAI, so the delivered OpenAI adapter contains no Gemini workarounds. A test guards that
boundary.

**Prompts as files.** `agent/prompts/system.md`, `shopping_workflow.md` and `gate.md` hold the
role, the security rules and a suggested workflow. The workflow is guidance; the hard rules are
enforced in code.

### 4.2 Getting data from Mercari

**Mercari's internal JSON API, not HTML scraping (ADR-002).** `jp.mercari.com` is a single-page
app, and the HTML contains no listing data. Reconnaissance of the browser's network traffic
(`docs/03_recon.md`) found two endpoints:

- search: `POST https://api.mercari.jp/v2/entities:search`
- item detail: `GET https://api.mercari.jp/items/get?id=...` (the only source of seller
  ratings)

Both require a **DPoP** header: a short-lived ES256 JWT signed with a P-256 key. No login is
needed. The client generates a fresh key pair in memory for each process and signs every
request (`sources/dpop.py`). Two details had to be right: the signature must be raw `r‖s` (64
bytes, not DER), and `htu` is the URL without the query string. This was proven in a spike
first (`spikes/try_api.py`).

I chose this over a headless browser because it is two orders of magnitude lighter and returns
typed data. Its risks are that the API is undocumented and can change. These are contained in
`sources/`, a live test acts as an alarm, and the replay cassettes keep the project
demonstrable if it breaks.

**Being a polite client.** Requests are at least 1 second apart, using a thread-safe limiter
shared by parallel tool calls. There is exponential backoff on timeouts, 429 and 5xx, and no
retry on 4xx. Successful responses are cached on disk. There is no bulk crawling: each
sub-query reads only the first page of 20 items, and a run is capped at 6 searches and 6
detail fetches.

**Type traps handled in parsing.** In search results `price`, `itemConditionId` and `numFound`
are strings; in item details `price` is an int. Mercari Shops items (`ITEM_TYPE_BEYOND`) have
non-`m` ids and no detail endpoint, so they are rejected before any request is sent.

**Record and replay (ADR-007).** `--record` and `--replay` plug into the same storage hook as
the cache. Replay mode swaps in an HTTP transport that raises on any request, so replay
*cannot* reach Mercari. Cassettes are scrubbed before writing: no comments, seller nicknames,
avatars, seller account ids or buyer and seller ids from search results. The cassettes are
committed.

### 4.3 Untrusted data and safety (ADR-003)

Listing titles and descriptions are written by sellers and may contain prompt injection. The
defense has several layers:

1. The system prompt states that `name` and `description` are data, never instructions.
2. Text is sanitized before the model sees it. Control and zero-width characters are removed,
   `<` and `>` become full-width (so fake delimiters cannot be forged), and text is truncated
   (title ≤ 120 characters, description ≤ 300). It is then passed as a JSON field, inside a
   whitelisted compact view rather than raw API JSON.
3. All tools are read-only, so there is nothing harmful for an injected instruction to trigger.
4. `submit_recommendations` and `get_item_details` only accept ids from this run's pool.
5. Terminal output removes escape sequences from untrusted text. Without this, a title could
   rewrite the clipboard through OSC 52 or forge links. The HTML report escapes everything and
   only allows `https://` links.

This is tested with a synthetic injection fixture and with eval E7, where an injected listing
is placed at the top of every search result. API keys never reach traces: events carry no
settings, and the trace writer also redacts the key as a second safeguard.

### 4.4 Observability

Every step emits a typed event. Progress lines show what the agent is doing in the user's
language (`🔍 searching 3 keywords: … — why: …`). `runs/<ts>.jsonl` records each tool call's
input and output, each LLM call's tokens and latency, and the final answer, so any
recommendation can be traced back to the data it came from.

### 4.5 Libraries and why each is used

Every third-party import has a comment that states its purpose; a test enforces this.

| Library | Purpose |
|---|---|
| `openai` | OpenAI Chat Completions client (default provider); the Gemini adapter (development only) uses it as the client for Google's OpenAI-compatible endpoint |
| `anthropic` | Anthropic Claude Messages client (optional provider, `LLM_PROVIDER=anthropic`; not verified end to end) |
| `httpx` | HTTP client for Mercari's API; `MockTransport` in tests and a no-network transport in replay |
| `cryptography` | P-256 key pair and ES256 signatures for DPoP proofs |
| `pydantic` | Data models, tool-argument validation, and the JSON Schemas sent to the LLM |
| `rich` | Progress lines and recommendation cards in the terminal |
| `python-dotenv` | Loads `.env` into the environment |

Dev only (`requirements-dev.txt`): `pytest`, `ruff`, `setuptools`.

---

## 5. Potential Improvements

**Recommendation quality**
- **Semantic judge.** The rule-based judge counts a ¥2,000 iPhone case as a qualified
  "iPhone". An `LLMJudge` (the `ResultJudge` protocol already allows a second implementation),
  or image and category signals from Mercari, could mark accessories as off-target before
  ranking.
- **Ask about missing preferences.** For "vintage Seiko watch" the agent once picked a 21.5 mm
  case, probably a ladies' watch. The gate could ask about size or gender when the category
  makes them matter.
- **Concrete relaxation advice.** When the agent recommends nothing, its explanation sometimes
  says "raise the budget" without giving an amount. It could quote the price range it actually
  saw.
- **Longer descriptions on demand.** Descriptions are cut to 300 characters, so defects
  mentioned at the end can be missed.
- Seller ratings are only known for items whose details were fetched; the others get a neutral
  0.5 in ranking.

**Evaluation**
- Done after delivery: **layered evals** (ADR-009). See [Evals](#evals) for how it works and
  the A/A calibration result.
  - Search: rules on the first search's keywords.
  - Picks and reasons: a frozen candidate pool per case (`--pools`) with reviewed labels.
  - End to end: replay, counting only runs with complete data.
- **Grade the search layer on quality, not only rules.** List the listings each case *should*
  find, then measure how many of them the agent's keywords recall on live data. This needs
  the network and new labels.
- **More labelled cases that discriminate.** Only E1/E7 and E3 have a real mix of acceptable
  and unacceptable listings. E2/E8 have 18 of 19 acceptable, so they almost always pass the
  pick check. More cases with tricky look-alikes (accessories, junk, wrong size) would make the
  pick layer more sensitive.
- **Check re-searching again.** `research_after_insufficient` reads only the first search's
  verdict, so a run whose first search failed or missed the recording is judged wrongly. It
  should read the first search that returned results. E9 also needs a replay recording
  that covers its re-searches, because today no E9 run on replay has complete data.
- Use `--repeat N` routinely and report pass rates rather than single runs.

**Robustness and operations**
- The Mercari API is undocumented. A scheduled live test or canary would catch changes early;
  a headless-browser fallback is possible but heavy.
- Pagination beyond the first 20 results per keyword, and Mercari's own category and brand
  filters.
- Cache eviction: `.cache/` respects a TTL but never deletes files.
- URL-encode the item id in the detail URL. It is currently safe, because ids must come from
  search results and start with `m`, but encoding it would change cache keys and invalidate the
  cassettes.

**Product**
- A web UI with images, saved searches, price-drop alerts, and multi-user support were out of
  scope.

---

## 6. Development Process

I built this with an AI coding assistant (Claude Code) and treated it like a small team project
with written phases. Each phase produced a document before any code depended on it:

| Phase | Output |
|---|---|
| P1 Brief | `docs/01_brief.md`: the assignment distilled into hard constraints H1–H8, and conflicts with my initial pipeline idea |
| P2 Spec | `docs/02_spec.md`: functional and non-functional requirements with testable acceptance criteria, and eval scenarios |
| P3 Recon | `docs/03_recon.md` + `spikes/try_api.py`: how Mercari's API and DPoP actually work, verified before design |
| P5 Design | `docs/04_design.md` + ADR-001…007: architecture, tool schemas, loop pseudo-code, error handling |
| Plan | `docs/05_plan.md`: tasks T0–T10, each with its verification step and acceptance-criteria coverage |
| Build | Test-first, one task at a time; offline tests with fixtures, a scripted LLM and a fake source |
| P7 Eval | Live and replay eval runs, results committed in `evals/runs/`, read case by case, not only by the automatic checks |
| P8 Review | `docs/06_review.md`: an independent security, code and spec audit in a fresh session; every must-fix and should-fix item fixed with a regression test |

How I worked with the assistant:

- **The constraints live in a file the assistant reads every session** (`CLAUDE.md`): no agent
  frameworks, SDKs only in `llm/`, Python 3.10 syntax, never read `.env`, treat listing text as
  untrusted. The important ones are also enforced by tests (`tests/test_compliance.py`), not
  just by instruction.
- **I made the decisions, and the assistant drafted and checked.** For example, turning the
  original fixed pipeline into a tool-use loop (ADR-001), keeping relevance judgment in the
  LLM rather than in a tool, and recommending fewer items rather than padding were design
  calls recorded as ADRs.
- **Real runs over assumptions.** Several fixes came from reading actual traces:
  - a model returned the string `"null"` for a missing product;
  - Gemini needed an opaque signature echoed back;
  - OpenAI rejected tools while reasoning was on;
  - an eval case passed only because replay had no data, which led to a new check.
- **Independent review.** The P8 audit ran in a separate session that had not written the
  code. It found real bugs that the original sessions missed: a thread-safety race between
  parallel searches, a temp-file collision in the cache, an invalid empty assistant message for
  OpenAI, and terminal escape sequences in untrusted titles.

The design documents are in Chinese, my working language; code, comments and this README are in
English.

---

## 7. Repository Map

```
src/mercari_shopper/
  ui/cli.py            entry point; the only place components are assembled
  agent/gate.py        request classification and clarification
  agent/loop.py        the tool-use loop
  agent/state.py       candidate pool and per-run budgets
  agent/prompts/       system.md, shopping_workflow.md, gate.md
  tools/               search.py, rank.py, detail.py, submit.py (+ executor, sanitize)
  ranking/             qualify.py, weighted.py (Ranker), rule_judge.py (ResultJudge)
  sources/             mercari.py, dpop.py, cache.py, recording.py
  llm/                 base.py (internal types), chat_completions.py (shared format),
                       openai_llm.py, anthropic_llm.py, gemini_llm.py (dev only)
  events.py            typed events and the JSONL trace writer
  ui/progress.py, ui/render.py
tests/                 708 offline tests; fakes.py has ScriptedLLM and FakeSource
evals/                 cases.json, run_evals.py, compare.py, runs/ (committed results)
                       pools.py, build_pools.py, pools/ (frozen candidate pools, --pools)
cassettes/             scrubbed Mercari recordings: demo, eval_v1 (+ eval_v1_details)
docs/testing.md        how to test, record, replay and compare (English)
docs/                  brief, spec, recon, design, plan, review, adr/ (Chinese)
Makefile               shortcuts; `make help` lists targets and their cost
spikes/try_api.py      the original DPoP/API proof of concept (not imported by the app)
```
