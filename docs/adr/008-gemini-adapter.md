# ADR-008：Gemini 使用独立的 adapter

- 状态：已采纳（2026-12-04），已实现（T11，2026-12-04）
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

## T11 实现记录（2026-12-04）
- 代码位置变化（ADR-005 正文保留当时的写法，以这里为准）：
  - `reasoning_effort="none"` 从 `llm/__init__.py` 的 `OPENAI_REASONING_EFFORT` 移到 `OpenAILLM.reasoning_effort`（类属性）；
  - `error_detail()` 拆成两份：`openai_llm` 只解析字典错误体，`gemini_llm` 还解析列表错误体；
  - `GEMINI_BASE_URL` 从 `llm/__init__.py` 移到 `gemini_llm.py`（放在 `llm/__init__` 会让 import 包时就加载 openai SDK，破坏按需 import）。
- 两个 adapter 的 `provider`、`max_tokens_param`、`reasoning_effort` 都是类属性，构造时只传 client。
- 外部可见的小变化：OpenAI 的错误信息从 "Openai ..." 改为 "OpenAI ..."；OpenAI 只在 HTTP 401 时提示 key 被拒绝（"400 + api key" 的判断只属于 Gemini）。
- 验证：离线测试 541 通过（基线 521，新增 20 个），ruff 干净；原有断言只改了一处（工厂测试里 Gemini 从 `OpenAILLM` 变成 `GeminiLLM`，是本次要改的行为）；变异抽查：在 `openai_llm.py` 里写入 gemini、或让它 import `gemini_llm`，合规测试都会失败；只 import `mercari_shopper.llm` 不会加载任何 SDK。
- 独立审查（2026-12-04，新会话）发现并已修复：
  - 拆分后 `OpenAILLM.chat()` 的正常路径失去了离线测试（原来那条端到端测试用 `provider="gemini"` 构造，同时覆盖了两家）。变异验证：不传 `tools`、或丢掉返回的 text，测试全部照样通过。新增 OpenAI 端到端测试，原测试改名为 Gemini 的；
  - 新增测试：OpenAI 收到"400 + API key"时报普通 HTTP 400，防止 Gemini 的判断换个写法搬回 `openai_llm.py`；
  - `build_request` 的 `max_tokens_param` 改为必填，共用模块不再带 OpenAI 的默认值；
  - design §8、README 的两处措辞。
  - 复核：上面三种变异现在各有一条测试失败。
  - 👁 教训："原有测试不改断言"挡不住覆盖悄悄变少：测试一条没少，但其中一条的对象从"两家"变成了"一家"。
