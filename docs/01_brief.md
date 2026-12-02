# P1 Brief：Mercari Japan AI Shopper

> 输入：`docs/00_assignment.pdf`（作业原文，本地保留，不纳入 git）、`docs/00_initial_design.md`、`docs/00_inbox.md`
> 用途：后面所有阶段做决策时的依据。**硬约束 > SPEC > 个人偏好。**
> 状态：P1 草稿，等你审核。

---

## 1. 硬约束（违反就不合格）

| ID | 约束 | 原文依据 | 本项目的落实方式 |
|---|---|---|---|
| H1 | Python 3.10 或以上 | "Python 3.10 or later" | 本地 3.13；代码不用 3.11+ 才有的语法，保证 3.10 也能跑 |
| H2 | LLM 只能用 OpenAI API 或 Anthropic Claude API | "either the OpenAI API or the Anthropic Claude API" | ~~交付默认 Claude~~ → **交付用 OpenAI**（Claude API 没开通，见 ADR-005 修订）；Gemini 只用于开发（R-001） |
| H3 | **必须是 tool calling 实现的 Agent** | "must implement an agent using the tool-calling mechanism" | 核心是 tool-use loop，由 LLM 决定调用哪个工具 |
| H4 | **禁止第三方 Agent 框架** | "not permitted to use high-level AI agent frameworks" | 不用 LangChain、LangGraph、LlamaIndex 以及**类似的库**；LLM 适配层也自己手写 |
| H5 | **每个库都要在代码里注明用途** | "Clearly document the purpose of each library in your code" | import 处加注释；README 里附依赖表 |
| H6 | 推荐 **Top 3**，每个都要附理由 | "select the top 3 product options ... providing clear and concise reasons" | 结构化输出，固定 3 个（不够 3 个时说明原因） |
| H7 | 抽取的字段：名称、价格、成色；卖家评分可选 | "product names, prices, conditions, and seller ratings (optional)" | Item 模型里这 3 个字段必须有，评分可以为空 |
| H8 | 交付 ZIP：README（5 节）+ 带注释的源码 + requirements.txt | Deliverables 一节 | README 五节：Overview / Setup / Usage / Design Choices / Potential Improvements |

⚠️ 容易漏的两条：**H5**（库用途注释）、**H4 里的"类似的库"**（LiteLLM 这种也可能被认为越界）。

---

## 2. 交付物清单（P9 逐项打勾）

> P9（2026-12-02）：全部完成。README 另加 Development Process 和依赖表（H5）；ZIP 用 `git archive` 生成，解压后检查过：没有 `.env`、`.venv`、作业 PDF、`coach/`。

- [x] `README.md`
  - [x] Overview：架构和思路
  - [x] Setup Instructions：详细的安装步骤
  - [x] Usage Instructions：运行示例和交互示例
  - [x] Design Choices：**特别是 LLM 的用法和抓取技术**
  - [x] Potential Improvements
- [x] 源码：注释充分（Well-commented）
- [x] `requirements.txt`：只放运行时依赖
- [x] 打包成 ZIP

---

## 3. 推测的评分维度（P5 / P9 用来分配精力）

| 维度 | 推测权重 | 依据 |
|---|---|---|
| Agent 设计（tool calling 是否地道） | 25% | 技术要求里唯一用了 "must" 的一条；禁用框架说明他们想看你手写 |
| 数据获取的稳健性 | 20% | Overview 第 2、3 条；README 专门要求解释抓取技术 |
| 查询理解与搜索效果 | 15% | Overview 第 1、2 条："appropriate keywords and filters" |
| 推荐质量与理由 | 15% | Overview 第 4 条："clear and concise reasons" |
| 代码与文档质量 | 15% | "Well-commented"、库用途注释、README 五节 |
| 设计决策的表达与改进思路 | 10% | Design Choices、Potential Improvements；结尾的 "innovative solutions" |

**结论**：Agent loop 和数据获取占了将近一半，是精力的重点；多语言、进度显示、插件化属于加分项，不能挤占前两项的时间。

---

