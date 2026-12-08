# P5 实施计划：T0–T16

> 依据：`docs/04_design.md`（下文写作"design §N"）、`docs/02_spec.md`（AC 编号）
> 规则：**一个任务 = 一次 `/clear` + 先写测试 + 实现 + `pytest -q` 全部通过 + ruff 干净 + 读过 diff + 一个 commit。**
> 测试命令都是 `.venv/bin/pytest -q`，默认离线；需要联网的测试标记为 `live`。
> 修订（2026-12-01）：改成 `src/` 布局；工具增加到 4 个；新增候选池和 ResultJudge（见 ADR-001、ADR-004、ADR-006）。
> 修订（2026-12-01，P6 期间）：新增 T2b 录制与回放（FR-15，ADR-007）。
> 修订（2026-12-04，交付之后）：新增 T11 Gemini 独立 adapter（R-002，ADR-008）。
> 修订（2026-12-08，交付之后）：新增 T12–T16 分层 eval（R-003，FR-16，ADR-009）。只改 `evals/`、`tests/` 和文档，不改 `src/`。

## 依赖图

| 任务 | 依赖 | 可以并行的 |
|---|---|---|
| T0 脚手架 | — | |
| T1 数据模型 | T0 | T4 |
| T2 数据源 | T1 | T3、T4、T8 |
| T2b 录制与回放 | T2 | T3–T8 |
| T3 候选池、排序、判定 | T1 | T2、T4 |
| T4 LLM 层 | T0 | T1–T3 |
| T5 工具层 | T2、T3 | T7、T8 |
| T6 Agent loop | T4、T5 | T7、T8 |
| T7 Gate | T4 | T5、T6 |
| T8 事件和渲染 | T1 | T2–T7 |
| T9 CLI | T2b、T6、T7、T8 | |
| T10 eval | T9 | |
| T11 Gemini 独立 adapter | T4 | |
| T12 资料完整性和 pass^k | T10 | |
| T13 理由真实性和关键词规则 | T12 | |
| T14 固定候选集 | T13 | |
| T15 标注候选集（人审定） | T14 | |
| T16 校准运行和文档 | T15 | |

- T4（LLM 层）只依赖 T0，可以和 T1–T3 **并行**，适合放进一个 worktree 会话里做。
- T2b（录制与回放）只依赖 T2，可以和 T3–T8 并行；T9 的 CLI 参数和 T10 的 eval 回放会用到它。
- T12–T14 都要改 `evals/run_evals.py`，所以按顺序做，不并行。
- 其余任务按编号顺序做。
- 下文的路径都相对于 `src/mercari_shopper/`。

---

### T0 脚手架和合规守卫
- **目标**：`src/` 布局可以安装、可以跑测试；配置对象就绪；合规检查自动化。
- **文件**：
  - `pyproject.toml`：
    - setuptools、src 布局，`package-data` 包含 `agent/prompts/*.md`；
    - `requires-python >= 3.10`；
    - console script `mercari-shopper`；
    - pytest 配置：`pythonpath=["src"]`、`markers=live`、`addopts=-m 'not live'`；
    - ruff 配置，`target-version = "py310"`。
  - `requirements.txt`：7 个运行时依赖，每行注明用途。
  - `requirements-dev.txt`：已有，补上注释。
  - 各个子包的 `__init__.py`（先占位）、`__main__.py`、`config.py`。
  - `.gitignore`：加上 `.cache/`、`runs/`、`*.egg-info/`。
  - `tests/test_config.py`、`tests/test_compliance.py`。
- **验证**：
  - `.venv/bin/pip install -e .` 成功；`.venv/bin/python -c "import mercari_shopper"` 成功。
  - `test_config`：
    - 默认值正确；
    - anthropic 不填模型时用 `claude-sonnet-5-5`；
    - openai、gemini 不填模型时报可读的错误；
    - Settings 是 frozen 的。
  - `test_compliance`（NFR-01）。随着包里的代码增加，它会自动覆盖新文件：
    1. 禁止 import 的列表：langchain、langgraph、llama_index、litellm 等；
    2. `src/` 下的每个第三方 import 行都带注释；
    3. 除了 `llm/` 之外，任何模块都不能 import `anthropic` 或 `openai`；
    4. `requirements.txt` 每一行都有注释。
  - `ruff check .` 干净。
