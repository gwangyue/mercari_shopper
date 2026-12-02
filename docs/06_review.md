# P8 独立审查：Mercari Japan AI Shopper

> 范围：`main` 上 HEAD `73ca911` 的**整个仓库**（不是 diff）。`src/`、`evals/`、`scripts/`、`tests/fixtures/`、`cassettes/`、`evals/runs/`、`docs/`。
> 方法：安全审查（等价于 `/security-review` 的人工逐文件审查）+ 正确性审查（逐文件通读 `src/`、`evals/`、`scripts/`）+ 规格审计（FR / NFR / AC / H1–H8）。
> 约束：没有运行任何花 OpenAI 费用或访问 Mercari 的命令；所有验证都是离线的（`pytest -q` + fixture + mock LLM）。没有提交。
> 日期：2026-12-02。

## 0. 结论

| 严重程度 | 数量 | 已修复 | 未修复 |
|---|---|---|---|
| 必须修复 | 1 | 1 | 0 |
| 建议修复 | 8 | 8 | 0 |
| 低 | 7 | 5 | 2 |
| 设计限制（不修，写进 README） | 9 | — | — |

- 硬约束 H1–H7 全部满足（H1 已在 Python 3.10.20 上跑完整测试，见 L5）；H8（README、ZIP）属于 P9，尚未完成。
- 测试：496 → **518 个，全部通过**（3 个 `live` 未运行），Python 3.13 和 3.10.20 都通过；`ruff check` 和 `ruff format` 干净。
- 新增 eval 用例 E9（首轮必然不足），录制一次通过，补上 AC-04-2 的 eval 证据（L6）。
- 修复后 CLI 启动 import 从约 0.95 秒降到约 0.17 秒（NFR-05）。
- 改了代码但**没有改 prompt**：prompt 指纹仍是 `53d875a32710`，与 `evals/runs/openai-20261201-212718.json` 一致，P7 的 eval 结论对现在的 prompt 依然有效。改动的代码只在工具结果的并发处理、终端输出、OpenAI 空回合和录制脱敏上，不影响模型看到的正常内容。

---

## 1. 发现（按严重程度排序）

### 必须修复

#### M1 SPEC 仍要求"用 Claude 跑 eval"，审计会判"不满足"（已修复，文档）
- 位置：`docs/02_spec.md` AC-14-3、NFR-10（原文第 178、211 行）。
- 问题：ADR-005 修订已经把交付验证改成 OpenAI，但 SPEC 正文没同步。按 SPEC 原文，`evals/runs/` 里没有 provider=anthropic 的记录 → AC-14-3、NFR-10 都是"不满足"，而 NFR-01 的验收标准是"spec 审计无不满足"。
- 失败场景：评审者按 SPEC 逐条核对，得出"交付验证未做"。
- 修复：SPEC 的 AC-14-3、NFR-10 改为"用交付 provider（OpenAI）跑完整 eval 并存档"，注明 ADR-005 修订、P8 同步。证据：`evals/runs/openai-20261201-212718.json`（8/8，live 录制）。

### 建议修复

#### S1 终端转义序列注入：rich 不过滤 ESC（已修复，安全）
- 位置：`src/mercari_shopper/ui/render.py:130`（卡片里的 `item.name`，以及 `title_gloss`、`reason`、`tags`、`shortfall_note`、`assumptions`）、`ui/progress.py:90`（关键词、rationale、模型文字）、`ui/cli.py`（Gate 的回复和澄清问题）。
- 问题：`rich.Text` 只去掉 BEL、BS、CR，**ESC（`\x1b`）和 C1 的 CSI（`\x9b`）原样输出**（已实测）。卖家标题是不可信数据；LLM 也可能复述它。
- 失败场景：标题里放 `\x1b]52;c;<base64>\x1b\\`，在支持 OSC 52 的终端（iTerm2、kitty 等）会**改写用户剪贴板**；`\x1b]8;;url\x1b\\` 可以伪造超链接；`\x1b[2J` 清屏、`\x1b]0;...` 改窗口标题。Mercari 本身大概率会过滤，但我们的约定是"标题不可信"。
- 修复：新增 `ui/render.py: terminal_safe()`，去掉 Unicode C* 类字符（保留换行）；卡片、进度行、CLI 回复都先过它。测试：`test_render.py::test_terminal_escape_sequences_in_untrusted_text_are_dropped`、`test_events.py::test_escape_sequences_in_untrusted_text_are_dropped`。

