# ADR-002：数据源用 Mercari 内部 API + 自己签 DPoP

- 状态：已采纳（2026-12-01）
- 对应：Q2；FR-05、FR-06、FR-07、FR-08；NFR-03、NFR-08
- 证据：`docs/03_recon.md`、`spikes/try_api.py`

## 背景
作业需要拿到商品的名称、价格、成色，卖家评分是可选项。P3 侦察的发现：
- jp.mercari.com 是 Next.js SPA，原始 HTML 里商品链接数为 0；
- 前端调用的是内部 API `api.mercari.jp`；
- 每个请求必须带 DPoP 头，**但用随机生成的密钥签名就能通过，不需要登录**。

## 选项
| 选项 | 优点 | 缺点 |
|---|---|---|
| HTML 解析（requests + BeautifulSoup） | 最简单 | **已证伪**：HTML 里没有数据 |
| **A. 直接调内部 API，自己实现 DPoP** | 快（每次请求约 1 秒）；返回结构化 JSON；依赖少（httpx + cryptography）；约 40 行代码 | 依赖未公开的接口，可能随时改版；服务条款上是灰色地带 |
| B. A + `mercapi` 第三方库 | 少写 40 行 | 多一个依赖；版本可能落后于接口；DPoP 原理被封装起来，面试时少了一个能讲的点 |
| C. Playwright 渲染页面，再拦截接口响应 | 接口改版时能跟着页面走 | 要下载约 300MB 的 Chromium；慢 5–10 倍；评审的安装步骤变复杂；接口一改，拦截和解析也要改 |

## 决定
采用 **A**，第一期**不做** Playwright 兜底。
- 在 `sources/dpop.py` 里实现 DPoP：每个进程一对 P-256 密钥；签名用 raw r‖s；`htu` 不带 query string。
- `MercariSource` 负责限速（≥ 1 秒）、重试（2 次，指数退避）、TTL 文件缓存，以及把接口的字符串字段转成正确的类型。
- 用 `SearchSource` Protocol 做隔离，将来加 Playwright 或者官方接口，只需要新增一个实现。

## 后果
- ✅ 在线运行时延迟低、依赖少，评审用 `pip install -r requirements.txt` 就能跑起来。
- ✅ 离线测试用 P3 存下的真实响应，不受网络影响。
- ⚠️ 接口改版就会失效。缓解办法：
  - `pytest -m live` 作为报警器；
  - 错误信息明确指出是哪个接口、什么状态码；
  - 数据源可以整体替换。
- ⚠️ 服务条款：README 里写明仅用于作业演示，并且做了限速、只发少量请求、不登录、不存储个人数据。
- 📝 生产环境的正确做法是去拿官方的合作接口。这一点写进 README 的 Improvements。
