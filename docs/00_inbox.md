# 需求收件箱（新需求先记在这里，再裁决、落实）

> 🎙 为什么要有收件箱：需求随时会冒出来，但不能一冒出来就去写代码，否则会打乱阶段节奏。
> 先记下来，到 P2（SPEC）裁决，到 P5（设计）落实方案。

## R-001 模型可配置、可切换（2026-11-30 提出）
- 需求：LLM 的 provider 和 model 都通过配置指定，不改代码就能切换；希望能用 Gemini。
- 约束冲突：作业 PDF 只允许 "OpenAI API or the Anthropic Claude API"。
- 现实约束：目前没有 Claude API key。
- 状态：**已裁决（2026-11-30）：Gemini 开发 + Claude 交付**。
  - 支持 3 个 provider：`anthropic`（交付默认）、`openai`、`gemini`（走 Google 的 OpenAI 兼容接口，只用于开发）。
  - 配置项：`LLM_PROVIDER`、`LLM_MODEL`、各 provider 的 key（见 .env.example）。
  - **交付前硬性要求**：在 Claude 上完整跑一遍 eval 集（需要充值最低额度的 credits），没跑过就不提交。
  - P2 写进 SPEC（含验收标准），P5 写成 ADR-005 "LLM provider 适配层"。
- 设计提示（P5 用）：
  - 手写一层很薄的 provider 适配层，不用 LiteLLM 这类库，以免被认为绕开了"手写 Agent"的考察点；
  - 内部统一消息和工具调用的格式，每个 provider 一个 adapter，只负责格式转换；
  - agent loop 只依赖内部接口，不直接依赖任何 SDK；
  - 用 mock LLM 测试 loop，不依赖任何 key。

## R-002 Gemini 使用独立的 adapter（2026-12-04 提出，交付之后）
- 需求：Gemini 作为单独的 LLM，不再和 OpenAI 共用一个 adapter。
- 现状：Gemini 复用 `OpenAILLM`，只换 `base_url`（ADR-005）；为 Gemini 加的特殊处理（参数名、错误体格式、400 无效 key、错误信息里的名字）都混在 OpenAI 的 adapter 里。
- 影响范围（只读核查）：代码只在 `llm/` 内，agent 和工具不受影响；文档涉及 ADR-005、FR-14、设计 §2/§8、CLAUDE.md、README、`.env.example`。
- 约束：H2 不允许 Gemini 作为交付 provider；`requirements.txt` 只放运行时依赖。
- 状态：**已裁决（2026-12-04）：方案 A**，拆出独立的 `GeminiLLM`，仍走 Google 的 OpenAI 兼容接口，不增加依赖。见 ADR-008，实施任务 T11。