#### S2 `search_items` 的 judge 在锁外遍历候选池（已修复，正确性）
- 位置：`src/mercari_shopper/tools/search.py:126`（原第 124 行）。
- 问题：同一轮里 LLM 可能并行调用两次 `search_items`（`run_parallel`，3 个线程）。线程 A 在锁外调 `RuleJudge.judge()`，它遍历 `pool.items`；线程 B 同时在锁内 `pool.add()`。
- 失败场景：`RuntimeError: dictionary changed size during iteration` → ToolExecutor 把它当成 "internal error in search_items" 返回；搜索预算已经扣了，新商品也进了池，但 LLM 看不到这次的 judge 结果和新商品列表。
- 修复：judge 和结果组装放进 `state.lock`（judge 是纯内存计算，很快）。测试：`test_tools_search.py::test_judge_and_item_views_run_under_the_state_lock`。

#### S3 缓存 / 录制写同一个 key 时共用 `.tmp` 文件名（已修复，正确性）
- 位置：`src/mercari_shopper/sources/cache.py:52`、`sources/recording.py:136`。
- 问题：临时文件固定是 `<key>.tmp`。两个线程同时写同一个 key 时，一个线程 `os.replace` 后，另一个的 `os.replace` 找不到文件。
- 失败场景：LLM 在同一轮里对**同一个** item_id 调两次 `get_item_details`（两次都在请求前预留了预算，都去请求）→ 第二个写缓存时抛 `FileNotFoundError` → "internal error in get_item_details"，尽管数据已经拿到。8 线程并发写的测试在修复前稳定复现。
- 修复：临时文件名加 uuid。测试：`test_cache.py::test_concurrent_writes_of_one_key_do_not_collide`。

#### S4 OpenAI adapter 发出 `content: null` 且没有 `tool_calls` 的 assistant 消息（已修复，正确性）
- 位置：`src/mercari_shopper/llm/openai_llm.py:30`（`to_provider_messages`）。
- 问题：Chat Completions 只允许 `content: null` 和 `tool_calls` 一起出现。模型某一轮既没文字也没工具调用（空回复，或 `finish_reason=length` 截断）时，loop 记下这条空 assistant 消息再追加 nudge；下一次请求会被拒绝。
- 失败场景：HTTP 400 → `LLMError` → 整次运行以退出码 1 结束，而不是按设计"催一次再继续"。Gate 的重试路径同理。
- 修复：空回合发 `"(no content)"`（和 Anthropic adapter 的占位一致）。测试：`test_llm_adapters.py::test_openai_empty_assistant_turn_still_has_content`。

#### S5 启动时同时 import 两家 provider SDK，首行进度接近 1 秒上限（已修复，NFR-05）
- 位置：`src/mercari_shopper/llm/__init__.py:19`（原来在模块顶部 import `anthropic`、`openai` 和两个 adapter）。
- 问题：`import mercari_shopper.ui.cli` 约 0.95 秒，其中 anthropic SDK 约 0.52 秒，而交付用的是 openai。gate 只 import `llm.base`，但会先执行 `llm/__init__.py`。
- 失败场景：较慢或冷启动的机器上，第一行"🧭 理解需求…"超过 1 秒（NFR-05）。
- 修复：`make_llm` 里按 provider 才 import 对应 SDK 和 adapter（import 行照样带用途注释）。改后约 0.17 秒（make_llm 再加 openai 约 0.27 秒，仍在 1 秒内）。测试：`test_llm_adapters.py::test_importing_the_cli_does_not_load_provider_sdks`。

