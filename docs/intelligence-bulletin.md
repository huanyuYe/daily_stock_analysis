# 市场与 AI 订阅简报

[English](intelligence-bulletin_EN.md) · [原有资讯池](intelligence-sources.md) · [研究看板](stock-research.md)

简报跟踪公开信息，服务个人研究。默认按北京时间每天 07:45、12:15、20:30 启动，周末照常。采集和中文提炼完成后送达。每期最多选 8 条，通常合并在一条 Telegram 消息内。没有新增就简短说明。全部来源失败时任务报错，避免把采集失败当成没有新闻。

正文先给标签与事件，再给待核验的事实，最后是原始时间和可点的来源。日期没有明确时刻时保留原日期并标注。示例使用虚构事件。

> **中国模型 · 模型发布**　示例厂商开放本地部署<br>
> 核验　对比同一负载的推理成本与商用许可<br>
> 12/24 15:00 · 厂商公告 · 一手

## 订阅

- `config/intelligence_subscriptions.json` 中的 `tags` 为“满足任一”条件，默认覆盖三地市场、中美模型、AI 前沿、产业应用、运营动态和加密市场。可只保留感兴趣的标签，也可填写自定义词。标签优先级按列表顺序轻微调整。`keywords` 将同义词归入主题，`exclude` 排除标题，`focus` 为各主题指定核验点。比如新增“液冷”并把“冷板”“浸没式”加入它的关键词。`limit` 为 1–9，`max_age_hours` 为 1–72，默认为 36 小时。
- `config/intelligence_sources.json` 配置市场披露、财经媒体、厂商、论文及模型库。仅对经核验的直接发布者配置 `primary`。监管、交易所和厂商原文优先，厂商自报仍需独立核验。模型库创建时间只代表建库。来源可达不代表当天有新文章，媒体所属栏目也不能证明某公司在当地上市。
- `config/intelligence_social.json` 配置厂商更新、服务状态、公开博客和运营活动。增加微博或 X 时，使用获准订阅的 HTTPS RSS/Atom 地址。示例为 `{"name":"厂商动态","kind":"weibo","author":"数字UID","url":"https://example.org/feed.xml","tags":["中国模型","运营动态"]}`。只接受链接中 UID 一致的微博原帖。X 用 `"kind":"x"`，作者为不含 @ 的账号名，链接必须带该用户的状态 ID。没有订阅地址的账号不会被监控。
- 个人配置请复制这三个文件到权限受限的目录，在服务环境文件中设置 `DSA_INTELLIGENCE_CONFIG_DIR` 指向副本。下一次采集自动读取变更，无需改代码。不要向仓库写入订阅凭据或个人名单。命令行 `--config` 可覆盖该目录。

`intelligence_sources.json` 中可为单个来源设置 `timeout_seconds`，取值为 1 到 20 的整数，默认 8 秒。OpenAI 新闻使用 20 秒，Anthropic 新闻和英伟达开发者博客使用 18 秒。各源超时单独报告，错误设置只影响该来源。社交快讯和原有资讯池继续使用各自的超时设置。

### 如何判断厂商更新