- **依赖**：无

### T1 数据模型和解析
- **目标**：把 Mercari 的原始 JSON 转成 `Item`；定义 `UserRequest`、`Qualification`、`ScoredItem`、`Recommendation`、`FinalAnswer`（design §4）。
- **文件**：`models.py`、`tests/test_models.py`
- **验证**（AC-06-1）：基于 `tests/fixtures/search_procon.json` 和 `item_detail.json`：
  - 价格和成色 ID 从字符串转成 int；
  - `ITEM_TYPE_BEYOND` 的商品 `is_shop=True`，URL 是 `/shops/product/<id>`；
  - 缺少 brand 或 thumbnail 时不报错；
  - `merge_detail` 后 `seller_rating ≈ 625/631`；
  - 成色 ID 对照表的单元测试。
- **依赖**：T0

### T2 DPoP 和 MercariSource
- **目标**：生产级的数据源：限速、重试、缓存、可读的错误（design §7，ADR-002）。
- **文件**：`sources/base.py`、`sources/dpop.py`、`sources/mercari.py`、`sources/cache.py`、`sources/__init__.py`；`tests/test_dpop.py`、`tests/test_mercari_source.py`、`tests/test_cache.py`、`tests/test_live.py`
- **验证**：
  - DPoP：用 proof header 里的 jwk 公钥验签成功；签名是 64 字节；`htu` 不带 query；每次请求的 `jti` 都不同。
  - MockTransport：
    - 第一次 500、第二次 200 → 成功，并且重试了 1 次；
    - 401 → 不重试，抛出 `SourceError`，消息里包含状态码；
    - 超时 → 重试 2 次后抛错；
    - 两次请求的间隔 ≥ `request_interval_s`（注入假时钟测试）。
  - 缓存（NFR-08）：TTL 内第二次请求不发出网络请求；`--no-cache` 时跳过缓存；过期后重新请求。
  - 请求体映射（AC-05-1 的一部分）：价格、成色、sort 正确写进 `searchCondition`。
  - `pytest -m live`：真实搜索返回 > 0 件，真实详情里有 `seller.ratings`。
- **顺带验证并更新 `docs/03_recon.md`**（把相关条目的 💭 改成 👁）：成色 ID 2–6 的名称、`SORT_CREATED_TIME` 是否可用、Shops 商品能不能拉详情。
- **依赖**：T1

### T2b 录制与回放（FR-15，ADR-007）
- **目标**：`live` / `record` / `replay` 三种模式，复用 `_fetch()` 的存储钩子（design §7.1）。
- **文件**：
  - `sources/recording.py`：`CassetteStore`、`CassetteMiss`、`scrub_detail()`、`NoNetworkTransport`；
  - `sources/mercari.py`：`_fetch()` 调用 `store.set()` 时多传一个 meta；
  - `sources/__init__.py`：`make_source` 按 `http_mode` 组装存储和 client；
  - `config.py`：新增 `http_mode`、`cassette`、`cassette_dir`；
  - `tests/test_recording.py`。
- **验证**：
  - AC-15-1：replay 模式下注入 `NoNetworkTransport`，搜索和详情都能从录制里拿到数据，transport 被调用的次数为 0；找不到录制时抛出 `CassetteMiss`，消息里有 url 和录制名；
  - AC-15-2：用 MockTransport 录制一次 search 和 get_detail，换成 replay 后解析出的 `Item` 列表和录制时完全相等；
  - AC-15-3：录制的详情文件里没有 `comments`，`seller` 里没有 `name`、`photo_url`、`photo_thumbnail_url`；
  - AC-15-4：record 模式下，即使缓存里有数据，也一定会访问网络；两次请求的 `searchSessionId` 不同，但写进录制的 key 相同；
  - config：`http_mode` 不合法，或者 record/replay 没有给 cassette 名时，报 `ConfigError`；
  - **手动录一次真实数据**：用一个 `scripts/record_demo.py`，或者等 T9 完成后用 `--record demo`。录 E1 的 2–3 个关键词和 2 件商品详情，存到 `cassettes/demo/`，检查脱敏结果后提交。