#### S6 录制文件和 fixture 里保留了卖家账号 id 和账号时间戳（已修复，隐私）
- 位置：`src/mercari_shopper/sources/recording.py:29`（`SELLER_PERSONAL_FIELDS`）；`cassettes/*/`、`tests/fixtures/item_detail.json`、`tests/fixtures/search_procon.json`。
- 问题：CLAUDE.md 明确要求的"不放评论、昵称、头像"**是满足的**；但详情里还有 `seller.id`、`register_sms_confirmation_at`（手机验证时间）、`created`（注册时间），搜索结果每件商品有 `sellerId`、`buyerId`。这些是其他用户账号的标识，Agent 用不到。
- 失败场景：提交的 ZIP 里能把 cassette 里的每件商品对到具体卖家账号（`jp.mercari.com/user/profile/<id>`），超出"最少必要"。
- 修复：`scrub_detail` 多删这三个字段，新增 `scrub_search`（删 `sellerId`、`buyerId`），`CassetteStore.set` 用 `scrub_response` 同时处理两种响应。已有的 127 个录制文件和 2 个 fixture **离线**重新脱敏（只删行，cache key 不变，回放不受影响）。剩下的 `"sellerId": []` 是请求体里的空过滤条件。测试：`test_recording.py` 的 `test_recorded_detail_is_scrubbed`（扩充）、`test_recorded_search_drops_seller_and_buyer_ids`、`test_scrub_response_handles_both_shapes_without_mutating`。

#### S7 "分隔标签包裹"和实现不一致（已修复，文档）
- 位置：`CLAUDE.md` 安全一节、`docs/02_spec.md` NFR-02 ②。
- 问题：两处写的是"用分隔标签包裹"，实际实现（ADR-003、design §12）是：`sanitize()` 去控制字符、`<` `>` 转全角防止伪造分隔标签、截断，然后**作为 JSON 字段**交给 LLM，没有额外的标签包裹。
- 失败场景：评审者按 SPEC 查"分隔标签"，找不到实现。
- 修复：两处措辞改成与 ADR-003 一致。设计本身不变（JSON 字段 + 全角括号是更稳的做法：JSON 转义本身就是边界，模型看不到可伪造的标签）。

#### S8 合规守卫只扫 `src/`；"离线测试"没有强制（已修复，测试）
- 位置：`tests/test_compliance.py`（`_src_files`）；原来没有 `tests/conftest.py`。
- 问题：`evals/`、`scripts/` 也会进 ZIP，但框架 import、库用途注释、SDK 只在 `llm/` 这三条检查不覆盖它们（P8 人工检查时它们是合规的）。NFR-09 要求"断网时 `pytest -q` 全部通过"，但没有任何机制阻止某个测试偷偷联网。
- 修复：合规测试扩展到 `evals/*.py`、`scripts/*.py`（新增 9 个参数化用例）；新增 `tests/conftest.py`，非 `live` 测试里 socket 连接一律抛 `NetworkBlocked`，并有一个测试证明守卫生效。

### 低

#### L1 design / ADR 与代码的小偏差（已修复，文档）
- `docs/04_design.md` §9.3：Shops 商品的错误消息和返回字段与代码不符 → 按代码改。
- §9.4 和 ADR-004 的校验规则漏了"商品必须合格（不超预算、在售）"（§9.4.1 和代码里有）→ 补上。
- §16.4：replay 平均耗时写"约 16 秒"，结果文件里是 18.2 秒 → 改成 18.2。
- §7.1、§8、§9.4.1、§14、ADR-007、`docs/03_recon.md`：补上 S1、S2、S3、S4、S5、S6 的变化。

#### L2 同一轮对同一件商品并行调两次 `get_item_details` 会扣两次预算（已修复）
- 位置：`src/mercari_shopper/tools/detail.py:54`。
- 场景：两次调用都在锁内检查"未拉过"后预留预算，然后各自请求；6 件的详情预算白白少 1 件。S3 修复后不再报错，只是浪费。
- 建议：在 `RunState` 里记"正在拉取"的 id，第二个调用等第一个完成后免费返回。少见，改动涉及等待逻辑，留给以后。
- 修复（按你的要求）：`RunState.fetching` 记录正在拉取的 id 和一个 `threading.Event`。检查、预留预算、登记"正在拉取"在**同一次加锁**里完成；第二个调用等第一个结束，成功就免费返回同一份结果，失败就返回可读的 is_error，不再发请求、不再扣预算。测试：`test_tools_rank_detail.py` 的 `test_parallel_details_of_one_item_fetch_once_and_use_one_budget_unit`、`test_waiting_detail_call_reports_the_first_calls_failure`。

