# 资讯 / 情报源 MVP

独立的[市场与 AI 订阅简报](intelligence-bulletin.md)也使用本模块的公网连接校验与 RSS/Atom 解析器。两个入口的订阅、历史和调度独立，原有资讯池配置不会自动开启简报。


Issue #1707 的首版能力聚焦“合规资讯源采集、本地沉淀、可查询证据”，不把 RSS/Atom 混入按需搜索语义，也不默认新增独立舆情页。

> 与 A 股结构化标的事件的关系：本页描述的是可配置、可持久化的 RSS/Atom/NewsNow 情报池。个股分析另有一条按需、只读、fail-open 的结构化事件链路，通过 AkShare 拉取巨潮资讯公告和东方财富个股新闻；它不创建 `intelligence_sources`，也不把原始事件写入 `intelligence_items`。两条链路最终都会补充分析上下文，但来源契约与持久化边界不同。

## 能力范围

- 支持配置 RSS / Atom HTTP(S) 资讯源。
- 支持 NewsNow HTTP JSON 源，默认内置财联社热门、雪球热门股票、华尔街见闻快讯、金十数据和格隆汇事件等主流财经源。
- 支持查询内置 RSS/Atom/NewsNow 模板，并可从模板创建可测试、可启停的资讯源；也可以一键创建全部内置默认源。
- 内置 15 个精选 RSS 试点模板，覆盖宏观、AI、软件、半导体、新能源汽车、光伏、储能、医药、网络安全和商业航天；试点模板默认禁用，不会被自动刷新开关隐式启用。
- 保存资讯源配置、启用状态、作用域和最近一次拉取状态。
- 拉取条目落库到 `intelligence_items`，保存标题、摘要、URL、来源、发布时间、拉取时间、市场与作用域。
- 按 URL 去重；无 URL 条目使用 `no-url:intel:<hash>` 兜底键。
- 支持 `symbol` / `market` / `sector` 作用域，以及 `cn` / `hk` / `us` / `jp` / `kr` / `tw` / `global` 市场标记。
- 拉取批处理采用 fail-open：单个源失败不会阻塞其他源或主分析链路。
- 支持 retention 清理，避免资讯池无限增长。

## 安全边界

自定义 URL 会做基础校验：

- 只允许绝对 `http` / `https` URL；
- 禁止 URL 中携带 username/password；
- 禁止 `localhost`、`.local`、回环地址、内网地址、链路本地地址、保留地址、共享地址段和组播地址；
- 解析与拉取阶段显式禁用环境代理（如 `HTTP_PROXY`、`HTTPS_PROXY`、`ALL_PROXY`），避免通过环境代理绕过校验边界；
- 逐跳检查 DNS，连接固定到当次已验证的公网地址，TLS 证书按原域名校验。不会替换整个进程的 DNS 函数，也不会转发跨源凭据。
- 重定向后的最终 URL 也会再次校验；
- 错误消息会脱敏常见 `token` / `key` / `secret` 查询参数。

明确非目标：不做反爬、模拟登录、Cookie 抓取或非授权门户直抓。

## 配置项

```env
NEWS_INTEL_RETENTION_DAYS=30
NEWS_INTEL_FETCH_TIMEOUT_SEC=8
NEWS_INTEL_MAX_ITEMS_PER_SOURCE=50
NEWS_INTEL_AUTO_FETCH_ENABLED=false
NEWS_INTEL_AUTO_BOOTSTRAP_DEFAULTS=true
NEWSNOW_BASE_URL=https://newsnow.busiyi.world
```

`NEWSNOW_BASE_URL` 用于拼出 `GET {NEWSNOW_BASE_URL}/api/s?id=<source_id>`。

`NEWS_INTEL_AUTO_FETCH_ENABLED` 默认关闭。设为 `true` 后，个股分析、Agent 分析和大盘复盘在读取本地资讯池前会先执行一次 fail-open 自动刷新：缺少基础内置资讯源时自动创建并启用，已有但禁用的基础内置源会重新启用，然后拉取全部启用源并写入 `intelligence_items`。15 个精选 RSS 试点模板标记为 `pilot=true`、`auto_enable=false`，不会被该开关隐式创建或启用；需要先通过模板接口按需创建并显式启用。为避免每只股票重复请求外部站点，运行进程内有 60 分钟冷却；冷却内复用本地库数据。