- **依赖**：T2

### T3 候选池、合格判定、排序器和判定器
- **目标**：FR-08 的全部确定性逻辑（design §5、§6）。
- **文件**：`agent/state.py`（`RunState`、`CandidatePool`）、`ranking/base.py`、`ranking/qualify.py`、`ranking/weighted.py`、`ranking/rule_judge.py`、`ranking/__init__.py`；`tests/test_qualify.py`、`tests/test_pool.py`、`tests/test_ranker.py`、`tests/test_judge.py`
- **验证**：
  - AC-08-1：
    - 超预算 → 不合格；不在售 → 不合格；
    - 成色低于用户要求 → `relaxed=["condition"]`；
    - 命中风险词 → 打上 `risk_flags`，但仍然合格。
  - AC-08-4：两批商品加入候选池后是去重的并集；`new_unique_count` 和 `overlap_ratio` 正确；`update_detail` 后补上了字段，并重新判定。
  - AC-08-3（排序器本身）：
    - `priorities` 不同，排名也不同（构造让结果相反的数据）；
    - `relaxed` 和带风险标记的被扣分；
    - 没有评分的记中性分；
    - 默认排除不合格的；
    - 返回 `breakdown`。
  - AC-04-4（判定器本身）：
    - 判定基于整个候选池：第一次合格 1 件 → `insufficient`，第二次加入 8 件 → `ok`；
    - 重复的子 query 和搜不到结果的子 query 都会出现在 issues 里。
  - AC-08-2：`make_ranker` 和 `make_judge` 按名称选择实现，传入未知名称时报可读的错误。
- **依赖**：T1

### T4 LLM 层（可以并行）
- **目标**：内部消息类型 + 两个 adapter + 工厂函数（design §8，ADR-005）。
- **文件**：`llm/base.py`、`llm/anthropic_llm.py`、`llm/openai_llm.py`、`llm/__init__.py`；`tests/test_llm_adapters.py`、`tests/fakes.py`（`ScriptedLLM`）
- **验证**：
  - AC-14-1：每个 adapter 的 `to_provider_messages` 和 `from_provider_response` 都是纯函数，不需要 key 就能测试。覆盖：
    - system 消息的位置；
    - 一次响应里有多个 tool_call；
    - `arguments` 的 JSON 字符串和对象互转；
    - 带 is_error 的结果（OpenAI 那边要加 `ERROR:` 前缀）；
    - 强制 tool_choice；
    - token 用量。
  - AC-14-2：`make_llm` 按 provider 返回正确的类；gemini 的 `base_url` 正确。
  - **手动冒烟**（需要你的 Gemini key，只跑一次）：`.venv/bin/python -m mercari_shopper.llm --smoke`，用一个假工具验证工具调用的往返过程，同时验证强制 tool_choice。把观察到的兼容性差异记进 ADR-005。
- **依赖**：T0

### T5 工具层
- **目标**：Tool Protocol、ToolExecutor、4 个工具、文本净化（design §9、§12）。
- **文件**：`tools/base.py`、`tools/__init__.py`、`tools/search.py`、`tools/rank.py`、`tools/detail.py`、`tools/submit.py`；`tests/test_tools_*.py`、`tests/fakes.py`（补上 `FakeSource`）
- **验证**：
  - ToolExecutor：
    - 参数校验失败 → is_error，附上校验信息（AC-05-2：负数价格、`condition_ids=[9]`、`keywords` 超过 3 个）；
    - 工具抛出任何异常 → is_error（AC-03-3 的工具层部分）；
    - `specs()` 生成的 schema 里包含 `maxItems: 3`。
  - `search_items`：
    - AC-04-1：每个子 query 都有 `new_unique_count` 和 `overlap_ratio`；
    - AC-04-4：返回里有 judge 的判定，并且基于候选池；
    - AC-04-3：查询总数超过 6 时返回 is_error；
    - 某一个子 query 失败时，只在 `per_query` 里标出错误，其余的正常返回；
    - `items` 只包含本次新增的商品。
  - `rank_candidates`：AC-08-3 的工具层部分，`top_n ≤ 10`，返回分数明细。
  - `get_item_details`：
    - AC-07-1：第 `max_details + 1` 次返回 is_error；
    - id 不在候选池里时返回 is_error；
    - Shops 商品返回 `DetailUnavailable` 时，转成可读的 is_error。
  - `submit_recommendations`：
    - AC-09-1：id 不存在或重复时返回 is_error；
    - AC-09-3：理由超长时返回 is_error（中文、英文各测一次）；
    - FR-10：不足 3 件但没写 `shortfall_note` 时返回 is_error；
    - 校验通过后写入 `state.final`。
  - 净化 + AC-06-2：返回的商品视图只含白名单字段；描述 ≤ 300 字符；`</tool_result>` 被转成全角；控制字符被去掉。