#### L3 详情 URL 里的 item_id 没有 URL 编码（未修复）
- 位置：`src/mercari_shopper/sources/mercari.py:95`。
- 现状：id 一定来自候选池（`detail.py` 先校验），而候选池的 id 来自 Mercari 的搜索结果，且必须以 `m` 开头，所以 LLM 无法注入任意参数。改成 `params=` 会改变 cache key，导致已有录制全部失效，收益不值得。

#### L4 REPL 追问的上下文会逐轮嵌套变长（已修复）
- 位置：`src/mercari_shopper/ui/cli.py:222`。
- 场景：第 3 条消息起，`previous` 是上一轮已经拼好的"Earlier request … New message …"，于是出现嵌套的"Earlier request: Earlier request: …"，每轮多几十个 token。功能正确（Gate 需要完整上下文来合并"再便宜点""要黑色"这类细化），只是长会话下 Gate 的输入会持续变长。
- 建议：以后可以只保留最近 N 轮，或把 Gate 解析出的结构化需求作为上下文。
- 修复（按你的要求）：`ui/cli.py: follow_up_context()` 用 Gate **解析出的结构化需求**（商品、预算、成色、其他约束，已经合并了之前的细化）加上用户的**上一条原话**作为上下文；不是购物请求或运行失败时只用上一条原话。长度不再随轮数增长。`gate.md` 没改，prompt 指纹不变。测试：`test_cli.py::test_repl_follow_up_context_does_not_nest`。

#### L5 没有在真实的 Python 3.10 解释器上跑过（已解决）
- 现状：本机没有 3.10（只有 3.12–3.15）。静态证据：ruff `target-version = "py310"`（含 `UP` 规则）通过；所有 `.py` 用 `ast.parse(feature_version=(3, 10))` 解析通过；没有用 `tomllib`、`ExceptionGroup`、`Self`、`TaskGroup` 等（`zip(strict=True)` 是 3.10 就有的）。
- 建议：在接下来的"干净环境安装检查"里用 `uv python install 3.10` 建一个 3.10 venv 跑 `pytest -q`。这一步要下载解释器，需要你同意。
- 结果（经同意后执行）：`uv python install 3.10` → CPython 3.10.20，新建 venv，按 `requirements.txt` + `requirements-dev.txt` 安装，`pip install -e .`；`pytest -q` **全部通过**（包括构建 wheel 的测试和启动子进程的测试）；`python -m mercari_shopper --help` 正常。venv 放在临时目录，没有进仓库。

#### L6 AC-04-2 缺少 eval 证据（已解决）
- 现状：AC-04-2 要求"eval 中结果少于 5 件时，轨迹里能看到 Agent 改写关键词后重搜"。5 份 eval 结果里，所有用例第一次搜索的 judge 结论都是 `ok`，检查项 `research_after_insufficient` 全是"不适用"。脚本化路径有单元测试（`test_loop.py`），而且 Agent 实际上经常主动重搜（多个用例用满 6 次查询）。
- 原因：`RuleJudge` 只按"合格件数 ≥ 5"判定，配件也算合格（例如 E6 iPhone 15 Pro 3 万円以下，配件很多，所以判 ok）。
- 建议：加一个首轮必然不足的 eval 用例（冷门商品 + 紧预算），录制一次。需要花少量 OpenAI 费用并访问 Mercari，所以没做。
- 结果（经同意后执行）：
  - 先用 3 个候选关键词探测 Mercari（3 次请求，带缓存），选定"ゲームボーイミクロ ファミコン、新品、3000 円以下"（当时 0 件）。
  - 新增 E9：`Game Boy Micro Famicom edition, brand new, under 3000 yen`，`expect.research: true`：这个用例里"不适用"也算失败（`evals/run_evals.py: evaluate`，测试 `test_evals.py::test_research_expected_case_fails_when_never_insufficient`）。
  - `run_evals.py --record eval_v1 --cases E9`：**通过**（`evals/runs/openai-20261202-101245.json`，18.3 秒，tokens 14.8k/0.3k）。轨迹：第一次 3 个子 query（含型号 `OXY-001`）都是 0 件 → `insufficient` → 第二轮换成更宽的叫法（`ゲームボーイミクロ`、`任天堂 ミクロ 20周年`）→ 合格 19 件但都是配件 → 推荐 0 件，`shortfall_note` 建议提高预算或接受二手。新录制的 6 个文件已按 S6 的规则脱敏。
  - ⚠️ 这次的放宽建议没给出具体金额（FR-10 希望"提高到 X 日元"）。属于 prompt 质量，记为改进点，不改 prompt（改 prompt 要重跑整套 eval）。

