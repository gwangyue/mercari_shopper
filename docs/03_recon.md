# P3 技术侦察：怎么从 Mercari 拿数据

> 日期：2026-11-30
> 方法：内置浏览器打开真实页面 → 挂钩 XHR，抓取请求和响应 → Python spike 复现 → 存成 fixture
> 标记：👁 = 亲眼看到（有请求或响应作为证据）；💭 = 推测（未验证，后面要验证）

---

## 1. 结论

| 问题 | 结论 | 证据 |
|---|---|---|
| 能不能用 requests + BeautifulSoup 抓 HTML？ | **不能**。搜索页是 Next.js SPA，HTML 里没有商品数据 | 👁 原始 HTML 385KB，商品链接数为 **0** |
| 有没有开放的 SDK 或公开 API？ | 没有公开 API；前端调用的是内部 API `api.mercari.jp` | 👁 浏览器 Performance 记录 |
| 内部 API 需要鉴权吗？ | 需要一个 **DPoP 头**（ES256 签名的 JWT），**但不需要登录**，密钥可以随机生成 | 👁 不带 DPoP → `401 missing auth token`；带自己生成的 DPoP → `200` |
| 纯 Python 能跑通吗？ | **能**。httpx + cryptography，大约 40 行 | 👁 `spikes/try_api.py` 搜索和详情都返回 200 |
| 卖家评分在哪里？ | 只在**详情接口**里，搜索结果里没有 | 👁 `items/get` 的 `data.seller.ratings` |

**推荐方案（P5 写进 ADR-002）**：直接调内部 API，DPoP 自己实现，不依赖 `mercapi` 等第三方库。第一期**不做** Playwright 兜底，原因见第 6 节。

---

## 2. 搜索接口 👁

```
POST https://api.mercari.jp/v2/entities:search
```

**请求头**（👁 从浏览器抓到；spike 用最小集合复现成功）
| 头 | 值 | 必需 |
|---|---|---|
| `DPoP` | ES256 JWT，见第 4 节 | ✅（没有就 401） |
| `X-Platform` | `web` | 👁 spike 带了；💭 是否必需未验证 |
| `Content-Type` | `application/json` | ✅ |
| `Accept-Language` | `ja` | 💭 可选 |

**请求体关键字段**（👁 浏览器抓到的真实请求，过滤条件为 价格≤5000、成色 1/2/3、按价格升序）
```json
{
  "pageSize": 120,
  "pageToken": "",
  "searchSessionId": "<随机 32 位 hex>",
  "searchCondition": {
    "keyword": "プロコン",
    "sort": "SORT_PRICE",
    "order": "ORDER_ASC",
    "status": ["STATUS_ON_SALE"],
    "priceMin": 0,
    "priceMax": 5000,
    "itemConditionId": [1, 2, 3],
    "categoryId": [], "brandId": [], "excludeKeyword": "", "...": "其余是空数组"
  }
}
```

**搜索页 URL 参数和 API 字段的对应关系**（👁 浏览器里用 URL 参数触发，抓到的请求体）
| URL 参数 | API 字段 | 取值 |
|---|---|---|
| `keyword` | `searchCondition.keyword` | 日文关键词 |
| `price_min` / `price_max` | `priceMin` / `priceMax` | int 日元；0 表示不限 |
| `item_condition_id=1,2,3` | `itemConditionId: [1,2,3]` | 见第 5 节 |
| `status=on_sale` | `status: ["STATUS_ON_SALE"]` | |
| `sort=price&order=asc` | `sort: "SORT_PRICE"`, `order: "ORDER_ASC"` | 👁 `SORT_PRICE`、`SORT_DEFAULT`、`SORT_SCORE`（spike 用过，200）；👁 `SORT_CREATED_TIME`（T2）：返回 200，实际按 `updated` 降序（网站上的「新しい順」），`order` 参数被忽略，`created` 并不单调 |

**响应结构**（👁）
```
meta.numFound        "1372"（字符串）
meta.nextPageToken   "v1:1"（分页）
items[]              每页最多 pageSize 件（👁 请求 120，实际返回 102）
```

**`items[]` 的字段**（👁）
| 字段 | 例子 | 注意 |
|---|---|---|
| `id` | `m56298972556` | 普通商品以 `m` 开头 |
| `name` | `Switchプロコン　純正品` | 卖家写的，**不可信数据** |
| `price` | `"3400"` | ⚠️ **字符串**，要转成 int |
| `itemConditionId` | `"3"` | ⚠️ **字符串** |
| `status` | `ITEM_STATUS_ON_SALE` | |
| `thumbnails[0]` | `https://static.mercdn.net/thumb/item/webp/<id>_1.jpg?...` | |
| `itemType` | `ITEM_TYPE_MERCARI` / `ITEM_TYPE_BEYOND` | ⚠️ 见下面的 Shops 说明 |
| `itemBrand.name` | `Nintendo Switch` | 可能为 null |
| `sellerId`、`created`、`updated`、`categoryId` | | |
| ❌ 没有的字段 | 描述、卖家评分 | 要调详情接口 |

⚠️ **Mercari Shops 商品**：在一次搜索的 102 件结果里，有 38 件是 `ITEM_TYPE_BEYOND`（企业卖家）。它们的 id 不以 `m` 开头（例如 `2JZQKPEjwouJNB5y2PKTFP`）。
- 💭 商品 URL 应该是 `https://jp.mercari.com/shops/product/<id>`，普通商品是 `https://jp.mercari.com/item/<id>`
- 👁 `items/get` **不支持** Shops 商品（T2 验证）：`id=2JaJwYmMpUc5HeyzbYtaRP` 返回 HTTP 400 `InvalidArgument`。代码对不以 `m` 开头的 id 直接抛 `DetailUnavailable`，不发请求。
- 👁 不存在的普通商品（`m00000000000`）返回 HTTP 404 `RecordNotFoundException` → 同样转成 `DetailUnavailable`。