受控试点可同时设置 `NEWS_INTEL_AUTO_FETCH_ENABLED=true` 和 `NEWS_INTEL_AUTO_BOOTSTRAP_DEFAULTS=false`。此时自动刷新不会创建或重新启用 8 个基础内置源，只会拉取数据库中已经显式启用的源，可严格把首批运行源控制在 12–15 个。

**外部依赖兼容性说明：**

- **官方项目与部署指南**：https://github.com/qqhann/newsnow
- **当前默认值** `https://newsnow.busiyi.world` 是公开示例实例，**非官方部署**，存在以下风险：
  - 可能因官方维护、限流或停止服务而不可用
  - 不保证稳定性、可靠性或数据准确性，仅用于演示和测试
  - 每个用户都指向同一公开实例，可能遭遇限流
- **生产环境强烈建议**：自建 NewsNow 实例或接入已确认可控的私有/企业部署，以确保稳定性和数据可靠性

**API 契约兼容性核验（部署前必做）：**

- 验证基础可达性和返回格式：
  ```bash
  curl -sS "${NEWSNOW_BASE_URL}/api/s?id=cls-hot" | python -c "import sys, json; data=json.load(sys.stdin); assert isinstance(data, dict) and isinstance(data.get('items'), list); print('OK')"
  ```
- 详细字段兼容性可参考自动化测试：`test_newsnow_source_fetches_json_items`，涵盖 `status`、`id`、`items[].title`、`items[].url`/`mobileUrl`、`items[].pubDate`/`items[].extra.date` 等字段
- **部署实例不在自动化上线保障范围内**；如果依赖公开示例实例，部署前务必在实际生产环境执行上述验证

## API

所有接口位于 `/api/v1/intelligence`。

- `POST /sources`：创建资讯源。
- `GET /sources`：查询资讯源。
- `GET /sources/templates?market=hk`：查询内置资讯源模板。
- `POST /sources/templates/{template_id}`：从内置模板创建资讯源，可覆盖名称、启用状态、作用域和说明。
- `POST /sources/defaults`：一键创建全部内置默认源；接口幂等，已存在的同名源会返回 `created=false`，不会重复插入。默认不传 `enabled` 时以 `false` 创建；如需默认启用可传 `{ "enabled": true }`。
- `POST /sources/test`：测试 payload，不落库。
- `POST /sources/{source_id}/fetch?dry_run=false`：拉取单个源。
- `POST /sources/fetch-enabled`：fail-open 拉取全部启用源。
- `GET /items?scope_type=market&market=cn&days=7`：查询资讯条目。

如果希望在本地 `.env`、Docker 或其他已显式透传环境变量的运行环境中自动完成“建源 -> 拉取 -> 入库 -> 分析消费”，设置：

```env
NEWS_INTEL_AUTO_FETCH_ENABLED=true
```

该开关代表用户明确同意运行时访问已配置的外部 RSS/Atom/NewsNow HTTP 源；默认关闭是为了避免未确认的外部请求、公开 NewsNow 示例实例压力和分析 prompt 输入变化。

## 精选 RSS 试点

第一批 15 个模板均为公开 RSS/Atom 地址，默认不创建、不启用：

| 方向 | 模板 |
| --- | --- |
| 宏观 | Federal Reserve Press Releases、ECB Press Releases |
| AI / 软件 | OpenAI News、Google Research Blog、Google DeepMind Blog、Hugging Face Blog、GitHub Blog |
| 半导体 / 新能源 | Semiconductor Engineering、CnEVPost、pv magazine International、Energy-Storage.news |
| 医药 / 安全 / 航天 | STAT、Fierce Biotech、Microsoft Security Blog、SpaceNews |

启用流程为“查询模板 -> 创建单源并保持禁用 -> `POST /sources/test` 或单源 fetch 验证 -> 显式启用”。分析读取时会先取标的级、同市场资讯，再补充 `market=global` 的试点证据并按 URL 去重，最终仍受新闻时间窗口和最多 6 条上下文限制。建议第一周只启用与关注标的行业直接相关的 4–6 个源，观察成功率、重复率和每轮延迟后再扩容。

