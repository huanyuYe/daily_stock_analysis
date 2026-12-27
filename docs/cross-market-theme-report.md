# 跨市场主线跟踪报告

该报告独立于逐股盘前、盘中、盘后报告，用于把“美股已发生的产业催化”与“A 股、港股关注标的当天是否真正响应”拆成两次可审计观察。它不覆盖个股估值、持仓成本、买卖点、止损或逐股最终动作，因此“主线强化”与某只股票“观望/减仓”可以同时成立，不构成观点冲突。

消息先给出整体判断，再展示最多四条重点主线。每条主线保留判断依据、至多一条催化线索和关注标的反馈。完整主题、全部代理行情、资讯、SEC/HKEX 检查、来源状态和未映射标的仍保存在同日 JSON 快照中，下午验证继续读取完整快照。

## 两轮报告

| 北京时间 | 报告 | 必需输入 | 输出目的 |
| --- | --- | --- | --- |
| A 股或港股开市日 09:25 | 美股收盘映射 | 新鲜美股盘后报告、美国代理行情，A/HK 盘前报告为补充 | 提出当天待验证的产业主线假设，并映射到当前关注池 |
| A 股开市日 16:50，或仅港股开市日待港股盘后任务成功结束 | A/HK 收盘验证 | 同日上午 JSON 快照，以及至少一份新鲜 A 股或港股盘后报告 | 用 A/HK 实际收盘涨跌、逐股观点、日内资讯和港股官方披露确认或证伪上午假设 |

16:50 的收盘验证至少需要一份当天收盘后的 A 股或港股报告。港股个股盘后任务在 17:00 启动，正常情况下主线验证先读取已就绪的 A 股报告，再独立核验港股收盘行情。尚未生成的港股个股意见留空，港股个股报告稍后单独推送。

仅港股开市时，16:50 记录 `awaiting_hk_postmarket` 并退出。港股盘后服务成功结束并释放锁后，systemd 的 `OnSuccess` 触发 `@hk-close`，沿用同一个 `close/` 目录和验证逻辑。港股任务失败时不会触发补发。A 股开市日即使港股任务稍后成功，`@hk-close` 也直接跳过。半日市按交易所实际收盘时间判定，港股盘后任务仍在 17:00 启动。两地共同休市时两轮均跳过。交易日历不可用时以退出码 2 阻断，不用周一至周五推测交易日。

主线任务使用 `flock -w 1200` 获取 `/run/lock/daily-stock-analysis-qqbot-active.lock`，最多等候 20 分钟。报告自身继续记录 1200 秒交付 SLO，数据字段不会为满足 SLO 被裁剪。

## 数据与判定边界