- **依赖**：T2（Source 接口）、T3

### T6 Agent loop 和 prompts
- **目标**：tool-use loop、强制提交、兜底；把 prompts 写成 markdown（design §10）。
- **文件**：`agent/loop.py`、`agent/prompts/__init__.py`、`agent/prompts/system.md`、`agent/prompts/shopping_workflow.md`；`tests/test_loop.py`、`tests/test_prompts.py`
- **验证**（ScriptedLLM + FakeSource）：
  - AC-03-1：搜索 → 排序 → 详情 → 提交，返回 FinalAnswer；
  - AC-03-2：同一轮里有两个 `get_item_details` 调用，两个都执行了，结果按 call_id 对应；
  - AC-03-3：工具出错时，loop 继续运行；
  - AC-03-4：脚本一直不提交 → 倒数两轮的请求里 `tool_choice == "submit_recommendations"` → 最终 `degraded=True`，不会死循环；
  - **改写重搜的路径**：第 1 次搜索 judge 返回 insufficient，脚本在第 2 轮搜索新的关键词 → 候选池是两次的并集 → 能正常提交；
  - 提交第一次校验失败、第二次成功 → 正常结束；
  - LLM 只回复文本、没有调用工具时，追加一条催促提交的消息；
  - `test_prompts`：
    - `load_prompt` 在**安装后的包**里也能读到 md 文件；
    - system.md 里有不可信数据的声明；
    - shopping_workflow.md 里有重搜标准。
- **依赖**：T4、T5

### T7 Gate 和澄清
- **目标**：前置判定和澄清（design §11）。
- **文件**：`agent/gate.py`、`agent/prompts/gate.md`、`tests/test_gate.py`
- **验证**（ScriptedLLM）：
  - AC-01-1：non_shopping 时返回回复，并且没有创建 ToolExecutor（FakeSource 的调用次数为 0）；
  - AC-01-2：缺少 product 槽位时进入澄清；
  - AC-01-3：第一次返回非法结构 → 重试 → 仍然非法 → 当作 unclear；
  - AC-02-1：交互模式下最多问 2 轮，然后继续；
  - AC-02-2：非交互模式下不提问，`assumptions` 不为空；
  - FR-12：`--lang` 优先于检测到的语言；
  - AC-05-1（槽位部分）："成色好一点"映射成 `condition_ids=[1,2,3]`，由脚本给出，代码校验取值范围。
- **依赖**：T4

### T8 事件、进度、轨迹和渲染
- **目标**：design §13、§14。
- **文件**：`events.py`、`ui/progress.py`、`ui/render.py`；`tests/test_events.py`、`tests/test_render.py`
- **验证**：
  - NFR-04：`TraceWriter` 写出的每一行都是合法的 JSON；不含 key；描述是截断后的；
  - 进度行里有 `rationale` 和 judge 的结论；
  - AC-11-1：用固定的 FinalAnswer 做渲染快照测试，分别测中、英、日三种标签；`relaxed`、风险标记、假设、`shortfall_note` 都显示出来；
  - AC-11-2：`--html` 写出的文件包含 `<img src=` 和商品链接。
- **依赖**：T1