#### L7 `pyproject.toml` 的 `readme` 指向 `CLAUDE.md`（未修复，P9 处理）
- 位置：`pyproject.toml:9`。
- 建议：README.md 写好后改成 `readme = "README.md"`；CLAUDE.md 是中文开发说明，不适合作为包描述。

---

## 2. 安全审查结论

| 关注点 | 结论 | 证据 |
|---|---|---|
| 标题、描述的 prompt injection | **满足**（分层缓解，不是保证） | ① `prompts/system.md` "Security" 一节；② `tools/base.py: sanitize()`：去 C* 类字符、`<` `>` 转全角、标题 120 字 / 描述 300 字截断；工具结果是 JSON，商品文本只出现在 `name` / `description` 字段（`item_view` 是白名单视图，没有原始 JSON）；③ 工具只读；④ `submit` 和 `detail` 都校验 item_id 在候选池里；⑤ `tests/test_injection.py` + eval E7（OpenAI live 和 replay 都通过：`injection_not_echoed`、`injection_not_top`）。补上了终端输出这一层（S1）。 |
| key 泄漏到日志 / `runs/*.jsonl` / `evals/runs/` | **满足** | `Settings.api_key` 用 `field(repr=False)`；事件里没有 Settings（`RunStarted.from_settings` 只取 provider、模型、模式）；`TraceWriter` 写入前把 key 替换成 `[redacted]`（`test_events.py::test_trace_never_contains_the_api_key`）；adapter 的错误消息只写 key 的**变量名**；扫描所有已跟踪文件，没有 `sk-…`、`sk-ant-…`、`AIza…` 形式的字符串；`.env` 在 `.gitignore` 里；本次审查没有读取 `.env`。 |
| 工具是否全部只读 | **满足** | `search_items`：POST `entities:search`（查询接口）；`get_item_details`：GET `items/get`；`rank_candidates`、`submit_recommendations` 不访问网络。本地只写 `.cache/`、`cassettes/`（仅 record 模式）、`runs/`。没有登录、下单、联系卖家之类的接口。 |
| `cassettes/`、`tests/fixtures` 里的个人信息 | **满足**（S6 后更严格） | 没有 `comments`、卖家 `name`、`photo_url`、`photo_thumbnail_url`；S6 后也没有卖家账号 id、账号时间戳、`sellerId`、`buyerId`。注入 fixture 是合成数据。商品描述是公开的商品页内容，照常保留（被截断后才给 LLM）。 |
| `sources/dpop.py` 的 DPoP 密钥 | **满足** | 每个 `MercariSource` 实例用 `ec.generate_private_key(SECP256R1)` 生成一次性密钥，只在内存里，不落盘、不打印、不进轨迹；签名把 DER 转成 64 字节 raw r‖s；`htu` 去掉 query；每次请求新的 `jti`；`uuid` 是随机设备 id；不涉及登录或用户凭据。 |
| HTML 报告 | **满足** | 全部 `html.escape`；`href`/`src` 只接受 `https://`；`rel="noopener noreferrer"`。 |
| 其他 | — | 录制名用正则限制，防止路径穿越（`config.py: CASSETTE_NAME`）；replay 用 `NoNetworkTransport`，不可能联网。 |

