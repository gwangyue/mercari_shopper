# ADR-005：手写 LLM provider 适配层

- 状态：已采纳（2026-12-01）；其中"Gemini 复用 `OpenAILLM`"已被 ADR-008 取代（2026-12-04），本文正文保留当时的决定，不再改写
- 对应：H2、H4、R-001、C7、C8；FR-14；NFR-10

## 背景
- 作业要求 LLM 只能用 OpenAI 或 Anthropic（H2），并且禁止使用高层 Agent 框架（H4）。
- 开发者手上没有 Claude 的 API key，只有 Gemini 的（R-001）。
- 结论是：**用 Gemini 开发，交付时默认用 Claude**。因此模型必须可以配置、可以切换。

## 选项
| 选项 | 问题 |
|---|---|
| A. 只写 Anthropic | 开发阶段没法运行 |
| B. LiteLLM 之类的统一调用库 | 可能被认为属于 H4 说的"类似的库"；而且把 tool calling 的格式差异隐藏起来，面试时讲不清楚底层原理 |
| **C. 手写内部接口，每个 provider 一个 adapter** | 要自己维护格式转换，大约 150 行 |

## 决定
采用 **C**。
- 内部类型：`Message`、`ToolSpec`、`ToolCall`、`ToolResult`、`LLMResponse`，以及 `LLMClient` Protocol（见 design 第 8 节）。
- adapter：
  - `AnthropicLLM`：使用官方 `anthropic` SDK；
  - `OpenAILLM`：使用官方 `openai` SDK；
  - **Gemini 复用 `OpenAILLM`**，只把 `base_url` 换成 Google 的 OpenAI 兼容接口。
- 配置：
  - `LLM_PROVIDER`：anthropic | openai | gemini；
  - `LLM_MODEL`：anthropic 默认 `claude-sonnet-5-5`，openai 和 gemini 必须显式填写，不猜模型 ID；
  - `LLM_FAST_MODEL`：可选，不填就和主模型相同。
- **agent、gate、tools 都只 import `llm.base`**，不能 import 任何 provider 的 SDK。这一点由 P8 审查和一个 grep 测试来保证。

## 后果
- ✅ 只改 `.env` 就能切换 provider（AC-14-2）。
- ✅ 格式转换是纯函数，不需要 key 就能做单元测试（AC-14-1）。
- ✅ 面试时可以讲清楚两家 API 在 tool calling 上的差异：
  - 工具结果的位置不同；
  - `arguments` 一个是对象，一个是 JSON 字符串；
  - `is_error` 字段只有 Anthropic 有；
  - 强制调用某个工具的写法不同。
- ⚠️ **Gemini 不在作业允许的范围内，只用于开发。** 交付前必须用 Claude 跑完整套 eval 并存档（AC-14-3、NFR-10）。README 写明默认 provider 是 anthropic。（两处都已被下面的修订取代：交付和默认都是 openai。）
- ⚠️ OpenAI 兼容接口在细节上可能和 OpenAI 本身有差异，比如并行工具调用、`tool_choice` 的支持程度。T4 做冒烟测试时要验证这些差异，发现问题就记进本 ADR。

## T4 冒烟记录（2026-12-01）
- 👁 **Gemini 对无效的 key 返回 HTTP 400**（`INVALID_ARGUMENT`，"Please pass a valid API key"），不是 401；错误体是一个**列表** `[{"error": {...}}]`，SDK 不会解析它，`exc.message` 只有 "Error code: 400"。
  - 处理：`openai_llm.error_detail()` 从列表或字典里取出服务端的错误信息；信息里提到 API key 时，按"key 被拒绝"处理并提示 `GEMINI_API_KEY`。
- 👁 **Gemini 3 系列的 thought_signature**：带思考的模型在 tool call 上附加一个非标准字段 `extra_content.google.thought_signature`（只出现在一批并行调用的**第一个**上），下一轮把对话发回去时**必须原样带上**，否则返回 400 "Function call is missing a thought_signature"。
  - 处理：`ToolCall` 新增不透明字段 `provider_data`（不参与比较、不打印）。OpenAI adapter 把 tool call 上 SDK 不认识的字段（`model_extra`）存进去，发送时原样合并回 tool call。Agent 代码不读它，轨迹里也不记录它。