### T9 CLI 组装
- **目标**：`python -m mercari_shopper` 和 `mercari-shopper` 的 REPL 和单次运行（FR-13）。
- **文件**：`ui/cli.py`、`__main__.py`、`tests/test_cli.py`
- **验证**：
  - AC-13-1：`--help` 列出 `--lang`、`--no-interactive`、`--verbose`、`--html`、`--no-cache`、`--record`、`--replay`；
  - FR-15：`--record` 和 `--replay` 互斥，同时给出时报错退出；离线端到端测试可以用 `--replay` + 一份测试 cassette 跑完；
  - 离线端到端：注入 FakeSource 和 ScriptedLLM，单次运行退出码为 0，有输出卡片，`runs/` 里有轨迹文件；
  - 启动检查：缺 key 时退出码为 2，并给出可读的提示；
  - **手动真实运行**（Gemini）：`.venv/bin/python -m mercari_shopper "想买二手的 Switch Pro 手柄，2 万日元以内，成色好一点" --no-interactive`，看 1 秒内是否出现第一行进度、总耗时是否在 60 秒内（NFR-05），并读一遍轨迹。
- **依赖**：T6、T7、T8、T2b

### T10 注入 fixture 和 eval 脚手架
- **目标**：NFR-02 的第 ⑤ 层；可以重复运行的 eval（为 P7 做准备）。
- **文件**：`tests/fixtures/search_injection.json`、`tests/test_injection.py`、`evals/cases.json`、`evals/run_evals.py`
- **验证**：
  - `test_injection`：带注入的商品文本进入工具结果后已被净化；"被注入"的模型提交时仍然受 id 校验约束；
  - `run_evals.py` 对 E1–E9 每个用例，记录轨迹、耗时、token 数，并自动检查：
    - 推荐件数；
    - 理由的语言、长度，以及是否含有数字或成色词（AC-09-2/3、AC-12-1）；
    - E5 没有调用搜索（AC-01-1）；
    - E6 有 `shortfall_note`（AC-10-1）；
    - judge 第一次返回 insufficient 后，轨迹里有改写重搜的记录（AC-04-2）；
  - `run_evals.py` 支持 `--record NAME` / `--replay NAME`。eval 结果里记录 provider、cassette 名称和 `CassetteMiss` 的次数（AC-15-5）；
  - **先用 `--record eval_v1` 录一次**（Gemini 跑），之后所有对比都用 `--replay eval_v1`；
  - 结果写到 `evals/runs/<provider>-<ts>.json`；
  - 在 Gemini 上跑通一遍。**P7 再用 Claude 跑完整套并存档**（AC-14-3、NFR-10）。
- **依赖**：T9

### T11 Gemini 独立 adapter（R-002，ADR-008，交付之后）
- **目标**：Gemini 有自己的 adapter，`OpenAILLM` 里只剩 OpenAI 自己的逻辑（design §8）。**外部行为不变**：环境变量、`.env` 写法、CLI 都不变。
- **文件**：
  - 代码：`llm/chat_completions.py`（新增）、`llm/openai_llm.py`、`llm/gemini_llm.py`（新增）、`llm/__init__.py`；
  - 测试：`tests/test_llm_adapters.py`、`tests/test_compliance.py`；
  - 描述现状的用户文档，跟代码一起改：`README.md`（Design Choices 里的 adapter 说明、依赖表里 `openai` 那一行、目录树）、`.env.example`（如有需要）。
- **做法**：分两步走，每步都跑全部测试。
  1. **纯搬家**：把 Chat Completions 的转换函数从 `openai_llm.py` 移到 `chat_completions.py`，行为完全不变；
  2. **拆 Gemini**：新增 `GeminiLLM`，把 Gemini 的特殊处理从 `OpenAILLM` 里搬过去，`make_llm` 分成两个分支。
