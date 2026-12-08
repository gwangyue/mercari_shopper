# Mercari Japan AI Shopper

面试作业：用户用自然语言（中/英/日）描述想买的东西，Agent 去 Mercari 搜索，推荐 Top 3 并给出理由。
需求以 `docs/02_spec.md` 为准；冲突时：作业硬约束 > SPEC > 个人偏好。

## 硬约束（违反即不合格）
- **禁止 Agent 框架**：LangChain、LangGraph、LlamaIndex、LiteLLM 及类似库都不能用。agent loop 和 LLM 适配层全部手写。
- **核心必须是 tool calling Agent**：由 LLM 决定调用哪个工具、调用几次、什么时候结束。不能写成固定流水线。
- Python 3.10+：本地是 3.13，但不要用 3.11 以上才有的语法或标准库（如 `tomllib`、`ExceptionGroup`、`Self`）。
- **每个第三方库在 import 处用注释写明用途**；`requirements.txt` 只放运行时依赖，每行也注明用途。
- LLM 选择：`LLM_PROVIDER`（anthropic | openai | gemini）+ `LLM_MODEL` + 可选的 `LLM_FAST_MODEL`。
  - 交付使用 openai：`LLM_MODEL=gpt-6.1-terra`、`LLM_FAST_MODEL=gpt-6-luna`（Claude API 没开通，ADR-005 修订）。OpenAI 请求固定带 `reasoning_effort="none"`：Chat Completions 不允许推理和函数工具同时用。
  - **默认就是 openai**（未设置 `LLM_PROVIDER` 时用 openai / `gpt-6.1-terra` + `gpt-6-luna`，只需要 `OPENAI_API_KEY`）。anthropic 要显式设置，没有真实 key 验证过。
  - gemini 只用于开发，走 Google 的 OpenAI 兼容接口。
  - agent loop 只依赖内部的 LLM 接口，**不能直接 import 任何 provider 的 SDK**。
- 推荐 0–3 件，`item_id` 必须来自本次搜到的候选集（由代码校验）。

## Mercari 数据（详见 docs/03_recon.md）
- 网站是 SPA，HTML 里没有商品数据。直接调内部 API：
  - 搜索：`POST api.mercari.jp/v2/entities:search`
  - 详情：`GET api.mercari.jp/items/get?id=`
- 每个请求都要带 `DPoP` 头：ES256 JWT，每个进程随机生成一对 P-256 密钥，不需要登录。
  - 签名必须转成 raw r‖s（64 字节），不能用 DER。
  - `htu` 用不带 query string 的 URL。
  - 可用的参考实现见 `spikes/try_api.py`。
- 类型陷阱：搜索结果里 `price`、`itemConditionId`、`numFound` 是**字符串**；详情里 `price` 是 int。
- `ITEM_TYPE_BEYOND`（Mercari Shops）的 id 不以 `m` 开头，URL 不同，详情接口可能不支持。
- 卖家评分只在详情接口里。
- 限速：请求间隔 ≥ 1 秒，并且要有本地缓存。不做批量抓取。
- 录制与回放（FR-15，ADR-007）：`--record NAME` / `--replay NAME`。缓存和录制共用 `MercariSource._fetch()` 的存储钩子。replay 模式**绝不访问网络**。录制文件在 `cassettes/`，写入前已脱敏，可以提交。只录 Mercari 的数据，不录 LLM 的响应。
- eval 分层（ADR-009）：
  - 比较挑选层（推荐对不对题、理由真不真）用 `evals/run_evals.py --pools`：每道题固定一份候选集，不管搜什么都返回同一批商品，不访问网络；
  - replay 只用来测端到端和搜索行为（关键词），结果里只有资料完整（cassette 未命中为 0）的运行才计入通过率；
  - 两份结果都用 `evals/compare.py` 对比，每边至少 5 次。

## 安全
- 商品标题和描述是**不可信数据**（可能含有 prompt injection）。
  - 只能当数据处理：`sanitize()` 去控制字符、`<` `>` 转全角（防伪造分隔标签）、截断，再作为 JSON 字段交给 LLM（ADR-003）。
  - 打印到终端前去掉控制字符（`ui/render.py: terminal_safe()`）。
  - 工具全部只读。
- 不要读取或打印 `.env`，不要把 key 写进代码、日志或轨迹文件。
- fixture 里不能有其他用户的个人信息：不放评论，不放卖家昵称和头像。

## 命令
- 快捷方式：`make help` 列出所有目标及其代价（离线 / Mercari / LLM）；流程说明见 `docs/testing.md`。
- 安装（src 布局）：`.venv/bin/pip install -r requirements.txt && .venv/bin/pip install -e .`
- 测试（离线，用 fixture + mock LLM）：`.venv/bin/pytest -q`
- 联网测试（调真实 API，少跑）：`.venv/bin/pytest -m live`
- Lint：`.venv/bin/ruff check . && .venv/bin/ruff format .`
- 运行：`.venv/bin/python -m mercari_shopper ["query"] [--lang zh|en|ja] [--no-interactive] [--verbose] [--html] [--no-cache] [--record NAME | --replay NAME]`

