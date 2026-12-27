# 股票研究看板

[English](stock-research_EN.md)

看板回答三个问题。历史建议发出后价格怎么走？哪条技术规则在不同期限有效？把闲置资金分配给新候选的模拟结果，能否超过随机抽选和市场 ETF？先看各市场数据截止日、有效样本和缺口，再比较收益、回撤与闲置比例。

研究任务只读报告、决策库和持仓代码，独立写入研究缓存和单页 HTML。它不会下单、发送通知、修改正式观察列表或开设 HTTP 端口。页面包含私有标的和历史决策，请通过 SSH 取回并在本机打开。

## 运行与刷新

在项目根目录激活已安装依赖的 Python 环境，沿用 DSA 的 `.env`，检查 `STOCK_LIST` 和 `DATABASE_PATH`。首次联网运行，随后可以复用缓存预览。

```bash
python scripts/run_stock_research.py
python scripts/run_stock_research.py --offline --output reports/research/preview.html
```

| 参数 | 默认值及用途 |
| --- | --- |
| `--reports`、`--database` | `reports/` 和 DSA 配置的 SQLite 文件 |
| `--catalog` | [固定候选目录](../config/research_assets.csv)，包含股票、ETF 和场内基金 |
| `--cache`、`--output` | 分别为 `data/research/` 和 `data/research/index.html`。独立实验应同时指定两个路径 |
| `--sample` | 每日额外抽取的 A 股候选上限，默认 64，范围 1–256 |
| `--cost-bps` | 单边成本，默认 10，范围 0–100。10 个基点等于 0.10 个百分点 |
| `--offline` | 读取缓存行情、候选池、持仓代码和现有报告、数据库。仍按当前交易日历检查时效，不登记新抽选 |

首次安装前先将服务模板的 `@DSA_ROOT@` 替换为实际绝对部署路径，并确认该目录下虚拟环境为 `venv`。服务沿用主机上的 DSA 环境配置，文件仅当前用户可读。长桥历史接口达到标的数上限时会尝试同源近期日线，仅返回请求区间内的数据。

```bash
sed "s|@DSA_ROOT@|$PWD|g" scripts/daily-stock-analysis-research.service | sudo tee /etc/systemd/system/daily-stock-analysis-research.service >/dev/null
sudo install -m 0644 scripts/daily-stock-analysis-research.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now daily-stock-analysis-research.timer
```

配置了 systemd 的 Lighthouse 每周一至周六北京时间 06:35、18:30 触发。以下命令在服务器上查看计划、手动生成并检查日志。

```bash
systemctl list-timers daily-stock-analysis-research.timer
sudo systemctl start daily-stock-analysis-research.service
journalctl -u daily-stock-analysis-research.service -n 30 --no-pager
```

本地替换 SSH 别名和服务器上的绝对路径，下载最后一次成功生成的页面。默认保存到 `reports/research/index.html`，可用 `--output` 改写目标路径，省略 `--open` 可仅下载。

```bash
python scripts/sync_stock_research.py --host ALIAS --remote-file /path/to/data/research/index.html --open
```

已配快捷方式的 Mac 可双击本机的 `reports/research/刷新研究看板.command`。浏览器刷新只会重读本地文件。若页面未更新，请检查生成时间、日志和各市场截止日。没有任何观察标的更新至应有交易日时，任务保留旧页面。停止定时刷新可执行 `sudo systemctl disable --now daily-stock-analysis-research.timer`。

## 将研究曲线发到 Telegram 私聊

生成与发送相互独立。发送脚本只读取已发布页面中的 JSON，不执行页面脚本、不拉取行情、不调用模型。图中按相同纵轴展示三地的分层选股和同仓位随机组合，缺失窗口断线。图注包含候选代码、历史动作统计、行情和信号截止日。原始持仓、完整报告及交易明细不会上传。

安装项目依赖中的 Pillow，并确保系统可找到文泉驿正黑或思源黑体和 DejaVu Sans。macOS 可使用冬青黑体与 Arial。预览不需要机器人凭据。发送时，进程应继承原定时报告环境中的 `DSA_SCHEDULED_REPORT_CHANNEL=telegram`、`TELEGRAM_BOT_TOKEN`、正整数私聊 `TELEGRAM_CHAT_ID` 及可选的 `TELEGRAM_MESSAGE_THREAD_ID`。请勿将密钥放入命令参数。

```bash
python scripts/push_stock_research.py --snapshot reports/research/index.html --preview reports/research/telegram-preview.png
python scripts/push_stock_research.py --test
python scripts/push_stock_research.py --send
```