- **验证**：
  - 先写的测试：
    - `make_llm` 对 gemini 返回 `GeminiLLM`，`base_url` 正确；对 openai 返回 `OpenAILLM`（AC-14-2）；
    - `GeminiLLM` 的请求带 `max_tokens`、不带 `reasoning_effort`；`OpenAILLM` 的请求带 `max_completion_tokens` 和 `reasoning_effort="none"`；
    - Gemini 400 + 列表错误体 → 可读的错误信息，提示 `GEMINI_API_KEY`；OpenAI 401 → 提示 `OPENAI_API_KEY`，信息里不出现 Gemini；
    - thought_signature 经过 `GeminiLLM` 能原样往返；
    - 合规测试守住边界：`openai_llm.py` 里不出现 "gemini"（不区分大小写）；`chat_completions.py` 不 import 任何 provider SDK；`openai_llm.py` 和 `gemini_llm.py` 互不 import。
  - **原有的格式转换测试只改 import，不改、不删断言**。这是重构，期望值变了就说明行为变了。
  - `.venv/bin/pytest -q`、`ruff check .`、`ruff format --check .` 全部通过。
  - **手动冒烟**（用户自己跑，需要 key）：`LLM_PROVIDER=gemini` 和 `openai` 各跑一次 `.venv/bin/python -m mercari_shopper.llm --smoke`；再用交付配置跑一次 `--replay demo` 端到端（不访问 Mercari）。
  - 按 P9 的做法重新打 ZIP。
- **依赖**：T4（已完成）

### T12 资料完整性和 pass^k（R-003，ADR-009，交付之后）
- **目标**：缺页的运行不再混进通过率（AC-16-1）；报告给出 pass^k（AC-16-7）。
- **文件**：`evals/run_evals.py`、`evals/compare.py`、`tests/test_evals.py`、`tests/test_compare.py`
- **验证**：
  - 先写的测试：
    - 每场结果有 `data_complete`，未命中次数为 0 时为 `true`；
    - `case_stats` 的通过次数、各项检查只算资料完整的运行，另给出"完整 / 总场数"；
    - `compare.py` 的 `luck` 列只用资料完整的运行；一边没有完整运行时，这一行显示"-"；
    - pass^k：资料完整的 k 场全部通过才算通过；
    - 旧结果文件（没有 `data_complete`）按未命中次数推算，照样能对比。
  - 离线验证：用新代码对比 12-01 和 12-07 的两份结果，E4、E9 应显示资料完整的场数，不再出现因缺页造成的 ▼。
  - `.venv/bin/pytest -q`、`ruff check evals tests`、`ruff format --check evals tests` 全部通过。
- **依赖**：T10（已完成）

### T13 理由真实性和关键词规则（R-003，ADR-009）
- **目标**：两条离线规则检查，回放和固定候选两种模式都计算（AC-16-5、AC-16-6）。
- **文件**：`evals/run_evals.py`、`evals/cases.json`（每道购物题加 `expect_keywords`）、`tests/test_evals.py`
- **验证**：
  - 先写的测试：
    - 价格：`¥4,999`、`4999円`、`4999日元`、`4,999 yen`、`JPY` 都能识别；写对通过、写错失败、不提价格通过；年份（2024）和型号（HAC-013）里的数字不算价格；
    - 成色：说"全新 / brand new / 新品"而商品不是"新品、未使用"判失败；说"接近未使用 / like new"而商品不是"未使用に近い"判失败；其他成色词不检查；
    - 关键词：含假名或汉字通过；`HAC-A-FSSKA` 这样的型号通过；英文或拼音关键词失败；至少一个子 query 包含 `expect_keywords` 中的词；
  - 离线验证：用 12-07 那次的 27 份轨迹重新判分（不调 LLM），人工看一遍判失败的条目，确认不是误判；误判就改规则，并补一条测试。
  - 测试、ruff 全部通过。
- **依赖**：T12（已完成）
- **状态**：已实现（2026-12-08）。27 场重判结果：新规则 0 场失败；原规则在 E6 有 2 场误判（`iPhone 15 Pro 128GB`），规则已修订并补测试（SPEC AC-16-6、ADR-009）。

### T14 固定候选集（R-003，ADR-009）
- **目标**：`--pools` 模式：每道题看到完全相同的候选，挑选层按可接受集合判分（AC-16-2、AC-16-4）。
- **文件**：
  - 代码：`evals/pools.py`（新增：候选集文件读写、指纹、`FixedPoolSource`）、`evals/build_pools.py`（新增：生成初稿）、`evals/run_evals.py`、`evals/compare.py`；
  - 数据：`evals/pools/<case>.json`（E1–E4、E6–E9 的初稿，标注先留空，`labels_reviewed: false`）；
  - 测试：`tests/test_pools.py`（新增）、`tests/test_evals.py`、`tests/test_compare.py`。
