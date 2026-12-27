# Stock research dashboard

[中文](stock-research.md)

Use the dashboard to review published calls, compare technical triggers across holding periods, and test how allocating spare cash to new candidates would have compared with random selection and a market ETF. Check each market's last complete session, sample size and gaps before comparing returns, drawdowns and idle cash.

The job reads reports, decisions and holding symbols. It writes a separate cache and a self-contained HTML file. It sends no notifications or orders, leaves the production watchlist unchanged and opens no HTTP port. The page contains private symbols and decisions. Retrieve it over SSH and open it locally.

## Run and refresh

From the project root, activate the Python environment with the project dependencies installed. Check `STOCK_LIST` and `DATABASE_PATH` in the existing DSA configuration. Start online to populate the cache. Subsequent previews can run offline.

```bash
python scripts/run_stock_research.py
python scripts/run_stock_research.py --offline --output reports/research/preview.html
```

| Option | Default and purpose |
| --- | --- |
| `--reports`, `--database` | `reports/` and the configured DSA SQLite file |
| `--catalog` | [Fixed catalog](../config/research_assets.csv) of stocks, ETFs and listed funds |
| `--cache`, `--output` | `data/research/` and `data/research/index.html` respectively. Set both paths to isolate an experiment |
| `--sample` | Maximum daily additions to the mainland China candidate pool, 64 by default, range 1–256 |
| `--cost-bps` | Cost per side, 10 by default, range 0–100. Ten basis points equal 0.10 percentage points |
| `--offline` | Read cached prices, membership and holding symbols plus existing reports and database. Current session checks still apply. No new draws are recorded |

For initial installation, substitute the absolute deployment path for `@DSA_ROOT@` in the service template. Use a `venv` directory under the deployment root. The service uses the local DSA environment and writes owner-only files. On the Longbridge history symbol cap, the adapter tries recent daily bars from the same source and retains only the requested range.

```bash
sed "s|@DSA_ROOT@|$PWD|g" scripts/daily-stock-analysis-research.service | sudo tee /etc/systemd/system/daily-stock-analysis-research.service >/dev/null
sudo install -m 0644 scripts/daily-stock-analysis-research.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now daily-stock-analysis-research.timer
```

On Lighthouse with the systemd timer enabled, the job runs at 06:35 and 18:30 Asia/Shanghai, Monday through Saturday. Run these commands on the server to inspect the schedule, generate on demand and check the log.

```bash
systemctl list-timers daily-stock-analysis-research.timer
sudo systemctl start daily-stock-analysis-research.service
journalctl -u daily-stock-analysis-research.service -n 30 --no-pager
```

On your local machine, substitute your SSH alias and the absolute remote path. The command downloads the last successful page to `reports/research/index.html`. Use `--output` to select a different destination. Omit `--open` to download only.

```bash
python scripts/sync_stock_research.py --host ALIAS --remote-file /path/to/data/research/index.html --open
```

On a Mac with the private shortcut installed, double-click `reports/research/刷新研究看板.command`. A browser reload only rereads the local copy. If the page looks stale, check the generation time, logs and market cutoffs. The job retains the previous page when no watched symbol is current. To stop scheduled refreshes, run `sudo systemctl disable --now daily-stock-analysis-research.timer`.

## Send the research chart to Telegram

The sender reads JSON from a published snapshot without executing its scripts, updating prices or calling a model. Three plots compare the strategy to a random portfolio with the same cash exposure on a shared vertical scale. Gaps break the lines. The caption includes candidate symbols, aggregate historical actions and data cutoffs. The original dashboard, holdings and individual decisions stay on the host.

Install the Pillow dependency and WenQuanYi Zen Hei or Noto Sans CJK with DejaVu Sans. macOS can use Hiragino Sans GB and Arial. Previewing needs no credentials. For delivery, inherit the scheduled sender's `DSA_SCHEDULED_REPORT_CHANNEL=telegram`, `TELEGRAM_BOT_TOKEN`, positive private `TELEGRAM_CHAT_ID` and optional `TELEGRAM_MESSAGE_THREAD_ID` in the process environment. Keep secrets out of command arguments.

```bash
python scripts/push_stock_research.py --snapshot reports/research/index.html --preview reports/research/telegram-preview.png
python scripts/push_stock_research.py --test
python scripts/push_stock_research.py --send
```