简报优先读取 [Kimi 研究](https://www.kimi.com/blog/)、[智谱产品更新](https://docs.bigmodel.cn/cn/update/new-releases)和 [MiniMax 研究](https://www.minimax.cn/blog)。智谱文档的 RSS 更新时间可能晚于事件，因此使用公告标题与原文锚点一致的日期，将同一天同一链接下的条目合并。Kimi 保留日期精度，MiniMax 按每篇文章的时间转为北京时间。Kimi Code 和 Claude Code 只收录对应 GitHub 仓库中带三段式版本号的发布标签，排除 canary、alpha 和 rc 等预发布版本。

仅有日期的同一公告在当天新增内容时可作为进展回复，单纯刷新订阅时间不会重复推送。`github_release` 类型的 `packages` 用包名映射到显示名称，空字符串代表不带包名的版本标签。标题采用对应仓库的标签和变更摘要。

产业落地还会跟踪微软 Foundry、Meta 机器学习和英伟达开发者博客。厂商案例可以帮助判断技术能否投入使用，商业规模仍需用订单或财报核实。

## 筛选与回链

单源故障隔离，结果中 `errors` 按源列出原因。可信级别、新鲜度、关键词、最新进展共同影响排序，同一来源至多 2 条、同一主题至多 3 条（明确额度公告除外）。最近 7 天按规范化链接、标题及内容版本去重。对于此前两天或当天发过的同一事件，检查来源时间、内容变化或高相似标题的新进展。使用 Telegram 原生回复跳回上一条消息。新旧来源不同则再附“前情”链接。相似性是启发式，跨语言转述可能漏连。对话已删除时仍允许发送新内容。

每小时第 07、22、37、52 分检查小型运营订阅，只为近 90 分钟的明确限额重置或福利发一次快讯。普通故障、预测和疑问句不触发。仅有来源确认，个人账户是否可用须另行核实。Codex 时间线数据来自 [codex-reset.com](https://codex-reset.com/) 的[公开接口](https://codex-reset.com/developers)，属于第三方转引。检查作者、原帖、确认状态和时间，保留转引及原帖链接。常规简报也可补收不足 24 小时的额度公告。

按北京时间 00–12、12–18、18–24 三个时段计算正式投递。常规简报、进展回复、快讯、未确认请求合计每时段至多 9 条消息。预留一条常规简报名额。超额的进展组留到下次重新评估。只在已收到私聊回执后确认，网络结果不明确时保留待核实状态，不自动重发。

## 运行与验收

```bash
python scripts/run_intelligence.py --preview
python scripts/run_intelligence.py --preview --analyze
python scripts/run_intelligence.py --preview --edition flash
python scripts/run_intelligence.py --test --analyze
python scripts/run_intelligence.py --status
python scripts/run_intelligence.py --send --analyze
python -m pytest -q tests/test_intelligence*.py
```

预览不写记录或发消息。`--test` 真发带测试标记的私聊，不写正式记录。`--status` 显示当前时段编号、已确认消息和待核实批次。`--send` 对同一期去重，正式环境使用 Linux 文件锁。所有发送使用原有 `DSA_SCHEDULED_REPORT_CHANNEL=telegram`、`TELEGRAM_BOT_TOKEN`、`TELEGRAM_CHAT_ID`，可带 `TELEGRAM_MESSAGE_THREAD_ID`。需将变量提供给进程。配置仅在服务端读取。

可选的 `--analyze` 复用已认证的 `GENERATION_BACKEND=codex_cli` 和 `CODEX_HOME`，仅把去链接的公开标题与短摘要发给现有模型服务。每轮至多一次，最多 120 秒，无工具或备用提供方。逐条校验原文摘录、编号、数字与版本。模型结果可能出错，请打开原文核对。未配置或校验失败的条目使用原标题和规则核验点。快讯不调用模型。

安装时将 `scripts/daily-stock-analysis-intelligence@.service` 的 `@DSA_ROOT@` 与 `@DSA_CONFIG@` 替换为应用及私有配置目录的绝对路径，后者需含 `scheduled-delivery.env`，可选 `intelligence.env` 仅放分析和订阅所需的设置。与两个同前缀的 timer 一起装入 systemd。默认不补发停机错过的时段。

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now daily-stock-analysis-intelligence-{digest,flash}.timer
systemctl list-timers 'daily-stock-analysis-intelligence*'
sudo journalctl -u daily-stock-analysis-intelligence@digest.service -n 15
sudo journalctl -u daily-stock-analysis-intelligence@flash.service -n 15
```

回滚时先执行 `sudo systemctl disable --now daily-stock-analysis-intelligence-{digest,flash}.timer`，等待正在执行的任务结束，恢复上一版代码和服务单元。保留 `data/intelligence` 下的独立 SQLite 回执。成功记录保留 30 天，未确认的记录需对照聊天人工核实，不要直接删除后重发。停用本模块不影响行情、持仓、交易、股票推送历史或研究看板定时器。

## 代码边界

`src/intelligence/http.py` 和 `feeds.py` 由旧资讯 API 及新模块共用。每次连接校验公网地址，逐跳处理重定向，绑定实际连接地址并保留原域名的 TLS 校验，不改进程 DNS。`sources`、`social` 输出带时区的 Article 和 SourceResult。排序、可选文字提炼、HTML 排版和历史回执分别位于 `ranking`、`analysis`、`messages` 和 `ledger`。`bulletin.compose` 能使用离线样本和注入的编辑器。`scripts/run_intelligence.py` 负责组装及锁。定时渠道由 `src/scheduled_telegram.py` 提供。研究快照解析与原子文件写入独立，预览无需导入行情或 QQ 命令行入口。

方案参考 [TrendRadar](https://github.com/sansan0/TrendRadar) 的标签聚合、[RSS to Telegram Bot](https://github.com/Rongronggg9/RSS-to-Telegram-Bot) 的富文本呈现及 [TradingAgents](https://github.com/TauricResearch/TradingAgents) 的新闻与研究分工。未引入这些项目作为运行依赖。私聊跳转采用 [Telegram ReplyParameters](https://core.telegram.org/bots/api#replyparameters)。
