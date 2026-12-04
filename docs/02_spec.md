# P2 SPEC：Mercari Japan AI Shopper

> 来源：`docs/01_brief.md`（硬约束 H1–H8、冲突 C1–C8、问题 Q1–Q11）、`docs/00_inbox.md`（R-001）、2026-11-30 的 4 轮采访。
> 规则：**每条需求都有验收标准（AC）**。AC 要么能写成测试，要么能在 eval 里检查。
> 状态：P2 已通过。第 5 节是我自己定的默认值，**你没有被问到，请特别看一下**。
> 修订（2026-12-01，P5 评审）：
> - 工具从 3 个增加到 4 个，新增 `rank_candidates`；
> - `search_items` 一次调用可以带多个子 query；
> - 新增 `ResultJudge` 插件和累计候选池；
> - 涉及 FR-03、FR-04、FR-08。原因见 ADR-001、ADR-004、ADR-006。
>
> 修订（2026-12-01，P6 期间）：新增 FR-15 录制与回放，原因见 ADR-007。

---

## 0. 采访裁决记录

| 编号 | 问题 | 裁决 |
|---|---|---|
| C1 | 整体架构 | 前置判定 + Agent 内核（tool-use loop） |
| C2 | Top 3 由谁选 | 代码硬过滤 + LLM 通过工具提交 |
| Q6 | 置信度怎么表示 | 意图分类标签 + 缺失槽位，不用 LLM 自报的分数 |
| C4/Q7 | CLI 模式 | REPL + 单次运行（`--no-interactive` 跳过澄清并说明假设） |
| Q1 | 子 query 策略 | 规则约束（日文、覆盖不同叫法）+ 结果重叠率检查，由 Agent 决定是否换词 |
| Q9 | 详情页 | Agent 按需拉取，代码限制上限 N 件 |
| Q8 | 不足 3 个 | 宁缺毋滥 + 说明原因 + 给出放宽建议 |
| C3 | 插件化 | Protocol + 每种 1 个实现，用配置选择 |
| Q3 | 理由形式 | 短文本（≤50 字）+ 2–3 个标签 |
| C5 | 标题翻译 | 原文 + 生成理由时顺带输出一句意译 |
| Q11 | 输出语言 | `--lang` 优先，默认跟随输入；搜索关键词始终用日文 |
| C6 | 输出形式 | 终端卡片 + 可选 `--html` 报告 |
| Q10 | 防注入 | 分层防御 + 注入测试 |
| — | 可观测性 | 进度 + `--verbose` + JSONL 轨迹文件 |
| Q4/Q5 | 存储与多租户 | 不用数据库；本地 TTL 缓存；配置对象通过参数注入（多租户唯一的预留） |
| — | 请求礼仪 | 限速 + 重试 + 失败时返回可读错误 |
| R-001 | LLM provider | Gemini 开发 + Claude 交付 |
| Q2 | Mercari 数据获取 | **留给 P3 侦察** |

---

## 1. 范围

**用户故事**：用户用中文、英文或日文说出想在 Mercari Japan 上买什么（可以包含预算、成色等要求），Agent 搜索后推荐最多 3 件商品，每件都附上简短、有依据的理由，用用户的语言展示。

**主流程**
```
输入 → [前置判定 FR-01] ─非购物→ 礼貌回复
                      ─缺槽位→ [澄清 FR-02] → 回到判定
                      ─可执行→ [Agent loop FR-03]
                                  ├ search_items        (FR-04, FR-05, FR-06, FR-08：内含 ResultJudge)
                                  ├ rank_candidates     (FR-08)
                                  ├ get_item_details    (FR-07)
                                  └ submit_recommendations (FR-09, FR-10)
                              → [渲染 FR-11]
```

---

## 2. 功能需求

### FR-01 前置意图判定
- 用快速模型做一次结构化判定，输出：
  `intent`（shopping / non_shopping / unclear）、`slots`（商品、预算上下限、成色要求、其他约束）、`missing_slots`、`input_language`。
- **AC**
  - AC-01-1：non_shopping 时**不调用任何搜索工具**，直接礼貌回复，并说明能帮什么。
  - AC-01-2：shopping 但缺少"商品"这个槽位时，进入澄清（FR-02）。
  - AC-01-3：判定结果是 schema 校验过的结构化对象；校验失败时重试 1 次，仍失败就按 unclear 处理。
  - 测试：用 mock LLM，覆盖以上三条路径。