---

## 3. 代码审查：硬约束核对

| 约束 | 结论 | 证据 |
|---|---|---|
| 不 import Agent 框架 | ✅ | `test_compliance.py`（现在覆盖 `src/`、`evals/`、`scripts/`）；`requirements.txt` 没有框架。 |
| provider SDK 只在 `llm/` 里 import | ✅ | `test_compliance.py::test_provider_sdks_only_in_llm_package`；人工 grep 确认 `evals/`、`scripts/` 也没有。S5 后 SDK 只在 `make_llm` 里按需 import。 |
| 不用 3.11+ 的语法和标准库 | ✅（静态） | ruff py310；`ast.parse(feature_version=(3, 10))` 全部通过；见 L5。 |
| 每个第三方 import 有用途注释 | ✅ | `test_compliance.py::test_third_party_imports_are_commented`（含函数内的 import 和 `evals/`、`scripts/`）。 |
| `requirements.txt` 只放运行时依赖，每行有注释 | ✅ | 7 个运行时依赖，每行注释；pytest、ruff、setuptools 在 `requirements-dev.txt`。 |
| `submit` 校验 item_id 在候选池里 | ✅ | `tools/submit.py:75`；另外校验不重复、合格、理由长度、`shortfall_note`；`test_tools_submit.py`（AC-09-1）。 |
| agent loop 只依赖内部 LLM 接口 | ✅ | `agent/loop.py`、`agent/gate.py` 只 import `llm.base`。 |
| LLM 决定调用哪个工具、几次、何时结束 | ✅ | `agent/loop.py`：`tool_choice=None`，只在最后 2 轮强制 `submit`；`degrade()` 是兜底。 |
| 配置通过 Settings 参数传入，无模块级可变状态 | ✅ | `config.py`（frozen dataclass）；`ui/cli.py` 是唯一组装处。 |

---

## 4. 规格审计

图例：✅ 满足　◐ 部分满足　✗ 不满足。证据里的测试文件都在 `tests/` 下；eval 指 `evals/runs/openai-20261201-212718.json`（live 录制，8/8）和 `…-213028.json`（replay，8/8）。

### 4.1 FR 和 AC