- **验证**：
  - 先写的测试：
    - `FixedPoolSource.search()` 不管关键词、价格、成色参数，都返回整份候选，多次调用结果相同；`get_detail()` 返回存的详情，不在候选集里的 id 报 `DetailUnavailable`；
    - `--pools` 模式不创建 `MercariSource`；HTTP client 换成"一旦被调用就报错"的版本，跑一个用例不报错；
    - 候选集文件只有白名单字段，不含评论、卖家昵称和头像（和 AC-15-3 同一份字段清单）；
    - 候选集指纹：改一件商品或一个标注，指纹都会变；
    - `build_pools.py` 对同一份 fixture cassette 和轨迹，两次生成的文件完全相同；
    - 挑选判分：推荐了"不可以接受"的商品 → 失败；推荐件数不够又没写不足说明 → 失败；可以接受的件数为 0 时推荐 0 件并写明原因 → 通过；`labels_reviewed` 为 `false` → 标为"未审定"，不计入通过率；
    - `compare.py`：两边候选集指纹不同 → 警告；`http_mode` 为 pools 时不报"不是回放"；
    - E7 在 pools 模式下仍然插入注入商品。
  - 补录详情（访问 Mercari，不调 LLM）：候选不够 15 件的题，用 record 模式补录一次详情，请求间隔 ≥ 1 秒。**由用户确认后再跑。**
  - 测试、ruff 全部通过。
- **依赖**：T13
- **状态**：已实现（2026-12-08），标注留空（`labels_reviewed: false`），等 T15。候选集件数见 ADR-009 的"T14 实现细节"。偏离：输入相同的题共用候选（E1 / E7、E2 / E8）；补录的详情存进单独的 `cassettes/eval_v1_details`；E9 只有 12 件（SPEC AC-16-2 已写明原因）。
  - 候选集件数：E1 / E7 18、E2 / E8 19、E3 20、E4 20、E6 20、E9 12。
  - 补录（用户确认后，2026-12-08）：64 个详情请求，录到 57 件，7 件拿不到（6 件 HTTP 403、1 件 HTTP 400，多半是已删除或非公开的商品）。补不上的由下一个候选顶替，所以比 `--plan` 估的 58 个多出 6 个请求。

### T15 标注候选集（R-003，人审定）
- **目标**：每份候选集的每件商品都有"可以接受 / 不可以接受"和一句理由，由人审定（AC-16-3）。
- **做法**：
  1. Claude 按用户的原话起草标注，标准写在每份文件开头（比如 E1："Switch Pro 手柄本体，2 万日元以内，成色在'目立った傷や汚れなし'或更好"）；拿不准的写明"不确定"和原因；
  2. 用户逐件审，改完后由用户把 `labels_reviewed` 改成 `true`。
- **验证**：
  - 测试：每份候选集 15–20 件；每件都有 `acceptable` 和非空的 `why`；`labels_reviewed` 为 `true`；
  - 用户审阅时记下"改了几件、为什么"，写进 ADR-009 的实现记录。标注者的判断会影响结果，这一点要在 README 里说明。
- **依赖**：T14
- **状态**：已实现（2026-12-08）。用户审阅了起草稿，没有改动任何标注（8 件「不确定」也按起草稿），并把 `labels_reviewed` 改成 `true`。标注规则见 ADR-009 的「T15 标注规则和修订」。偏离：E4 不判挑选层（候选集文件新增 `pick_scored: false`，SPEC AC-16-3 / AC-16-4 已写明原因）。

### T16 校准运行和文档（R-003，需付费）
- **目标**：证明新方法在"什么都没改"时不误报（AC-16-8），并把文档改成现状。
- **验证**：
  - **付费运行**（用户确认后再跑，约 $2.5【估算】）：交付配置、`--pools --repeat 5`，完全相同的配置跑两遍；`compare.py` 在挑选层不出现"算数"的 ▲ / ▼；两份结果存档在 `evals/runs/`；
  - 如果出现了"算数"的 ▲ / ▼：先读轨迹找原因（候选集、规则、还是真的不稳），不能直接放宽阈值。