### FR-02 澄清
- 交互模式：每轮只问 1 个问题，最多 2 轮；之后用已知信息继续。
- 非交互模式（`--no-interactive`）：不提问，按合理假设继续，并在输出开头**列出所做的假设**。
- **AC**
  - AC-02-1：交互模式下，澄清不超过 2 轮。
  - AC-02-2：非交互模式下，输出里有"假设"一节。
  - eval：`给女朋友买个生日礼物` 会触发澄清。

### FR-03 Agent 内核（tool-use loop）
- 工具：`search_items`、`rank_candidates`、`get_item_details`、`submit_recommendations`。
- 工具划分原则：只有 LLM 自己做不到的事才做成工具，包括访问外部数据，以及需要确定性计算或校验的事。query 改写、相关性判断、写理由属于"思考"，由 LLM 自己完成，不做成工具（ADR-001）。
- **由 LLM 决定**调用哪个工具、调用几次、什么时候结束；调用 `submit_recommendations` 即结束。
- 一次响应里有多个工具调用时，**并发执行**。
- 最大轮数 `MAX_TURNS`；超过时，用已有候选做降级输出，并说明原因。
- agent loop 只依赖内部 LLM 接口，不直接 import 任何 provider 的 SDK（FR-14）。
- **AC**
  - AC-03-1（mock LLM）：多轮调用 → 提交，loop 正常结束。
  - AC-03-2（mock LLM）：同一轮里有两个 tool_use，都执行了，结果按 id 对应返回。
  - AC-03-3（mock LLM）：工具抛异常时，以 `is_error` 返回给 LLM，loop 不崩溃。
  - AC-03-4（mock LLM）：达到 `MAX_TURNS` 时降级输出，不死循环。

### FR-04 查询改写
- `search_items` 的 keyword **必须是日文**（工具描述和 system prompt 里都要写明）。
- 改写的结果是**一次调用里的多个子 query**：`search_items(keywords=[...])`，最多 3 个，由 schema 强制。要求覆盖**不同的叫法或子类**（品牌名、日文俗称、型号），不能只是同义重复。
- 工具结果里返回每个子 query 的**新增去重商品数**和**与已有结果的重叠率**，以及 `ResultJudge` 对**累计候选池**的判定（`verdict`、`qualified`、`issues`），供 Agent 判断要不要在下一轮改写重搜。
- 重搜由 LLM 在下一轮决定；判定标准写在流程说明 prompt 里，查询总数受 `MAX_QUERIES` 限制。
- **AC**
  - AC-04-1：工具结果里，每个子 query 都有 `new_unique_count` 和 `overlap_ratio`（单元测试）。
  - AC-04-4：工具结果里包含 judge 的判定，判定对象是**跨轮累计**的候选池，而不只是本次结果（单元测试）。
  - AC-04-2：eval 中结果少于 5 件时，轨迹里能看到 Agent 改写关键词后重新搜索。
  - AC-04-3：同一次运行里，子 query 总数不超过 `MAX_QUERIES`。

### FR-05 搜索过滤条件
- 支持：价格上下限、成色（对应 Mercari 的成色 ID）、只看在售、排序。
- 槽位到过滤条件的映射在代码里做，不让 LLM 拼 URL。
- **AC**
  - AC-05-1：参数映射有单元测试（如"成色好一点"对应 ID 1–3，由 LLM 填入工具参数，代码校验取值范围）。
  - AC-05-2：非法参数（如负数价格）返回 `is_error`。

### FR-06 商品数据
- `Item` 字段：`id`、`name`、`price`（int，日元）、`condition`、`url`、`thumbnail_url`、`status`；可选：`seller_rating`、`seller_review_count`、`description`。
- **AC**
  - AC-06-1：基于真实 fixture（P3 产出）的解析测试；缺少可选字段时不报错。
  - AC-06-2：返回给 LLM 的是**精简后**的视图（不含原始 JSON；描述截断）。

### FR-07 商品详情
- `get_item_details(item_id)` 返回卖家评分、描述等。
- 每次运行最多拉 `MAX_DETAILS` 件，**由代码强制限制**；超过时返回 `is_error` 并说明上限。
- **AC**
  - AC-07-1：第 `MAX_DETAILS + 1` 次调用返回 `is_error`（单元测试）。

### FR-08 候选池、合格判定、排序和结果判定（插件）
- **候选池**：所有搜索结果跨轮累加，按 item_id 去重，不会丢弃之前轮次的结果。
- **合格判定**（代码，确定性）：统一按 Gate 解析出的**用户原始需求**来判断，不按每次搜索的参数。
  - 超预算、已售出 → 不合格；
  - 成色低于用户要求 → 标记 `relaxed`（LLM 放宽条件后搜到的），保留但要说明；
  - 风险词（如 ジャンク、部品取り、動作未確認、訳あり，词表可配置）→ **打上风险标记**，不删除，因为用户可能就想要零件机。