Choose one mode. Preview generates a local PNG. Each test sends one labelled photo without consuming a formal receipt. Both transmission modes default to `data/research/index.html` and require all three latest completed session dates. Neither updates stock notification history.

Formal delivery stores receipts in `telegram/` beside the snapshot, scoped to the private chat, topic and three session dates. A timeout or ambiguous receipt leaves a pending `sending` record that blocks retries. Verify the chat and receipt before intervening. For optional automation, invoke `--send` separately after a successful dashboard refresh with the existing scheduled sender environment. The refresh job sends nothing by default.

Telegram [sendPhoto](https://core.telegram.org/bots/api#sendphoto) accepts a local PNG and a short caption. [Media groups](https://core.telegram.org/bots/api#sendmediagroup) accommodate several images. A [Mini App](https://core.telegram.org/bots/api#webappinfo) needs an HTTPS page. This single upload keeps the interactive page accessible over SSH without a public image URL or additional listening port.

## Data and coverage

- The watchlist includes `STOCK_LIST` plus read-only Hong Kong and US holdings from Futu. A failed lookup can reuse cached symbols. Historical calls are tracked separately. In the cache directory, list excluded codes separated by whitespace in `exclude.txt`. Explicit watches take precedence. Override watch groups in `watch-sectors.json`, for example `{"600036":"金融"}`. Some group names come from theme mappings.
- The fixed catalog uses `market,code,name,sector,kind`. Keep the mainland, Hong Kong and US benchmarks `510300`, `HK02800` and `SPY`. Each exchange has its own last completed session. Hong Kong and US candidates come from this catalog.
- Mainland discovery also queries Tushare `daily` and `stock_basic` using `TUSHARE_TOKEN`. If basic data is unavailable, it uses Baostock listing data and the most recent industry snapshot at or before the cutoff, less than seven days old. Without a matching daily snapshot, only fixed candidates remain. Dynamic candidates must be Shanghai or Shenzhen stocks listed for at least 180 calendar days with a known industry, positive close, no ST or 退 in the name and `amount ≥ 100000` in API units. The sampler rotates through industries and draws without replacement within each industry, weighted by the square root of turnover.
- Unwatched mainland stocks use bulk Baostock daily bars. Other symbols default to Tencent. To use Longbridge, set `DSA_LONGBRIDGE_CLI` to the absolute path of the authenticated CLI. Services running as root must also set `DSA_LONGBRIDGE_CLI_USER` to the authenticated non-root user. Each series uses a single source and records its adjusted or unadjusted basis. Multi-session event excess is omitted for incompatible price bases.

- If Longbridge returns inconsistent watchlist prices, the dashboard can replace the entire series with Tencent data. The original sessions must be consecutive with positive volume. The replacement must pass validation and match every closing price on the same dates. It retains the price basis returned by Tencent. Otherwise, the dashboard preserves the gaps. Moving averages require consecutive valid sessions.

## Interpret the results

**Signal activity.** Each market uses its last 20 completed sessions. The dashboard counts distinct days with records, active actions, and buy or add signals. Only fully covered instruments qualify for the inactivity filter. Missing reports do not count as neutral calls. This measures recommendations, not fills or cash balances.

**Published calls.** The latest visible phase report in `reports/{cn,hk,us}/{premarket,intraday,postmarket}/report_YYYYMMDD.md` takes precedence for each market, exchange-local date and phase. Its modification time approximates publication time. Preserve timestamps when backing up. Missing phases use CLI analysis rows from SQLite `decision_signals`. A report can inherit horizon, strategy and reference price only from a matching action and score for that instrument available at publication.

| Signal | Evaluation window |
| --- | --- |
| Intraday | Before the open, use the same session's open to close. During the session, use the archived reference quote within the unadjusted daily range through the unadjusted close. This quote has no guaranteed fill or paired ETF excess |
| 1, 3, 5 or 10 sessions | First open strictly after publication through the Nth session close. A premarket call can use that day's open |
| Unscored | `pending` awaits maturity, `missing` lacks data or a valid quote, `late` arrived after the intraday window, `closed` falls on a non-session and `unsupported` lacks a supported horizon. Gaps are never shifted forward or counted as zero returns |

Raw return is the percentage price change. Buy and add effects deduct one side of cost. Sell and reduce effects negate the change and deduct one side of cost to measure the loss avoided relative to holding. For example, a 3% decline following a reduce call implies 2.90 percentage points of avoided loss at the default cost. Passive calls such as watch and hold have no trade effect. Event excess is the instrument's raw return minus the ETF's return over the same window, regardless of direction.

**Technical rules.** The seven close-based triggers are a high-volume MA5/10 bullish cross, MA10/20 bullish cross, high-volume break above the previous 20-session high, low-volume MA10 pullback, bullish MACD cross, RSI12 crossing above 30 and 20-session relative strength against the benchmark turning positive. Heavy and light volume mean at least 1.5 or at most 0.7 times the prior five-session average. Measure from the next open to the 1st, 3rd, 5th, 10th and 20th session closes. Net returns deduct both sides. Rule excess subtracts the gross ETF return from net returns. The win rate counts positive net returns. Check the separate matched count for excess. Only current watches and the fixed catalog contribute historical statistics. Rotating candidates show current triggers only.

**Stratified discovery.** Each market has up to four slots, one per category. Empty slots remain vacant. Candidates need 61 consecutive sessions, a positive 20-session daily standard deviation no higher than 8%, and no absolute daily change above 35% over 60 returns. The 20-session median of close times volume must reach 10 million for mainland stocks, 5 million for Hong Kong and US stocks, or 1 million for funds and ETFs, in provider units. Date, market, category and code determine a reproducible random value `U`. Each category takes the eligible candidate with the smallest `−ln(U) / weight` without replacement.

| Category | Selection criteria |
| --- | --- |
| Industry peer | Stocks from represented groups, favoring greater existing coverage and lower volatility |
| Low correlation | Unrepresented group, 60-session correlation ≤ 0.30 and beta ≤ 0.50 against equal-weight returns of at least three local watches. Actual portfolio weights may differ. Low correlation cannot guarantee a hedge |
| Fund | ETFs and listed funds, favoring less represented groups |
| New industry | Stocks from uncovered industries weighted by 20-session momentum and volatility |

**Historical controls and forward tracking.** Historical rotation reconstructs eligibility within today's fixed catalog. Today's watches provide sector and correlation references. Every five sessions the strategy allocates 25% to each slot and keeps empty slots in cash. Compare it with the average weights of 32 uniform random draws, those weights rescaled each period to match the strategy's invested share, and a fully invested market ETF. All four hold from the next open through the fifth close, charging both sides on invested capital. Missing prices in any arm remove the entire paired window. Only complete paired windows compound. Maximum drawdown uses daily closes. The first valid signal date for each market in `rotation/` keeps the five-session cadence when the historical window rolls. Expired windows drop out of the compounded result.

The first nonempty online draw for each market and day is saved in `draws/{market}-{day}.json`. Repeated runs reuse it without replacing ineligible picks. Forward tracking starts at the first open after recording and ends at the fifth session close. Net returns deduct both sides. Keep these records to check whether observed results hold up outside the historical simulation.

Failed publication rolls back new records. Retired candidates are followed until their final evaluation session. The first complete gross result in `settled/` survives price history expiration. Net returns use the current cost assumption. Back up the entire research directory. Exclusions override supplemental Futu holdings. Explicit `STOCK_LIST` entries still take priority.

## Limits and next steps

Current membership introduces selection and survivorship bias. Overlapping events are dependent observations. Check mixed price bases, gaps and small samples. These simulations omit detailed execution constraints such as price limits, suspension fills, slippage, taxes and currency conversion. Live results can differ.

1. Archive daily membership, delistings and corporate actions to reconstruct point-in-time eligibility. See [QuantConnect universes](https://www.quantconnect.com/docs/v2/writing-algorithms/universes/key-concepts).
2. Freeze strategy versions and costs before rolling evaluation on unseen periods. Refer to [Qlib workflows](https://github.com/microsoft/qlib) and [NumPy sampling without replacement](https://numpy.org/doc/stable/reference/random/generated/numpy.random.Generator.choice.html) to examine the random control distribution.
3. Cross-check execution timing and cost sensitivity with [vectorbt portfolio simulation](https://vectorbt.dev/api/portfolio/base/) and [Backtesting.py execution conventions](https://kernc.github.io/backtesting.py/doc/backtesting/backtesting.html). These are design references with no additional installation required.