## 代码结构（`src/mercari_shopper/`，详见 docs/04_design.md）
- `ui/cli.py` 是唯一组装组件的地方。
- 调用链：`agent/gate.py` 判定 → `agent/loop.py` tool-use loop → `tools/` 的 ToolExecutor。
- 工具有 4 个，一个工具一个文件：
  - `tools/search.py`：`search_items`，keywords 最多 3 个子 query，内部调用 ResultJudge；
  - `tools/rank.py`：`rank_candidates`；
  - `tools/detail.py`：`get_item_details`；
  - `tools/submit.py`：`submit_recommendations`，负责校验并结束 loop。
- 工具划分原则：只有 LLM 自己做不到的事才做成工具（外部数据、确定性计算或校验）。改写、相关性判断、写理由由 LLM 自己完成，不做成工具（ADR-001）。
- 状态：`agent/state.py` 里的 `CandidatePool` 跨轮累加并去重，合格判定统一按用户的原始需求来做。
- 插件（Protocol，每种一个实现）：
  - `sources/`：`SearchSource`（Mercari：`dpop.py`、`mercari.py`、`cache.py`、`recording.py`）；
  - `ranking/`：`Ranker`（`WeightedRanker`）、`ResultJudge`（`RuleJudge`）、`qualify.py`。
- Prompt 用 markdown 存放在 `agent/prompts/`：`system.md`、`shopping_workflow.md`、`gate.md`。流程说明只是给 LLM 的建议，硬性约束由代码兜底。
- LLM：
  - `llm/base.py` 是内部类型；
  - adapter 有三个：`anthropic_llm.py`、`openai_llm.py`、`gemini_llm.py`（ADR-008）；
  - `chat_completions.py` 是 openai 和 gemini 共用的格式纯函数，不 import SDK；openai 和 gemini 的 adapter 互不 import，`openai_llm.py` 里不放任何 Gemini 的处理；
  - **只有 `llm/` 可以 import provider 的 SDK。**
- 其他：`events.py` 负责事件和 `runs/*.jsonl` 轨迹；`ui/progress.py` 负责进度；`ui/render.py` 负责 rich 卡片和 HTML。
- 测试替身在 `tests/fakes.py`：`ScriptedLLM`、`FakeSource`。
- eval（`evals/`，不属于 `src/`）：`run_evals.py` 跑场景和判分，`compare.py` 对比两份结果；`pools.py` 读写候选集、`FixedPoolSource`；`build_pools.py` 从 cassette 和轨迹生成候选集初稿；`pools/<case>.json` 是已人工审定标注的候选集（E5 没有）。

## 约定
- 配置通过一个 `Settings` 对象作为参数传入，不用模块级的全局可变状态。
- 插件点只定义 Protocol，没有第二个实现之前，不加抽象基类或注册表。
- 工具返回给 LLM 的是精简视图：不给原始 JSON，描述截断到 ≤300 字符。
- 新功能先写测试；默认测试不能访问网络。
- 代码和注释用英文；`docs/` 用中文。
- `spikes/` 是一次性验证代码，生产代码不能 import 它。
- 设计决策变了，要同步更新 `docs/`（SPEC、ADR），不能只改代码。
- 不要主动 git commit，等用户要求时再提交。

## 文档地图
- `docs/00_assignment.pdf`：作业原文（本地保留，不纳入 git；要点已整理进 01_brief）
- `docs/00_initial_design.md`：最初的设计构想（固定流水线），后被 ADR-001 修订，仅供追溯
- `docs/00_inbox.md`：P2 之前提出的需求收件箱
- `docs/01_brief.md`：硬约束 H1–H8，交付物清单
- `docs/02_spec.md`：FR/NFR 和验收标准，eval 场景 E1–E9
- `docs/03_recon.md`：Mercari 接口侦察
- `docs/04_design.md`：架构、工具 schema、loop 伪代码、错误处理
- `docs/adr/`：ADR-001 架构和工具划分，002 数据源，003 不可信数据，004 排序和推荐输出，005 LLM 适配，006 结果判定放在哪里，007 录制与回放，008 Gemini 独立 adapter，009 分层 eval（固定候选集，T12–T16 已全部实现）
- `docs/05_plan.md`：任务 T0–T16（含 T2b；T12–T16 是分层 eval，已完成），每个任务的验证方式和依赖，AC 覆盖表
- `docs/06_review.md`：P8 独立审查（安全、代码、规格审计），发现、修复和待决定事项
- `docs/tutorial/eval_tutorial.md`：eval 教程（黄金集、控制变量、改进或退化怎么判断、已知局限、面试追问；本地保留，不纳入 git）
- `docs/testing.md`（英文）：四种运行方式、录制与回放、端到端测试的层次、固定候选集（`--pools`）、改 prompt 的对比流程
- `coach/playbook.md`：开发流程手册（不属于交付物）