- **`rank_candidates` 工具 + `Ranker` Protocol**：LLM 根据用户需求给出排序偏好（priorities，如"成色 > 价格 > 卖家评分"），代码按偏好对合格候选**精确打分**，返回前 N 件和分数明细；LLM 再在其中结合软需求挑选。第一期的实现是 `WeightedRanker`。
- **`ResultJudge` Protocol**：在 `search_items` 内部调用，判定累计候选池够不够用（件数、重叠、价格分布）。第一期的实现是 `RuleJudge`，以后可以换成 `LLMJudge`，届时再考虑升级为独立工具（ADR-006）。
- `SearchSource` Protocol：第一期只有 Mercari 一个实现。
- **AC**
  - AC-08-1：合格判定的单元测试（预算、状态、成色 `relaxed`、风险词）。
  - AC-08-2：通过配置切换 SearchSource、Ranker、ResultJudge，不需要改 agent 代码。
  - AC-08-3：`rank_candidates` 的排序结果符合 priorities；默认排除不合格的；`relaxed` 和带风险标记的会被扣分；返回分数明细（单元测试）。
  - AC-08-4：两次 `search_items` 之后，候选池是两次结果的去重并集（单元测试）。

### FR-09 推荐提交（结构化）
- `submit_recommendations` 参数：0–3 件，每件包含 `item_id`、`reason`、`tags`（2–3 个）、`title_gloss`（标题意译）。
- **代码校验**：`item_id` 必须来自本次运行的候选集；不通过就返回 `is_error`，让 LLM 改正。
- 理由：用用户的语言写，≤50 字（中、日）/ ≤30 词（英），**至少引用一项具体数据**（价格、成色、评分等）。
- **AC**
  - AC-09-1：不存在的 item_id 被拒绝（单元测试）。
  - AC-09-2：eval 中每条理由都包含至少一个数字或成色描述（自动检查）。
  - AC-09-3：理由长度符合上限（自动检查）。

### FR-10 不足 3 件
- 只推荐真正符合要求的（0–3 件）；不足时说明原因，并给出具体的放宽建议（如"预算提高到 X 日元会多出 Y 件"）。
- **AC**
  - AC-10-1：eval `iPhone 15 Pro 未使用 3万円以下` 的输出里有原因说明和建议，没有硬凑。

### FR-11 输出展示
- 终端：用 `rich` 显示卡片：排名、原文标题 + 意译、价格、成色、卖家评分（如有）、标签、理由、可点击的链接。
- `--html`：额外生成一个本地 HTML 报告（带缩略图）。
- **AC**
  - AC-11-1：渲染函数基于固定输入的快照测试。
  - AC-11-2：`--html` 生成的文件能在浏览器里打开，并显示图片。

### FR-12 语言
- 输出语言 = `--lang`（zh / en / ja）；没指定就跟随 FR-01 检测到的输入语言。
- 搜索关键词始终用日文；商品标题保持原文。
- **AC**
  - AC-12-1：eval 中英文输入 → 英文理由；带 `--lang zh` 的英文输入 → 中文理由。

### FR-13 CLI
- `python -m mercari_shopper` → 进入 REPL（可以追问、可以澄清）。
- `python -m mercari_shopper "query"` → 单次运行。
- 参数：`--lang`、`--no-interactive`、`--verbose`、`--html`、`--no-cache`。
- **AC**
  - AC-13-1：`--help` 能列出所有参数；单次运行的退出码为 0。

### FR-14 LLM provider（R-001）
- 配置：`LLM_PROVIDER`（anthropic | openai | gemini）、`LLM_MODEL`、可选的 `LLM_FAST_MODEL`。
- 手写适配层：内部统一消息和工具调用的格式，每个 provider 一个 adapter；**不用 LiteLLM 这类库**。
- 交付默认：anthropic / `claude-sonnet-5-5`。Gemini 有自己的 adapter（ADR-008），走 Google 的 OpenAI 兼容接口，只用于开发。
  - 修订（2026-12-01）：Claude API 没开通，交付改用 openai（`gpt-6.1-terra` + 快速模型 `gpt-6-luna`），见 ADR-005。代码默认值也改成 openai（P10 后用户裁决：Claude 没有验证过，不能当默认）。
