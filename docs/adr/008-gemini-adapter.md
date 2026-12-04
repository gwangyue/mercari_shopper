# ADR-008：Gemini 使用独立的 adapter

- 状态：已采纳（2026-12-04），待实现（T11）
- 对应：R-002；FR-14；H2；部分取代 ADR-005 的"Gemini 复用 `OpenAILLM`"

## 背景
ADR-005 让 Gemini 复用 `OpenAILLM`，只换 `base_url`。当时是开发初期，这样改动最小。
后来 T4 冒烟和 P7 修订陆续发现了 Gemini 兼容接口的特殊行为，这些处理都加进了 `OpenAILLM`：
- `max_tokens` 参数名不同（OpenAI 是 `max_completion_tokens`），靠构造参数 `max_tokens_param` 切换；
- 错误体是列表 `[{"error": {...}}]`，`error_detail()` 要先取出第一项；
- 无效 key 返回 HTTP 400 而不是 401，要按错误信息里的 "api key" 判断；
- `provider` 参数决定错误信息里的名字和 key 变量名（`API_KEY_VARS`）；
- OpenAI 要固定发 `reasoning_effort="none"`，Gemini 不能发，靠构造参数 `reasoning_effort` 区分。

结果是：**交付用的 OpenAI adapter 里，有一半的分支是为一个只用于开发、而且不允许交付的 provider 写的**。改 Gemini 的处理时，可能会碰坏交付路径；读 OpenAI adapter 的人，也要先分辨哪些代码和交付有关。

用户提出（R-002）：Gemini 作为单独的 LLM，不再和 OpenAI 共用一个 adapter。

## 选项
| 选项 | 做法 | 问题 |
|---|---|---|
| **A. 拆出独立的 adapter，仍然走 OpenAI 兼容接口** | 新增 `GeminiLLM`，Gemini 的特殊处理全部搬过去；底层仍然用 openai SDK 调 Google 的兼容接口 | 底层的 SDK 和消息格式仍然和 OpenAI 相同，"独立"是代码层面的独立 |
| B. 改用 Google 原生 SDK（`google-genai`） | 重写格式转换，对接原生接口 | 多一个依赖，交付时用不到；评审在 `requirements.txt` 里看到 Google 的 SDK，可能怀疑违反了 H2 |
| C. 用 httpx 直接调原生 `generateContent` 接口 | 手写原生接口的请求和响应格式 | 不增加依赖，但工作量最大，而且 Gemini 只用于开发，投入和收益不成比例 |

## 决定
采用 **A**（用户裁决，2026-12-04）。

**共用的是什么、独立的是什么**：两家共用的只是 "Chat Completions 消息格式" 这一层纯函数，不是 OpenAI 的 adapter。

| 模块 | 负责 | 不包含 |
|---|---|---|
| `llm/chat_completions.py`（新增） | Chat Completions 格式的纯函数：`to_provider_messages`、`tools_to_provider`、`tool_choice_to_provider`、`build_request`、`from_provider_response`；`ERROR_PREFIX`、`EMPTY_TURN`；`provider_data` 的透传机制 | 任何 provider 的名字、参数取值、错误处理；**不 import 任何 SDK** |
| `llm/openai_llm.py` | `OpenAILLM`：`max_completion_tokens`、固定 `reasoning_effort="none"`、OpenAI 的错误映射（401 提示 `OPENAI_API_KEY`） | 任何和 Gemini 有关的代码或注释 |
| `llm/gemini_llm.py`（新增） | `GeminiLLM`：`GEMINI_BASE_URL`、`max_tokens`、不发 `reasoning_effort`、列表错误体、400 无效 key 提示 `GEMINI_API_KEY`、thought_signature 的说明 | — |

- 依赖方向：`openai_llm` 和 `gemini_llm` 都只依赖 `chat_completions`，**两者互不 import**。
- `make_llm` 里 openai 和 gemini 是两个独立的分支，各自创建 client。
- 外部行为不变：`LLM_PROVIDER`、`GEMINI_API_KEY`、`LLM_MODEL` 的用法，以及 `.env` 的写法都不变（AC-14-2）。

## 后果
- ✅ 交付用的 `OpenAILLM` 只剩下 OpenAI 自己的逻辑，读起来和改起来都不用考虑 Gemini。
- ✅ 改 Gemini 的处理不会碰到交付路径；用一个合规测试守住边界（`openai_llm.py` 里不出现 gemini，`chat_completions.py` 不 import SDK，两个 adapter 互不 import）。
- ✅ 不增加依赖，`requirements.txt` 不变，H2 没有新的疑点。
- ⚠️ 两个 adapter 的错误映射（超时、连接失败、HTTP 状态）会有几行相似的代码。这是有意的：独立的代价就是这几行重复，换来两边可以分别修改。
- ⚠️ 这是交付（P9，2026-12-02）之后的改动：完成后要重新跑完整的离线测试、两个 provider 的冒烟，并重新打 ZIP。
- 📝 如果以后要用 Gemini 原生接口的能力，比如原生的思考配置，再按选项 C 只替换 `gemini_llm.py`，其他代码不用改。
