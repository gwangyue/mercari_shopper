# ADR-007：Mercari 数据的录制与回放

- 状态：已采纳（2026-12-01，P6 期间提出）
- 对应：FR-15；NFR-09、NFR-10；AC-14-3

## 背景
- **eval 对比会受数据漂移影响**：P7 要比较 Gemini 和 Claude。Mercari 的数据每分钟都在变，两次 eval 访问的是不同时刻的真实数据，结果的差异就分不清是模型造成的还是数据造成的。
- **面试演示需要保险**：现场如果网络不好，或者接口刚好变了，需要能离线演示完整流程。
- **测试数据要能低成本扩充**：P3 的 fixture 是手工抓下来的。录一次真实运行，就能自动得到一组脱敏后的真实数据。

这个需求不在最初的 SPEC 里，是开发者把 sentinelops 项目的经验带过来的。

## 选项
| 选项 | 说明 | 问题 |
|---|---|---|
| A. 在 httpx transport 层录制 | 包装 transport，拦截每个请求 | 要在 transport 里重新解析请求体，去掉 `searchSessionId`，忽略 DPoP 头。**这套 key 的标准化，T2 的缓存已经做过一遍**，等于重复实现 |
| B. vcrpy / pytest-recording 之类的库 | 现成的 HTTP 录制 | 定位是测试工具，不适合作为运行时的 CLI 模式；还要自己写 matcher 来忽略 DPoP 和 `searchSessionId`；多一个依赖 |
| **C. 复用 `MercariSource._fetch()` 的存储钩子** | 缓存、录制、回放实现同一个存储接口（`get`/`set`），挂在同一个钩子上 | 录制的粒度是"解析前的原始 JSON"，不是完整的 HTTP 交互，不保存状态码和响应头。不过回放只需要 JSON |

## 决定
采用 **C**。T2 写好的 `_fetch()` 已经是"先查存储 → 没命中就访问网络 → 写回存储"的结构，key 也已经标准化过（`cache_key` 不包含 `searchSessionId`，DPoP 头本来就不参与）。

| 模式 | 挂在钩子上的存储 | get | set |
|---|---|---|---|
| `live` | `FileCache`（TTL 30 分钟，`.cache/`，不提交） | 没过期就命中 | 原样写入 |
| `record` | `CassetteStore(mode="record")` | **永远返回未命中**，强制访问网络（AC-15-4） | **脱敏后**写入 `cassettes/<name>/<key>.json`，附带 method、url、请求体和录制时间，方便人工查看 |
| `replay` | `CassetteStore(mode="replay")` | 命中就返回；没命中抛出 `CassetteMiss`（`SourceError` 的子类），消息里写明请求和录制名 | 不会被调用 |

**双重保险**：在 replay 模式下，`make_source` 给 MercariSource 注入一个"一旦被调用就报错"的 httpx transport。即使代码出了 bug，也不会偷偷访问网络（AC-15-1）。

**脱敏**：把 P3 spike 里的 `scrub_detail` 搬进 `sources/recording.py`，在写入前删掉评论、卖家昵称和头像（P8 起还删掉卖家账号 id、账号时间戳，以及搜索结果里的 `sellerId`/`buyerId`，见 design §7.1）。所以录制文件可以提交进仓库（AC-15-3）。

**只录 Mercari 的数据，不录 LLM 的响应**：
- eval 的目的就是让不同模型基于同一份数据重新推理；
- LLM 的回放非常脆弱，prompt 改一个字，后面的录制就全对不上了。

## 后果
- ✅ 改动小：新增 `sources/recording.py`，大约 60 行；`_fetch()` 的 `set` 多传一个 meta 参数；`make_source` 按模式选择存储。MercariSource 的其余代码，以及工具和 Agent，**完全不用改**。
- ✅ eval 可以复现：`run_evals.py --replay eval_v1`，结果文件里记录 provider 和 cassette 名称（AC-15-5）。
- ✅ 面试可以离线演示：`--replay demo`（演示 query 用 E1；P7 用交付配置录了 3 次，回放稳定给出 3 件推荐，见设计 §7.1）。
- ⚠️ 回放只能覆盖录制时访问过的请求。如果 Agent 在回放时换了一个录制里没有的关键词，就会触发 `CassetteMiss`，工具把它作为 is_error 返回，Agent 只能用已有的候选继续。
  - 应对：录制 eval 数据时，让**多个 provider 各跑一遍 record**，把覆盖面录全。录制文件里的同一个 key 会被覆盖成最新版本，这是可以接受的。
  - 在 eval 报告里统计 `CassetteMiss` 的次数，作为"覆盖不全"的信号。
- ⚠️ 录制文件会越来越旧，它代表的是录制那一刻的市场。README 里要写明：回放用于复现和演示，结论以 live 模式为准。
- 📝 以后可以做的：用轨迹文件生成 ScriptedLLM，实现"完整复现某一次运行"，用来调试渲染。写进 README 的 Improvements。

## T10 观察（2026-12-01）
- 👁 用 Gemini（`gemini-3.7-flash`）`--record eval_v1` 录了 8 个用例（53 个文件），紧接着**同一个模型** `--replay eval_v1` 跑一遍：**27 次 cassette 未命中**。LLM 每次选的关键词都不完全一样，即使是同一个模型。
- 后果：E4 的 6 个关键词全部未命中，候选池为空，推荐 0 件。这个空结果说明的是"录制没覆盖到"，不是模型的问题。eval 新增 `not_starved_by_cassette` 检查，把这种情况判为失败。
- 结论（补充本 ADR 的"应对"）：
  - **一次录制不够**。正式对比前，用每个要比较的 provider 各跑一遍 `--record eval_v1`（同一个 key 会被覆盖成最新版本），尽量把关键词的变化覆盖全；
  - 对比报告里同时看 `cassette_misses`：未命中多的用例，结论要打折扣。

## P7 观察（2026-12-01，OpenAI）
- 👁 用 `gpt-6.1-terra` 在同一份 `eval_v1` 上再 record 一遍（并入 Gemini 录的内容），紧接着用**同一个模型** replay：**44 次未命中**，比 Gemini 那次（27 次）还多。E4（礼物，没有具体商品）一个用例就有 11 次：没有明确商品时，模型每次想到的方向都不同。
- 结论：**"每个 provider 各录一遍"补不全覆盖**。搜索词由 LLM 决定，每次运行都可能不同，录制只能覆盖"见过的"那些。所以：
  - 回放的端到端 eval 只适合作为**冒烟测试**和离线演示，不能单独用来比较模型或 prompt 的好坏；
  - 对比时必须看 `cassette_misses`，未命中的用例结论要打折扣（`compare.py` 会给出警告）；
  - 要做公平对比，需要把"会不会搜"和"会不会挑"分开测：挑选能力用**固定候选集**（不管关键词是什么，都返回该用例录好的候选），改写能力用"期望关键词"规则检查。这是已经讨论过、暂缓实施的 eval 第三、四部分，写进 README 的 Improvements。