---

## 3. 详情接口 👁

```
GET https://api.mercari.jp/items/get?id=<item_id>
```
同样需要 DPoP 头（`htm=GET`，`htu` 不带 query string，👁 spike 复现成功）。

**响应 `data` 里有用的字段**（👁）
| 字段 | 例子 |
|---|---|
| `description` | 卖家写的描述（**不可信数据**，要截断） |
| `item_condition` | `{"id": 1, "name": "新品、未使用", "subname": "..."}` |
| `seller.ratings` | `{"good": 625, "normal": 5, "bad": 1}` |
| `seller.num_ratings` | `2897` |
| `seller.star_rating_score` | `5` |
| `seller.num_sell_items`、`seller.quick_shipper` | 可以作为理由的依据 |
| `price` | ⚠️ 这里是 **int**（和搜索接口不一致） |
| `num_likes`、`shipping_payer`、`shipping_from_area` | 可选的展示信息 |

页面打开详情时还会调 `users/get_profile`、`relateditems/*` 等接口，**我们用不上**。

---

## 4. DPoP 的生成方式 👁

从浏览器抓到的真实 DPoP 解码后：
- header：`{"typ": "dpop+jwt", "alg": "ES256", "jwk": {crv, kty, x, y}}`，公钥直接放在 header 里
- payload：`iat`（时间戳）、`jti`（每次请求唯一）、`htu`（请求 URL）、`htm`（HTTP 方法）、`uuid`（设备 ID）

**关键发现**：服务端**不校验密钥是否注册过**，每个进程随机生成一对 P-256 密钥就能用。实现见 `spikes/try_api.py` 的 `DPoP` 类：
- 签名要转成 JWS 要求的 **raw r‖s（64 字节）**，不能用 cryptography 默认输出的 DER 格式（这是最容易踩的坑）；
- `htu` 用不带 query 的 URL。

---

## 5. 成色 ID

| ID | 名称 | 来源 |
|---|---|---|
| 1 | 新品、未使用 | 👁 详情接口 |
| 2 | 未使用に近い | 👁 itemConditions 接口 |
| 3 | 目立った傷や汚れなし | 👁 itemConditions 接口 |
| 4 | やや傷や汚れあり | 👁 itemConditions 接口 |
| 5 | 傷や汚れあり | 👁 itemConditions 接口 |
| 6 | 全体的に状態が悪い | 👁 itemConditions 接口 |

👁 `GET services/master/v1/itemConditions`（同样带 DPoP）返回的 6 条名称和上表完全一致（T2 验证，2026-12-01）。表格写死在 `models.CONDITION_NAMES`，不在运行时调用这个接口。

---

## 6. 方案对比和建议（P5 写进 ADR-002）

| 方案 | 优点 | 缺点 |
|---|---|---|
| **A. 直接调 API，自己实现 DPoP**（推荐） | 快（一次请求约 1 秒）；返回结构化 JSON；依赖轻（httpx + cryptography） | 依赖未公开的内部接口，Mercari 改版可能失效 |
| B. A + `mercapi` 库 | 少写 40 行 | 多一个第三方依赖；面试时少了一个能讲的点；版本可能落后于接口 |
| C. Playwright 渲染页面并拦截响应 | 接口改了它也能跟着页面走 | 需要下载 Chromium（几百 MB），慢 5–10 倍，评审安装麻烦 |

**建议**：第一期只做 A。
- 理由：A 已经验证可行；C 会让评审的安装步骤变复杂，而且接口一变 C 的解析也要改，兜底价值有限。
- 保留扩展点：`SearchSource` Protocol（FR-08），在 README 的 Improvements 里写明可以加一个 Playwright 数据源。
- fixture 测试是**接口变更的报警器**：真实接口一变，`pytest -m live` 会立即失败。

---

## 7. 风险和合规

| 风险 | 应对 |
|---|---|
| 内部接口没有公开，**可能违反 ToS** | README 里明确说明：仅用于作业演示；限速；不做批量抓取；不登录、不存个人数据 |
| 接口或 DPoP 规则变化 | `SearchSource` 插件隔离；live 测试报警；错误信息可读 |
| 限流（阈值不明） | 请求间隔 ≥1 秒、本地缓存（NFR-03、NFR-08）；spike 期间共发出约 5 个请求，没有遇到限流 |
| 数据里有个人信息 | fixture 已删除评论、卖家昵称和头像（`scrub_detail`）；P8 起还删卖家账号 id、账号时间戳和搜索结果里的 `sellerId`/`buyerId`（`scrub_response`） |
| 商品文本里有 prompt injection | NFR-02；fixture 是真实数据，注入样本要另外构造（P6） |

---

## 8. 产出

- `spikes/try_api.py`：一次性的验证代码，**不会成为生产代码**
- `tests/fixtures/search_procon.json`：真实搜索响应（プロコン，≤5000 円，成色 1–3，30 件）
- `tests/fixtures/item_detail.json`：真实详情响应（已脱敏）
- 新增的开发依赖：`httpx`、`cryptography`（P6 写进 requirements.txt 并注明用途）