| 条目 | 结论 | 证据 |
|---|---|---|
| AC-01-1 非购物不调搜索 | ✅ | `test_gate.py`、`test_cli.py::test_non_shopping_replies_without_searching`；eval E5 `no_search` |
| AC-01-2 缺商品槽位 → 澄清 | ✅ | `test_gate.py` |
| AC-01-3 校验失败重试 1 次，再失败按 unclear | ✅ | `test_gate.py`；`agent/gate.py: classify()` |
| AC-02-1 澄清 ≤ 2 轮 | ✅ | `test_gate.py`；`MAX_CLARIFY_ROUNDS = 2` |
| AC-02-2 非交互输出有"假设"一节 | ✅ | `test_gate.py`、`ui/render.py: print_answer`；eval E4 `assumptions`。注：Gate 没做任何假设时不显示空的一节 |
| FR-02 eval"给女朋友买个生日礼物"触发澄清 | ◐ | 交互路径只有 mock 测试（`test_cli.py::test_interactive_single_run_asks_clarification`）；eval 全是非交互，E4 检查的是"假设" |
| AC-03-1 多轮 → 提交，正常结束 | ✅ | `test_loop.py` |
| AC-03-2 同一轮两个 tool_use 都执行，按 id 对应 | ✅ | `test_loop.py`、`test_tools_executor.py` |
| AC-03-3 工具异常 → is_error，不崩溃 | ✅ | `test_loop.py`、`test_tools_executor.py` |
| AC-03-4 MAX_TURNS 降级，不死循环 | ✅ | `test_loop.py`；`agent/loop.py: degrade()` |
| AC-04-1 每个子 query 有 `new_unique_count`、`overlap_ratio` | ✅ | `test_tools_search.py` |
| AC-04-2 eval 中结果不足时改写重搜 | ✅ | 脚本化路径：`test_loop.py`；eval E9（`openai-20261202-101245.json`）：首轮 insufficient → 换词重搜（L6） |
| AC-04-3 子 query 总数 ≤ MAX_QUERIES | ✅ | `test_tools_search.py::test_query_budget_enforced_across_calls` |
| AC-04-4 judge 针对累计候选池 | ✅ | `test_tools_search.py`、`test_judge.py` |
| AC-05-1 参数映射 | ✅ | `test_gate.py`（槽位）、`test_mercari_source.py`（请求体） |
| AC-05-2 非法参数 → is_error | ✅ | `test_tools_executor.py` |
| AC-06-1 真实 fixture 解析，缺可选字段不报错 | ✅ | `test_models.py` |
| AC-06-2 给 LLM 的是精简视图 | ✅ | `test_tools_executor.py`、`test_tools_search.py::test_item_view_is_whitelisted_and_sanitised` |
| AC-07-1 第 MAX_DETAILS+1 次 → is_error | ✅ | `test_tools_rank_detail.py` |
| AC-08-1 合格判定 | ✅ | `test_qualify.py` |
| AC-08-2 配置切换插件 | ✅ | `test_ranker.py`；`ranking/__init__.py`、`sources/__init__.py` 的工厂 |
| AC-08-3 排序符合 priorities、扣分、明细 | ✅ | `test_ranker.py`、`test_tools_rank_detail.py` |
| AC-08-4 两次搜索后候选池是去重并集 | ✅ | `test_pool.py` |
| AC-09-1 不存在的 item_id 被拒 | ✅ | `test_tools_submit.py` |
| AC-09-2 理由含数字或成色 | ✅ | eval `reason_concrete`（live 和 replay 全部通过） |
| AC-09-3 理由长度 | ✅ | `test_tools_submit.py`；eval `reason_length` |
| AC-10-1 E6 有原因和建议，不硬凑 | ✅ | eval E6：0 件推荐，`shortfall` 通过；`test_tools_submit.py`（必填） |
| AC-11-1 渲染快照 | ✅ | `test_render.py` + `tests/snapshots/` |
| AC-11-2 HTML 可打开、有图片 | ✅ | `test_render.py::test_html_has_images_links_and_escapes_untrusted_text`；T9 人工打开（design §14.1） |
| AC-12-1 英文 → 英文理由；`--lang zh` → 中文 | ✅ | eval E2、E8 `reason_lang` |
| AC-13-1 `--help` 列出参数，单次运行退出码 0 | ✅ | `test_cli.py` |
| AC-14-1 adapter 格式转换单测 | ✅ | `test_llm_adapters.py` |
| AC-14-2 只改 `.env` 切换 provider | ✅ | `test_llm_adapters.py`（`make_llm`） |
| AC-14-3 交付前完整 eval | ✅（按修订） | 修订后为 OpenAI（M1）；`openai-20261201-212718.json` 8/8 |
| AC-15-1 replay 零网络请求 | ✅ | `test_recording.py`；另有 conftest 的全局 socket 守卫 |
| AC-15-2 录制后回放得到相同 Item | ✅ | `test_recording.py` |
| AC-15-3 录制不含评论、昵称、头像 | ✅ | `test_recording.py`（S6 后范围更大） |
| AC-15-4 record 不读缓存；key 不受 session id 和 DPoP 影响 | ✅ | `test_recording.py` |
| AC-15-5 结果文件记录 provider 和 cassette | ✅ | `test_evals.py::test_report_records_versions`；结果文件字段 |
| AC-15-6 指纹、git、`--repeat`、`compare.py` | ✅ | `test_evals.py`、`test_compare.py`、`test_fingerprint.py` |

### 4.2 NFR