三条命令分别为本地预览、真实发送一条带测试标识的图片、正式发送。后两条默认读取服务器的 `data/research/index.html`，仅在三个截止日都吻合最近已收盘交易日时发送。三种模式互斥，均不改个股推送历史。每次执行 `--test` 都会向已配置的私聊发一条消息，不占用正式发送名额。

正式模式将回执保存在页面同级的 `telegram/` 下，按私聊、话题和三地截止日去重。网络超时或回执异常时保留 `sending`，禁止自动重试。先核对会话和回执，再决定是否处理未确认的记录。若需自动化，可在定时任务生成成功后单独执行 `--send`，让发送进程读取原定时推送环境文件。默认任务不发消息。

Telegram 的 [sendPhoto](https://core.telegram.org/bots/api#sendphoto) 可将本地 PNG 和短图注作为一条消息上传。[媒体组](https://core.telegram.org/bots/api#sendmediagroup) 适用于多图，[Mini App](https://core.telegram.org/bots/api#webappinfo) 需要 HTTPS 页面。这里使用单图，保留 SSH 下载的交互看板，无需开放端口或提供公共图片链接。

## 数据和候选范围

- 观察列表取自 `STOCK_LIST`，补充富途只读港美股持仓代码，连接失败时尝试上次缓存。历史信号可单独回放。缓存目录下的 `exclude.txt` 用空白分隔待排除的代码，显式观察标的优先。用 `watch-sectors.json` 覆盖观察标的分组，例如 `{"600036":"金融"}`。行业标签用于研究分组，部分来自主题映射。
- 固定目录字段为 `market,code,name,sector,kind`。保留 A 股、港股、美股基准 `510300`、`HK02800`、`SPY`。三地按交易所当地最近完整交易日分别计算，港美股新候选来自固定目录。
- A 股另用 `TUSHARE_TOKEN` 读取当日 `daily` 和 `stock_basic`。基础信息不可用时采用 Baostock 上市资料与截至该日、未满 7 天的行业数据。当日快照缺失时只用固定候选。动态池要求沪深股票上市满 180 个自然日、行业可用、收盘价为正、名称不含 ST 或“退”、`amount ≥ 100000`（接口原始单位）。按行业轮转，行业内按成交额平方根加权、不放回抽取。
- 非观察的 A 股股票日线走 Baostock 批量查询。其他标的默认用腾讯行情。可将 `DSA_LONGBRIDGE_CLI` 设为已授权长桥 CLI 的绝对路径。若服务以 root 运行，还须用 `DSA_LONGBRIDGE_CLI_USER` 指定已登录的非 root 用户。单个代码保留同源序列，记录前复权或原始价口径。跨日口径不一致时，事件超额收益留空。

- 观察标的的长桥日线若有价格矛盾，只有在原序列交易日连续、成交量为正、腾讯整段行情通过校验且每个交易日的收盘价与原序列一致时，才整段切换到腾讯，并使用腾讯实际返回的复权口径。未能核验时保留缺口。均线需连续足额的有效日线。

## 读懂结果

**信号活跃度。** 观察名单按各市场最近 20 个完整交易日统计，同一天多轮信号只计一天。有报告的交易日、主动动作日和买入或加仓日分别计数。仅对覆盖满 20 天的标的判断持续无动作，缺少记录不视为观望。实际成交与账户现金利用率不在此统计范围。

**已发布的动作。** 优先使用 `reports/{cn,hk,us}/{premarket,intraday,postmarket}/report_YYYYMMDD.md`，按市场、交易所当地日期和阶段取最新可见整份归档，以文件修改时间近似发布时间。备份时保留该时间。缺少阶段报告时使用 SQLite 的 `decision_signals` 中 CLI 分析记录。归档动作、评分与该标的当时的记录匹配，才补入期限、策略和参考价。

| 信号 | 评估窗口 |
| --- | --- |
| 日内 | 开盘前发布用当日开盘到收盘。盘中发布用落在当日未复权高低区间内的归档参考价到原始收盘价，不计算 ETF 超额。参考价没有成交保证 |
| 1、3、5、10 日 | 从发布时间之后首次开盘到第 N 个交易日收盘。盘前发布可用当日开盘 |
| 不可评估 | `pending` 未到期，`missing` 缺价或参考价无效，`late` 日内发布已收盘，`closed` 休市，`unsupported` 期限缺失或不支持。缺口不顺延，不按零收益计入 |

价格涨跌为期末价相对起点的百分比。买入、加仓效果为涨跌减单边成本。卖出、减仓效果为涨跌取反减单边成本，衡量相对继续持有的避损。例如减仓后下跌 3%，按默认成本估算避损为 2.90 个百分点。观望、持有等不计交易效果。动作超额为标的涨跌减同期 ETF 涨跌，保留标的方向。

**技术规则。** 收盘确认 MA5/10 放量金叉、MA10/20 金叉、放量突破前 20 日最高价、MA10 缩量回踩、MACD 金叉、RSI12 上穿 30、20 日相对基准强度转正。放量和缩量分别指当日量至少为此前 5 日均量的 1.5 倍、至多为 0.7 倍。按下一开盘到第 1、3、5、10、20 个交易日收盘统计。净收益扣双边成本，规则超额再减同期 ETF 毛收益。胜率按净收益为正计算，另看超额的有效配对数。仅当前观察列表和固定目录计入历史汇总，动态池只看当期触发。

**分层抽选。** 每市场最多四席，每类一席，空缺保留。候选须有连续 61 个交易日行情，最近 20 日日收益标准差大于零且不超过 8%，60 日内单日绝对涨跌不超过 35%。近 20 日收盘价乘成交量的中位数门槛为 A 股股票 1,000 万、港美股股票 500 万、基金及 ETF 100 万，按行情源单位计算。日期、市场、类别和代码决定可复现的随机数 `U`，每类选 `−ln(U) / 权重` 最小的合格候选，不重复抽取。

| 类别 | 选择依据 |
| --- | --- |
| 同业对照 | 已观察行业内的其他股票，侧重已有覆盖较多、波动较低的候选 |
| 低相关 | 未覆盖行业，与本市场至少三只观察标的等权日收益比较，60 日相关系数 ≤ 0.30、β ≤ 0.50。实际仓位权重可能不同，低相关不保证对冲 |
| 基金观察 | ETF 或场内基金，优先较少覆盖的类别 |
| 跨行业探索 | 尚未覆盖行业的股票，结合 20 日动量和波动加权 |

**历史对照与前向验证。** 历史轮换只在当前固定目录中重建每期候选，当前观察列表提供分组和相关性参照。每五个交易日换仓，四席各占 25%，空席留现金。等概率组在同池抽取 32 次后使用平均权重，同仓位随机组将该组每期权重等比缩放到与分层策略相同的投入比例，基准组满仓持有 ETF。四组均从下一开盘持有至第五日收盘，对已投资部分扣双边成本。任一组合缺价就跳过整组窗口。仅配对完整的窗口复利，以每日收盘估算最大回撤。各市场的首次有效信号日期保存在 `rotation/`，历史窗口滚动时按原日期保持五日节奏，已移出窗口的收益不再计入。

每个市场当日首次非空联网抽选保存至 `draws/{market}-{day}.json`。同日重跑沿用记录，失效候选不补抽。前向验证从首次记录时间之后的首次开盘算到第五个交易日收盘，净收益扣双边成本。请保留这些记录，核对实际抽选能否延续历史表现。

发布失败时撤回本轮新增记录。落选的旧样本按实际到期交易日检查缓存，补齐后停止额外抓取。首次得到完整窗口后将原始结果保存在 `settled/`，不随历史行情过期而丢失，展示时按当前费用重算净收益。建议备份整个研究目录。主动排除优先于富途补充持仓，`STOCK_LIST` 显式配置仍然优先。

## 局限与迭代

固定目录和当前观察列表存在幸存者与成分选择偏差，事件窗口可能重叠，样本量不能当作独立试验次数。注意混合复权口径、缺失窗口和小样本。模拟未逐笔还原涨跌停、停牌成交、滑点、税费或汇率，无法据此推定实盘收益。

1. 保存逐日成分、退市和公司行动数据，按当时可见范围重建候选。参考 [QuantConnect 动态股票池](https://www.quantconnect.com/docs/v2/writing-algorithms/universes/key-concepts)。
2. 固定版本和成本，在后续未参与调参的时间段滚动验证。参考 [Qlib 研究流程](https://github.com/microsoft/qlib) 和 [NumPy 无放回抽样](https://numpy.org/doc/stable/reference/random/generated/numpy.random.Generator.choice.html) 检验随机对照分布。
3. 用 [vectorbt 组合模拟](https://vectorbt.dev/api/portfolio/base/) 和 [Backtesting.py 撮合时点](https://kernc.github.io/backtesting.py/doc/backtesting/backtesting.html) 交叉检查成本敏感性和可成交性。这些项目仅供方法参考，无需额外安装。