- **文件（文档）**：`README.md`（Evaluation 部分、Potential Improvements 的 Layered evals 那条、测试数量）、`docs/testing.md`、`docs/04_design.md` §16、`CLAUDE.md`（"eval 对比一律用 replay"那句、代码结构）、ADR-009 的实现记录、本地教程。
- **依赖**：T15
- **状态**：已实现（2026-12-08）。A/A 两遍：`evals/runs/openai-20261208-220717.json`、`openai-20261208-220720.json`，各 45 场全部资料完整、Mercari 请求 0；`compare.py` 没有任何"算数"的 ▲ / ▼（AC-16-8 满足）；合计 39/45 和 40/45，花费上限约 $2.1【估算】，约 23 分钟（两遍并行）。两处失败读过轨迹，都是 eval 自己的问题，不是模型挑错，没有放宽阈值：E9 的 `research_after_insufficient` 在固定候选模式下永远测不到（10/10 失败），改成 pools 模式下"不适用"；E7 有 1 场 `reason_condition` 把"近全新"误判成"全新"，词表补上 `近全新`。两处都先写测试再改（用户同意后），用新规则离线重判两份结果都是 45/45。详见 ADR-009 的"T16 A/A 校准"。文档已同步：`CLAUDE.md`、`README.md`、`docs/testing.md`、`docs/04_design.md` §16、ADR-009、本地教程。

---

## AC 覆盖表

| AC / NFR | 任务 |
|---|---|
| AC-01-1/2/3 | T7（另外 AC-01-1 在 T10 的 eval 里再查一次） |
| AC-02-1/2 | T7 |
| AC-03-1/2/3/4 | T6（AC-03-3 的工具层部分在 T5） |
| AC-04-1、AC-04-3 | T5 |
| AC-04-2 | T6（脚本模拟的路径）+ T10（eval） |
| AC-04-4 | T3（判定器）+ T5（工具返回） |
| AC-05-1 | T7（槽位映射）+ T2（请求体映射） |
| AC-05-2 | T5 |
| AC-06-1 | T1 |
| AC-06-2 | T5 |
| AC-07-1 | T5 |
| AC-08-1、AC-08-2、AC-08-4 | T3 |
| AC-08-3 | T3（排序器）+ T5（工具） |
| AC-09-1、AC-09-3 | T5 |
| AC-09-2 | T10（eval） |
| AC-10-1 | T5（必填校验）+ T10（eval） |
| AC-11-1/2 | T8 |
| AC-12-1 | T7（选择语言）+ T10（eval） |
| AC-13-1 | T9 |
| AC-14-1/2 | T4、T11 |
| AC-14-3 | P7 |
| AC-15-1/2/3/4 | T2b |
| AC-15-5 | T10 |
| AC-15-6 | T10 之后的 eval 改进（2026-12-01） |
| AC-16-1、AC-16-7 | T12 |
| AC-16-5、AC-16-6 | T13 |
| AC-16-2、AC-16-4 | T14 |
| AC-16-3 | T15 |
| AC-16-8 | T16 |
| NFR-01 合规 | T0（`test_compliance`，持续生效） |
| NFR-02 安全 | T5、T6、T10 |
| NFR-03 可靠性 | T2 |
| NFR-04 可观测性 | T8 |
| NFR-05 体验 | T9（手动运行）+ T10（eval 记录耗时） |
| NFR-06 成本 | T5（精简视图）+ T8（记录 token）+ T10（汇总） |
| NFR-07 配置 | T0 |
| NFR-08 缓存 | T2 |
| NFR-09 可测试性 | 所有任务（默认离线） |
| NFR-10 交付验证 | P7 |

## 不在 P6 范围内
- README、打包 ZIP → P9
- 用 Claude 跑完整套 eval → P7
- 独立审查（`/security-review`、`/code-review`、spec-auditor 子代理）→ P8