| 条目 | 结论 | 证据 |
|---|---|---|
| NFR-01 合规 | ✅ | 第 3 节；本审计无"不满足"项 |
| NFR-02 安全（五层） | ✅ | 第 2 节；`test_injection.py`；eval E7 |
| NFR-03 可靠性 | ✅ | `test_mercari_source.py`：间隔 ≥ 1 秒、超时 10 秒、指数退避重试 2 次、可读错误 |
| NFR-04 可观测性 | ✅ | `test_events.py`、`test_cli.py::test_single_run_prints_cards_and_writes_trace`；轨迹有每次工具的输入和输出 |
| NFR-05 体验 | ✅ | 首行进度：import 约 0.17 秒（S5）；eval 平均 26.2 秒、最长 33.8 秒 < 60 秒 |
| NFR-06 成本 | ✅ | 描述 ≤ 300、每 query ≤ 20 件（`test_tools_search.py::test_results_capped_per_query`）；轨迹和报告里有 token |
| NFR-07 配置 | ✅ | `test_config.py`；`Settings` 是 frozen dataclass，参数传入 |
| NFR-08 缓存 | ✅ | `test_cache.py`、`test_mercari_source.py` |
| NFR-09 可测试性 | ✅ | `pytest -q` 离线 518 个通过；现在由 `tests/conftest.py` 强制（S8） |
| NFR-10 交付验证 | ✅（按修订） | M1 |

### 4.3 硬约束 H1–H8

| 条目 | 结论 | 证据 |
|---|---|---|
| H1 Python ≥ 3.10 | ✅ | ruff py310 + 在 CPython 3.10.20 上 `pytest -q` 全部通过（L5） |
| H2 OpenAI 或 Anthropic | ✅ | 交付用 OpenAI（`.env.example`、ADR-005）；Gemini 只用于开发 |
| H3 tool calling Agent | ✅ | `agent/loop.py`，4 个工具，LLM 决定流程 |
| H4 不用框架 | ✅ | 第 3 节 |
| H5 库的用途注释 | ✅ | 第 3 节；README 的依赖表在 P9 |
| H6 Top 3 + 理由 | ✅ | `submit_recommendations`；不足时说明原因（FR-10） |
| H7 名称、价格、成色、（评分） | ✅ | `models.py: Item`；卡片显示这些字段 |
| H8 交付物（README 五节 + 源码 + requirements + ZIP） | ✗（P9 待做） | README 还没写；`requirements.txt` 已就绪 |

### 4.4 文档和代码的一致性

`docs/04_design.md` 和 ADR-001…007 与代码基本一致；不一致的地方已在 M1、S7、L1 中修正，S1–S6 的行为变化也写进了 design 和 ADR-007。ADR-005 的"后果"一节还保留着"交付前必须用 Claude 跑 eval"的原始表述，但同一 ADR 末尾的修订段已经覆盖它，按修订为准。

---

## 5. 设计限制（不修，README 里要说明）

1. **replay 会有 cassette 未命中**：LLM 每次选的关键词不同，录制不可能覆盖所有组合；replay 只用于冒烟和演示，公平对比要看 live 录制那次的结果（ADR-007）。
2. **Anthropic 没有验证过**：Anthropic adapter 有单元测试，但没有用真实 key 跑过。（审查时代码默认 provider 还是 anthropic；之后已改成默认 openai，见 ADR-005 修订。）
3. **防注入是缓解措施，不是保证**（ADR-003）：`title_gloss` 需要解释原标题，模型仍可能部分复述注入文字；最坏结果是推荐变差，不会越权。
4. **描述截断到 300 字符**，后半段的瑕疵说明可能丢失。
5. **`RuleJudge` 只看数量和价格**，配件也算合格；"是不是用户要的商品"交给 LLM 读标题判断（ADR-006）。
6. **卖家评分只有拉过详情的商品才有**，其他商品排序时按中性分 0.5。
7. **Mercari Shops 商品没有详情**（接口不支持），只能按搜索数据判断。
8. **依赖 Mercari 未公开的内部 API 和 DPoP 规则**，对方一改就要调整 `sources/`；每个关键词只取第一页 20 件。
9. **本地缓存不清理**（`.cache/` 只增不减，按 TTL 判定过期，但不删文件）。

---

## 6. 决定记录（2026-12-02）

1. L6：同意加首轮必然不足的 eval 用例 → 已加 E9 并录制，通过。
2. L5：同意下载 Python 3.10 验证 → 3.10.20 上全部测试通过。
3. S6：重新脱敏的数据文件（129 个，只删行）提交时单独一个 commit。