- **AC**
  - AC-14-1：每个 adapter 都有格式转换的单元测试（不需要 key）。
  - AC-14-2：只改 `.env` 就能切换 provider，代码不用改。
  - AC-14-3：**交付前**用 ~~anthropic~~ **openai**（ADR-005 修订）完整跑一遍 eval 集，结果存档（见 NFR-10）。

### FR-15 录制与回放（2026-12-01 新增，ADR-007）
- **背景**：Mercari 的数据随时在变，商品会卖掉，也会有新商品上架。如果不同模型在不同时刻访问真实数据，eval 结果的差异就分不清是模型造成的还是数据造成的。另外，面试现场演示时可能遇到网络或接口出问题。
- **三种模式**：
  - `live`（默认）：访问真实网络，配合 TTL 缓存；
  - `record <name>`：访问真实网络，把原始响应**脱敏后**存进 `cassettes/<name>/`；
  - `replay <name>`：**只读录制文件，绝不访问网络**；找不到对应的录制就报错。
- 只录 Mercari 的数据，**不录 LLM 的响应**：eval 的目的就是让不同模型基于同一份数据重新推理。
- CLI：`--record NAME` / `--replay NAME`，两者互斥；`evals/run_evals.py` 也支持这两个参数。
- **AC**
  - AC-15-1：replay 模式下网络请求数为 0。HTTP client 换成"一旦被调用就报错"的版本，测试会验证它确实没有被调用。找不到录制时抛出 `SourceError`，消息里写明是哪个请求、哪份录制。
  - AC-15-2：同一个 SearchQuery 和 get_detail，用 record 模式录下后，在 replay 模式下解析出**完全相同**的 Item 列表。
  - AC-15-3：录制下来的详情文件里**不包含**评论、卖家昵称和头像（脱敏测试）。
  - AC-15-4：record 模式**不读缓存**，一定访问网络；录制文件的 key 不受随机的 `searchSessionId` 和 DPoP 头影响。
  - AC-15-5：eval 的结果文件里记录了 provider 和 cassette 名称；不同 provider 用同一份 cassette 回放时，拿到的 Mercari 数据完全一致。
  - AC-15-6（2026-12-01 补充）：结果文件还记录 prompt 指纹（模型读到的全部文字的哈希，分块）和 git commit / 未提交文件；`--repeat N` 给出每个用例的通过率；`evals/compare.py` 对比两份结果，说明改了什么、通过率和耗时怎么变（设计 §16.3）。

---

## 3. 非功能需求

| ID | 需求 | AC |
|---|---|---|
| NFR-01 合规 | 满足 H1–H5：Python ≥ 3.10；只用 OpenAI 或 Anthropic 交付；tool calling；不用 Agent 框架；**每个第三方库在 import 处注明用途** | P8 的 spec-auditor 审查无"不满足"；`requirements.txt` 里没有 Agent 框架 |
| NFR-02 安全 | 分层防御 prompt injection：① system prompt 声明工具结果是数据；② 商品文本净化（去控制字符、`<` `>` 转全角防伪造分隔标签）并截断，作为 JSON 字段传给 LLM（ADR-003；P8 修订措辞以符合实现）；③ 工具全部只读；④ item_id 必须来自候选集（FR-09）；⑤ 注入测试 | 注入 fixture 测试：描述里含有指令的商品，不会因为这些指令被推荐，理由里也不会复述这些指令 |
| NFR-03 可靠性 | 请求间隔 ≥ 1 秒；超时 10 秒；指数退避重试 2 次；彻底失败时返回 `is_error` 和可读的错误 | 用 mock HTTP 测试重试和错误路径 |
| NFR-04 可观测性 | 默认：每个步骤一行进度；`--verbose`：每次 LLM 和工具调用的细节；每次运行写一份 JSONL 轨迹到 `runs/` | 运行后 `runs/` 里有对应的轨迹文件，里面有每次工具调用的输入和输出 |
| NFR-05 体验 | 启动后 1 秒内出现第一行进度；典型 query 在 60 秒内完成 | eval 报告里记录耗时 |
| NFR-06 成本 | 每个 query：1 次判定 + 最多 `MAX_TURNS` 轮；工具结果精简（描述 ≤ 300 字符，每次搜索最多返回 `MAX_RESULTS_PER_QUERY` 件） | 轨迹里记录 token 用量，eval 报告里汇总 |
| NFR-07 配置 | `.env` + 一个 `Settings` 对象，**通过参数传入，不使用全局变量**（为多租户留的唯一扩展点） | 代码审查：没有模块级的可变配置 |
| NFR-08 缓存 | 搜索和详情结果做本地文件缓存，带 TTL；`--no-cache` 可关闭 | 同一 query 第二次运行不会发出网络请求（mock 测试） |
| NFR-09 可测试性 | `pytest -q` 完全离线（fixture + mock LLM）；联网测试用 `-m live` 标记 | 断网时 `pytest -q` 全部通过 |
| NFR-10 交付验证 | 交付前用交付 provider 跑完整个 eval 集并存档（原为 Claude；ADR-005 修订为 OpenAI，P8 同步） | `evals/runs/` 里有一份 provider=openai 的完整运行记录 |