## 4. 我的意图（来自 00_initial_design.md）

- 用户用中、英、日任意一种语言描述想买的东西 → Agent 理解需求（必要时澄清）→ 生成适合检索的查询（最多 3 路）→ 从 Mercari 召回 → 补充详情 → 选出 3 个并给出理由 → 用用户的语言展示。
- 过程可感知：要有进度提示，让用户知道 Agent 正在做什么。
- 可扩展：数据源和排序器做成插件。
- 轻量：不用数据库，文件化配置。
- LLM 可以切换（R-001）。

---

## 5. 00_initial_design.md 和题目要求之间的冲突或张力

| ID | 张力 | 风险 | 倾向（P2 / P5 裁决） |
|---|---|---|---|
| **C1** | **initial_design 是固定流水线**（判定 → 重写 → 召回 → 后处理 → 排序），每一步都由代码决定 | **违反 H3**：评审可能认为这只是串联了几次 LLM 调用，不算 Agent | 外层保留前置判定和澄清；**内核改成 tool-use loop**，由 LLM 决定搜几次、怎么改写、看不看详情、什么时候结束 → ADR-001 |
| **C2** | 排序器"第一期可以是空函数" | 违反 H6：总得有人负责"选出最好的 3 个" | 排序器可以是 no-op，但**最终选择由 LLM 通过结构化工具完成**；规则过滤（超预算、已售出、ジャンク）用代码做 |
| **C3** | 数据源和排序器都要插件化 | 过度设计，挤占重点工作的时间 | 只定义 Protocol，**每种只做一个实现**；README 里写怎么扩展 |
| **C4** | 澄清时 loop 回去问用户（交互式） | 评审要能"run and interact"，同时你也需要批量跑 eval | CLI 支持两种模式：交互式 REPL + 单次运行（`--no-interactive` 时跳过澄清并说明假设） |
| **C5** | 召回结果保持原文，不翻译 | 中文、英文用户看不懂日文标题，影响 "user-friendly" | 标题保留原文，**理由用用户的语言写**，必要时附简短的意译 → P2 确认 |
| **C6** | 展示"标题 + 描述 + 图片 + 理由" | CLI 显示不了图片 | 显示图片 URL 和商品链接；（可选）同时生成一个 HTML 报告 |
| **C7** | 判定用快速模型、其他步骤用主模型 | 和 R-001 叠加后，配置项会变多 | 配置分两档：`LLM_MODEL`（主）+ `LLM_FAST_MODEL`（可选，不填就和主模型相同） |
| **C8** | Gemini（R-001） | 违反 H2 | **已裁决**：Gemini 开发 + Claude 交付，交付前在 Claude 上跑完 eval |

---

## 6. 开放问题（P2 采访时逐一裁决）

**initial_design 里标了"？"的：**
- Q1 子 query 怎么保证质量和正交性？prompt 怎么写？
- Q2 怎么从 Mercari 获取数据？有没有开放的 SDK？→ **交给 P3 侦察**，P2 不裁决
- Q3 理由的形式：标签还是文本？50 字以内？
- Q4 多租户第一期不做，但要不要预留什么？
- Q5 是否不用数据库，文件化配置就够了？

**P1 新发现的（initial_design 没写清楚）：**
- Q6 "高置信度"怎么定义？阈值多少？由谁判断？
- Q7 非交互模式下遇到模糊 query 怎么办？（C4）
- Q8 结果不足 3 个，或者全都不合适时怎么输出？
- Q9 要不要拉详情页（卖家评分）？拉几件？怎么控制请求量和限速？
- Q10 商品描述里的 prompt injection 怎么防？（initial_design 没提到，见手册附录 A 的安全维度）
- Q11 输出的语言：跟随输入，还是由 CLI 指定（initial_design 说两种都要支持）？两者冲突时以哪个为准？

---

## 7. 暂定的"不做"清单（P2 确认）

- 多租户、用户账号
- 数据库（用配置文件 + 本地缓存文件）
- Web UI（只做 CLI）
- 实际下单购买
- 召回内容的翻译（标题保持原文，见 C5）