这些来源是行业/公司/媒体证据，不等价于发行人法定披露；SEC 与 HKEXnews 的官方披露走独立的结构化监管链路，不能被 RSS 覆盖或替代。

## 官方披露与财报期权的请求稳态

定时报告会保留行情、K 线、官方披露和财报/期权的原有字段，不通过删减高权重数据来缩短耗时。SEC、HKEXnews 和 Yahoo 财报/期权使用各自的同主机串行门控；检测到 429 后进入短冷却，避免一个已超时的 SDK worker 与后续标的继续叠加请求。SEC/HKEXnews 的公开响应和完整财报/期权载荷会写入 `UPSTREAM_CACHE_DIR`，新鲜请求失败时允许读取 last-good 数据。已部署 Futu OpenD 且具备美股期权行情权限时，可显式开启 `EARNINGS_OPTIONS_FUTU_FALLBACK_ENABLED=true`：Yahoo 失败后改用只读 `get_option_chain` + `get_market_snapshot`，保留全到期合约的成交量、OI、买卖价和 IV，再执行同一成本/盈亏平衡/PoP 模型。Futu 路径不补造 Yahoo 财报日，财报日不可用时会显式告警。

自动发现的公共 SearXNG 实例会在当前进程内记录失败冷却：429、访问验证/拒绝以及 5xx/超时实例分别暂停后续轮询，仍会继续尝试尚未失败的候选和其他已配置搜索源。全部公共实例均处于冷却时本轮快速失败并保留明确诊断，避免每个标的、每类检索重复等待同一批已知不可用端点；自建 SearXNG 不应用这一公共池策略。

SEC 生产接入还应显式设置 `SEC_EDGAR_USER_AGENT` 为“组织或应用名称 + 可联系邮箱”。若该字段未包含联系邮箱，启动校验会告警；ticker 映射端点返回 403 后，同一进程会进入 30 分钟失败冷却，避免对报告中每个美股重复请求同一个被拒绝端点。冷却不伪造披露数据，报告继续标记官方源不可用；恢复高权重 SEC 数据仍需修正请求身份或合规出口。

last-good 不是新鲜数据：报告载荷会保留原始 `as_of`，并增加 `stale`、`stale_age_seconds`、`cache_status`、`fresh_fetch_error` 或 `stale_last_good:*` 告警。调用方不得把带这些标记的数据描述为实时成功。默认配置为：

```env
REGULATORY_RETRY_MAX=2
REGULATORY_SEC_REQUEST_MIN_INTERVAL_SEC=0.35
REGULATORY_HKEX_REQUEST_MIN_INTERVAL_SEC=1.0
SEC_EDGAR_USER_AGENT=daily-stock-analysis your-team@example.com
EARNINGS_OPTIONS_REQUEST_MIN_INTERVAL_SEC=2.0
EARNINGS_OPTIONS_RATE_LIMIT_COOLDOWN_SEC=90
EARNINGS_OPTIONS_LAST_GOOD_TTL_SEC=21600
EARNINGS_OPTIONS_FUTU_FALLBACK_ENABLED=false
UPSTREAM_CACHE_DIR=data/cache/upstreams
```

增加单请求 timeout 只扩大慢请求等待上限，不会降低请求频率；调整成功率时应优先修改请求间隔、429 冷却和 last-good TTL。RSS 自动刷新仍按启用源顺序执行并写入本地资讯池，不由上述官方披露/期权缓存替代。

A 股行业排行若收到 Tushare 明确的接口权限拒绝，会在当前分析进程内记住具体不可用接口，后续标的直接进入 efinance/AkShare 等既有 fallback；网络错误、超时和空数据不会被误判为永久权限限制。该优化只跳过当前套餐确定无法访问的重复调用，不降低成功数据的权重或字段。

港股、美股等离岸市场的基本面估值会复用主流程已取得的标准化实时行情，避免同一标的重复触发整条行情 fallback；字段、来源标记和后续基本面数据源保持不变。

腾讯主要指数接口可用于核验指数点位和涨跌，但没有提供可验证的指数货币成交额：港股指数字段会重复成交量，美股指数字段近似“指数点位 × 成交量”。大盘复盘对这类字段按缺失处理并显示 `N/A`，不会把合成量冒充港元或美元成交额；如需市场成交额，应接入具有明确单位契约的独立市场统计源。