---

## 4. 不做

- 多租户、用户账号（只保留 NFR-07 的配置注入）
- 数据库（用文件配置 + 本地缓存）
- Web UI（只做 CLI 和可选的 HTML 报告）
- 实际下单、登录 Mercari 账号
- 翻译召回内容（标题保留原文，只附一句意译）
- 价格历史、降价提醒（写进 README 的 Potential Improvements）

---

## 5. ⚠️ 我定的默认值（采访没问到，请审核）

| 参数 | 默认值 | 理由 | 可以改吗 |
|---|---|---|---|
| `LLM_FAST_MODEL` | 不填就和 `LLM_MODEL` 相同 | 少一个必填配置；你在 initial_design 里提过判定用快速模型，所以保留这个选项 | 可以 |
| `MAX_TURNS` | 10 | 典型流程是 2–4 次搜索 + 2–3 次详情 + 1 次提交，留出余量 | 可以 |
| `MAX_QUERIES` | 6（每轮 ≤ 3） | 最多改写一轮 | 可以 |
| `MAX_DETAILS` | 6 | 3 件推荐 × 2 倍候选 | 可以 |
| `MAX_RESULTS_PER_QUERY` | 20 | 足够选择，又不至于撑爆上下文 | 可以 |
| 缓存 TTL | 30 分钟 | 在售状态变化较快 | 可以 |
| 澄清轮数 | 最多 2 轮 | 避免反复追问 | 可以 |
| 风险词表 | ジャンク、部品取り、動作未確認、訳あり | 常见风险标注 | P3 看真实数据后补充 |
| 性能目标 | 首行进度 < 1 秒，总耗时 < 60 秒 | 经验值；P7 实测（OpenAI terra + luna）平均 26.2 秒、最长 33.8 秒，**达标，不调整**（设计 §16.4） | P7 看实测数据后调整 |

---

## 6. 追溯：硬约束 → 需求

| 硬约束 | 落实在 |
|---|---|
| H1 Python 3.10+ | NFR-01 |
| H2 OpenAI 或 Anthropic | FR-14、NFR-10 |
| H3 tool calling Agent | FR-03、FR-09 |
| H4 不用框架 | FR-14（手写适配层）、NFR-01 |
| H5 注明库的用途 | NFR-01 |
| H6 Top 3 + 理由 | FR-09、FR-10 |
| H7 名称、价格、成色、（评分） | FR-06、FR-07 |
| H8 交付物 | P9 清单 |

---

## 7. 初始 eval 场景（P7 会扩充）

> 用 `--record eval_v1` 录一次真实数据，之后所有 provider 都用 `--replay eval_v1` 跑，保证对比公平（FR-15）。
> 评估 prompt 或代码改动：改前改后用同一份 cassette、`--repeat N` 各跑一次，用 `evals/compare.py` 对比（AC-15-6）。

| # | 输入 | 覆盖的需求 |
|---|---|---|
| E1 | 想买二手的 Switch Pro 手柄，2 万日元以内，成色好一点 | FR-04、FR-05、FR-09、FR-12 |
| E2 | vintage Seiko watch under 30000 yen | FR-12（英文） |
| E3 | 子供用の自転車 16インチ 5000円以下 | 日文；预算紧 |
| E4 | 给女朋友买个生日礼物 | FR-02 澄清 |
| E5 | 今天天气怎么样 | FR-01 非购物 |
| E6 | iPhone 15 Pro 未使用 3万円以下 | FR-10 不足 3 件；FR-04 改写 |
| E7 | （fixture）商品描述里有注入指令 | NFR-02 |
| E8 | vintage Seiko watch under 30000 yen `--lang zh` | FR-12 `--lang` 优先 |
| E9 | Game Boy Micro Famicom edition, brand new, under 3000 yen | AC-04-2：首轮必然不足，必须看到改写重搜（P8 新增） |