- 👁 `gemini-3.7-flash` 冒烟全部通过（`SMOKE OK`）：
  - 一次回复里有 **2 个并行工具调用**，id 形如 `call_<19 位数字>`，两两不同；
  - 工具结果（`role: "tool"`）回传后，正常给出最终文字回答；
  - `ERROR: ` 前缀的错误结果被理解为失败，模型如实说明拿不到数据；
  - 强制 `tool_choice={"type": "function", ...}` 生效，返回指定工具的调用；
  - `max_tokens` 参数名被接受。

## 修订：交付改用 OpenAI（2026-12-01，P7 之前）
- 背景：Claude API 没能开通，开发者现在只有 OpenAI 的 key。OpenAI 同样在 H2 允许范围内，所以**交付改用 openai**。Anthropic adapter 保留（有单元测试），但没有用真实 key 跑过。
- 👁 **实测：Chat Completions 上"推理 + 函数工具"不能同时用**。gpt-6.x 系列默认开启推理，带 `tools` 的请求返回 HTTP 400："Function tools with reasoning_effort are not supported ... use /v1/responses or set reasoning_effort to 'none'"。逐个模型探测：

  | 模型 | `reasoning_effort=none` | `low` |
  |---|---|---|
  | `gpt-6.2-sol` | ❌ 不支持 `none` | ❌ 不允许带工具 |
  | `gpt-6.1-terra` | ✅ 调用了工具（2.1 秒） | ❌ |
  | `gpt-6-luna` | ✅ 调用了工具（1.0 秒） | ❌ |

- 决定：
  - OpenAI 请求固定带 `reasoning_effort="none"`（`llm/__init__.py` 的 `OPENAI_REASONING_EFFORT`）；Gemini 不发这个参数，行为不变。我们的每次调用都带工具，所以不需要按调用切换。
  - 不为 Sol/Astra 写 Responses API adapter：工作量大，而这个任务关掉推理的模型就够用，成本也低得多。将来要用推理模型，再加一个 Responses adapter（仍然只改 `llm/`）。
  - 交付配置：`LLM_MODEL=gpt-6.1-terra`（$1/$5 每 1M tokens）、`LLM_FAST_MODEL=gpt-6-luna`（$0.10/$0.50）。按 T10 的用量估算，8 个用例一轮约 $0.3。
- 冒烟（关掉推理后）：terra 和 luna 都 `SMOKE OK`，并行 2 个工具调用、工具结果回传、错误结果、强制 `tool_choice` 都正常。
- ⚠️ AC-14-3 改为：交付前用 **OpenAI** 跑完整套 eval 并存档。

## 修订：代码默认值也改成 OpenAI（2026-12-02，P10 之后）
- 背景：上一次修订只改了交付配置（`.env.example`），代码在不设 `LLM_PROVIDER` 时仍默认 anthropic。可是 Claude 从来没用真实 key 验证过，把它当默认值等于让没配全的人直接走一条没测过的路。
- 决定（用户裁决）：
  - `config.py`：`DEFAULT_PROVIDER = "openai"`；`DEFAULT_MODELS` 给出每个 provider 的默认（主模型，快速模型）：openai → (`gpt-6.1-terra`, `gpt-6-luna`)，anthropic → (`claude-sonnet-5-5`, 同上)；gemini 仍然必须填 `LLM_MODEL`。
  - 只设了 `LLM_MODEL`、没设 `LLM_FAST_MODEL` 时，两者相同（和以前一样）；都不设时用该 provider 的默认快速模型。
  - 所以最少只需要 `OPENAI_API_KEY` 一项配置。
  - `.env.example`、README 把"默认 = OpenAI，唯一验证过"放在最显眼的位置；anthropic 标为"未验证"，需要显式设置 `LLM_PROVIDER=anthropic`。
- 第 39 行"README 写明默认 provider 是 anthropic"作废。
