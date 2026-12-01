# ADR-001：前置判定 + tool-use Agent 内核

- 状态：已采纳（2026-12-01）
- 对应：H3、C1、C2、C4；FR-01、FR-02、FR-03、FR-08

## 背景
`docs/00_initial_design.md` 设计的是一条固定流水线：判定 → 改写 → 召回 → 后处理 → 排序，每一步都由代码决定下一步做什么。
作业的硬约束 H3 要求"必须用 tool-calling 机制实现 Agent"。如果是固定流水线，评审可能会认为这只是把几次 LLM 调用串起来，不算 Agent。
同时，initial_design 里有几项值得保留：快速判定、澄清，以及插件化的数据源和排序器。

## 选项
| 选项 | 说明 | 问题 |
|---|---|---|
| A. 固定流水线 | 每一步都由代码调度，LLM 只做单步的转换 | 违反 H3；搜不到结果时没法自适应地换词 |
| B. 纯 Agent | 判定和澄清也做成工具（比如 `ask_user`），全部交给一个 loop | 非交互模式下很难保证"不提问"；non_shopping 的输入也会进入 loop，浪费轮数，还可能误调搜索 |
| **C. 前置判定 + Agent 内核** | 外层用一次结构化调用做判定和澄清；内核是 tool-use loop，由 LLM 决定搜几次、怎么改写、看哪些详情、什么时候提交 | 多一次 LLM 调用（用快速模型，成本低） |

## 决定
采用 **C**。
- **外层（确定性）**：Gate 判定 intent 和槽位，决定是回复、澄清还是进入 Agent。这些规则用代码写死，便于测试，并且能 100% 保证 non_shopping 时不会发起搜索。
- **内核（自主）**：Agent 有四个工具：`search_items`、`rank_candidates`、`get_item_details`、`submit_recommendations`。LLM 自己决定调用顺序和次数，**调用 `submit_recommendations` 即结束**。
- **插件放在工具实现层**：`SearchSource`、`Ranker`、`ResultJudge` 都藏在 ToolExecutor 后面，Agent 和工具 schema 看不到具体实现。

### 工具划分原则（P5 评审时补充）
**只有 LLM 自己做不到的事才做成工具**，分两类：
1. 访问外部数据：`search_items`、`get_item_details`；
2. 需要确定性计算或校验：`rank_candidates`（精确打分）、`submit_recommendations`（校验并结束）。

"思考"类的事**不做成工具**：
- **query 改写**：改写的结果就是 `search_items` 的 `keywords` 参数，最多 3 个子 query。如果做成 `rewrite_query` 工具，工具内部只能再调一次 LLM，等于 LLM 调用自己：多一次往返，却没有任何新信息。
- **相关性判断、写理由**：LLM 读到标题就能判断，理由作为 submit 的参数传入。

例外：如果改写需要**外部知识**，比如 Mercari 的关键词联想接口，那就值得做成工具，因为它会给 LLM 带来新信息。这一点写进 README 的 Improvements。

### 子 query 的传递方式
`search_items` 的 `keywords` 是一个数组，一次调用带 1–3 个子 query，**不依赖模型在一次回复里并发发出多个工具调用**。原因：
- 一次回复里发出多个工具调用是模型可以选择的行为，不是保证，Gemini 的兼容接口尤其不稳定；
- 如果模型一次只调一个，3 个子 query 就要走 3 轮，每一轮都要重新发送整段对话；
- Mercari 的限速让并发实际上变成排队，并发换不来速度。

多轮调用仍然保留，用来**纠偏**：judge 判定结果不足时，LLM 在下一轮改写关键词重新搜索。

## 后果
- ✅ 满足 H3，并且是"真 Agent"：结果太少时 Agent 会自己换词（AC-04-2），会自己决定看哪几件商品的详情。
- ✅ 保留了 initial_design 的判定、澄清和插件化设计。
- ✅ 自主性有边界：轮数、查询数、详情数都由代码限额；倒数两轮强制提交；超出轮数时走 `degrade()` 兜底。
- ⚠️ 自主带来不确定性：同一个 query 每次运行的搜索路径可能不同。用 eval（P7）衡量质量，用轨迹文件解释行为。
- **并发模型**：同一轮里的多个工具调用用 `ThreadPoolExecutor` 并行执行，不用 asyncio。典型场景是同时调多次 `get_item_details`。
  - 原因：三家 SDK 和 httpx 都有成熟的同步接口；代码和测试更简单。
  - 真实的瓶颈是 Mercari 的限速（≥ 1 秒/请求），换成 asyncio 也快不了。
  - 如果将来要支持多用户的 Web 服务，再切换成 async（写进 README 的 Improvements）。