- 交易日由项目统一日历判定。当 `exchange-calendars` 中的上交所日历只覆盖至 2026 年底时，项目按[上证函〔2026〕4229号](https://www.sse.com.cn/disclosure/announcement/general/c/c_20261223_10841920.shtml)补齐 2027 年 18 个工作日休市日，周末调休仍然休市。依赖原生支持 2027 年后优先使用原生日历。
- 美股代理和 A/HK 标的通过 `DataFetcherManager` 获取行情，遵守现有数据源顺序与 `AGGR_STOCK_LEGACY_FALLBACK`。优先读取同一来源相邻两个已完成交易日的日线，使用当日涨跌幅，缺失时按两日收盘价计算。交易日缺失、重复、收盘价无效或质量检查失败时，才尝试同一交易日的盘后快照。
- JSON 中日线记录 `session_date`、`previous_session_date` 及来源，`freshness_basis.reference` 为 `completed_daily_bar`，不会用抓取时间充当行情时间。快照保留源时间、抓取时间和通用 TTL 字段 `provider_is_stale`。统计以 `fresh_for_report_purpose` 为准，缺少源时间、尚未收盘、错日、超龄或未来的快照均不计入。用 `purpose_fresh_count` 查看可用数，`verified_timestamp_count` 仅统计有已核实时间戳的快照。
- A 股和港股盘后阶段同时读取现有大盘复盘中的行业/概念 Top/Bottom 榜单。榜单命中与关注标的同向时作为板块扩散证据；两者反向时最终验证降为“分化”，不会用少数个股替代行业结论。
- 事件证据来自现有本地精选 RSS / NewsNow 资讯池，按主题关键词匹配，并保留原始链接、来源及 `published_at` 或 `fetched_at` 时间口径。未命中不等同于“没有事件”。
- 每条主线指定至少一个 SEC 官方发行人检查标的；映射到港股关注池的发行人同时查询公共 HKEXnews。官方接口失败会明确标为 `failed`，并禁止该主题显示“证据完整”，不会以新闻聚合源替代官方检查。
- 上午只有代理覆盖率至少三分之二时才判断方向。代理均值至少 `+1%` 且至少三分之二上涨为“强化”；均值至多 `-1%` 且至少三分之二下跌为“走弱”；均值绝对值小于 `0.5%` 为“无明显方向”，其他情况为“分化”。
- 下午 A/HK 仅验证当日已经收盘的市场。休市标的保留在分母中，行情标记为 `no_completed_session`。覆盖不足 60% 或上午无法判断方向时，该主题不进入重点主线。均值绝对值至少 `0.5%` 且至少 60% 的标的同向时，顺着上午假设记为“已验证”或“下行已验证”，反向记为“已证伪”。其余记为“分化 / 待观察”。
- 美股盘后报告一般要求 18 小时内，周一放宽至 72 小时。遇交易所休市，窗口至少覆盖上次收盘后的间隔，每个休市自然日加 24 小时。即使在窗口内，报告生成时间也必须对应美股最近一次已完成交易日。上午资讯窗口仍按原配置，周一至少 72 小时。

## 消息排版

- 09:25：整体判断 → 最多四条重点主线 → 今日观察 → 一行数据提示；优先保留强化和走弱方向。
- 16:50：整体判断 → 最多四条验证结果 → 次日关注 → 一行数据提示；优先保留已验证、下行已验证和已证伪方向。
- 单条主线最多展示一条精选资讯，不展示全部代理代码、来源路径、刷新计数、官方接口状态或判定规则。
- 当行情或官方证据不完整时，正文只给出简短降级提示；详细失败状态仍写入 JSON，方向判断继续遵守原有覆盖率门槛。

## 当前主题目录

默认目录 [`config/cross_market_themes.json`](../config/cross_market_themes.json) 覆盖光通信/CPO、存储芯片/高阶封装、半导体设备与材料、处理器/AI 芯片、晶圆制造、PCB/电子互连、AI 云与应用、算力基础设施/液冷散热、电力/核能/电网、锂资源/电池储能、工业自动化/工程机械。目录只定义业务关联，不新增持仓、关注标的或 Aggr 订阅。每个主题只在至少一个目标标的入选时读取相关代理。

每条配置包含：

- `keywords`：精选资讯匹配词；
- `board_keywords`：现有行业/概念榜单与主线之间的可审计映射词；未配置时沿用 `keywords`；
- `us_proxies`：美股已完成交易时段的产业观察代理，不是推荐买入列表；
- `official_symbols`：需要执行 SEC 官方检查的代表发行人；
- `target_symbols`：与该主线相关、且只有进入“Futu 持仓 + STOCK_LIST”并集后才会出现在报告中的 A/HK 标的。

需要调整关注行业时，复制该 JSON 后设置 `CROSS_MARKET_THEME_CONFIG_PATH`。目录版本和必填字段会在运行前校验，非法配置会直接失败而不是退回不可见默认值。

可选参数：

```dotenv
CROSS_MARKET_THEME_CONFIG_PATH=
CROSS_MARKET_THEME_NEWS_WINDOW_HOURS=36
CROSS_MARKET_THEME_PROXY_REQUEST_INTERVAL_SEC=0.25
CROSS_MARKET_THEME_MAX_NEWS_PER_THEME=2
```

## 手动验证与产物

先使用不推送模式验证数据与报告结构：

```bash
python scripts/run_cross_market_theme_report.py --phase morning --no-push
python scripts/run_cross_market_theme_report.py --phase close --no-push
# 仅港股开市日，待港股盘后报告就绪后使用
python scripts/run_cross_market_theme_report.py --phase hk-close --no-push
```

上午产物保存为：

```text
reports/cross_market_theme/morning/theme_YYYYMMDD.md
reports/cross_market_theme/morning/theme_YYYYMMDD.json
```

下午产物保存在对应的 `close/` 目录。JSON 是下午验证使用的证据快照，Markdown 是定时报告的消息正文。投递服务按 `DSA_SCHEDULED_REPORT_CHANNEL` 选择 QQ、Telegram 或仅归档。没有目录目标等不适用场景仍返回 `success=true, skipped=true, operational_status=skipped_not_applicable`。上午缺少新鲜美股盘后报告、下午缺少同日上午快照，或下午两地盘后报告均不可用属于必需依赖缺失：脚本返回 `success=false, skipped=true, operational_status=blocked_missing_dependency`、退出码 2 且不推送，使 systemd 明确显示失败而不是绿色跳过。

每轮发送前在对应目录独占创建 `delivery_YYYYMMDD.json`，状态为 `sending`。收到成功回执后更新为 `delivered`，同一日同一阶段再次触发时跳过，不改写已经推送的快照。发送结果未确认时保留 `sending` 并阻止重试，先核对目标渠道的实际收件情况。`--no-push` 和关闭通知均不占用正式回执。若要重新检查已发送的报告，请为早晚两轮指定相同的独立 `--output-root` 并加 `--no-push`。

## systemd 安装

港股补充触发依赖 [systemd 249 及以上版本的 OnSuccess](https://www.freedesktop.org/software/systemd/man/latest/systemd.unit.html#OnSuccess=) 和已启用的港股盘后 timer。仅为 `hk-postmarket` 实例安装以下 drop-in，保留原有通道配置。

```bash
sudo install -m 0644 scripts/daily-stock-analysis-cross-market-theme@.service /etc/systemd/system/
sudo install -m 0644 scripts/daily-stock-analysis-cross-market-theme-morning.timer /etc/systemd/system/
sudo install -m 0644 scripts/daily-stock-analysis-cross-market-theme-close.timer /etc/systemd/system/
hook=daily-stock-analysis-qqbot-market@hk-postmarket.service.d/95-hk-close-validation.conf
sudo install -D -m 0644 "scripts/$hook" "/etc/systemd/system/$hook"
sudo systemctl daemon-reload
sudo systemctl enable --now \
  daily-stock-analysis-cross-market-theme-morning.timer \
  daily-stock-analysis-cross-market-theme-close.timer
```

部署后检查：

```bash
systemctl list-timers --all 'daily-stock-analysis-cross-market-theme-*'
systemctl show daily-stock-analysis-qqbot-market@hk-postmarket.service -p OnSuccess -p DropInPaths
systemctl status daily-stock-analysis-cross-market-theme@morning.service
journalctl -u daily-stock-analysis-cross-market-theme@morning.service -n 100 --no-pager
journalctl -u daily-stock-analysis-cross-market-theme@hk-close.service -n 50 --no-pager
```

仅撤销港股补充触发时移除上述 drop-in 并重新加载配置。完全停用主线报告还要禁用两个 timer，现有逐股报告、历史报告和关注池不受影响。

```bash
sudo rm -f /etc/systemd/system/daily-stock-analysis-qqbot-market@hk-postmarket.service.d/95-hk-close-validation.conf
sudo systemctl daemon-reload
sudo systemctl disable --now \
  daily-stock-analysis-cross-market-theme-morning.timer \
  daily-stock-analysis-cross-market-theme-close.timer
```