> 说明：该开关只有在实际执行进程环境变量中可见时才会生效。仓库默认随带的 `00-daily-analysis.yml` 为 `env` 采用 allowlist 映射策略，未显式列入映射时，即便在仓库 Variables/Secrets 中设置同名变量也不会注入运行环境，因此默认 workflow 中不会自动接收该开关。若要在仓库自带每日分析任务里开启该能力，请在 workflow 中显式添加该变量透传，或改为本地/Docker 直接配置环境变量运行。

## NewsNow 默认源

NewsNow 不是 RSS，而是一个聚合热点平台。DSA 直接按 HTTP API 读取它的 JSON 返回，不需要 MCP：

```text
GET {NEWSNOW_BASE_URL}/api/s?id=cls-hot
```

本 PR 先接入以下财经相关默认源，保证流程能从“源配置 -> 拉取 -> 落库 -> 分析读取”跑通：

- `cls-hot`：财联社热门，偏 A 股和题材热点。
- `xueqiu-hotstock`：雪球热门股票，偏个股关注度。
- `wallstreetcn-quick`：华尔街见闻快讯，偏宏观、商品和市场事件。
- `jin10`：金十数据，偏全球宏观和外盘事件。
- `gelonghui`：格隆汇事件，偏港股和中概股上下文。

如果需要更多国内平台，可以继续通过 `POST /sources` 手动添加 NewsNow 源，`source_type=newsnow`，`url` 填 `https://<your-newsnow>/api/s?id=<source_id>`。如果更偏好 RSS，也可以用 RSSHub 等合规 RSS 源继续按 `source_type=rss` 接入。

## 后续接入建议

首版基线之上，分析链路会 best-effort 读取本地资讯池：

- 个股传统分析会优先读取 `symbol=<股票代码>` 的资讯，并补充同市场 `market` 级资讯；内容追加到既有 `news_context`，随 AnalysisContextPack 摘要和历史 `news_content` 保存。
- Agent 分析同样通过 `news_context` 注入本地资讯证据，避免 Agent 必须重新搜索才能看到已沉淀新闻。
- 大盘复盘会把同市场 `market` 级资讯合并到市场新闻列表，Prompt、结构化 payload 和报告 news 字段都能看到来源链接。
- 如果 `NEWS_INTEL_AUTO_FETCH_ENABLED=true`，上述入口会先 fail-open 自动刷新本地资讯池；刷新失败不会阻塞分析。
- 本次能力仅新增本地资讯消费路径，不改模型名、provider/base URL、默认模型策略、回退策略、`save_context_snapshot` 前清理逻辑或运行时配置语义；兼容现有部署配置，回滚方式为清退本地资讯接入入口或移除本地资讯源配置/数据。

后续 PR 可以继续完善 NewsNow HTTP provider、报告 evidence 展示和 Web 设置/报告查看入口。

## 兼容性与回滚说明（Issue #1707）

- 本功能不改动第三方 LLM provider 语义，不新增 provider/model/base URL/默认模型策略/运行时路由或配置迁移分支。
- 结构化检测提示中的模型/API 兼容风险在本次改动中不成立：`news_context` 注入链路仅复用现有 LLM 分析输入构造流程（`src/core/pipeline.py`、`src/market_analyzer.py`、`src/analyzer.py`），且不新增 `.env` 写入、保存前清理、清空/回填逻辑。
- 回滚方式：`revert` 本 PR；如需降级配置，仅需停用并移除本地资讯源配置（含 `sources` 表与 `intelligence_items` 存量）即可，不影响原有模型、provider 或其它历史分析链路。

## PR 描述可复用内容（Issue #1707）

- Refs: `#1707`
- 兼容性结论：本次仅新增本地资讯消费链路，不改模型名/provider/base URL/默认模型策略/回退策略/保存前清理逻辑/运行时配置迁移。`news_context` 与 `market_review_payload` 的扩展为 best-effort 追加，不影响既有契约与兼容性边界。
- 回滚方案：最小回滚路径为 `revert this PR`；如仅需降级接入，可在运行时停用并清理本地资讯源（`sources` 与 `intelligence_items`）。
