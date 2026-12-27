# Market and AI subscriptions

[中文](intelligence-bulletin.md) · [Private research dashboard](stock-research_EN.md)

The bulletin monitors public evidence for personal research. Jobs start daily at 07:45, 12:15 and 20:30 Beijing time, including weekends. Delivery follows collection and editing. The default is eight stories in one Telegram message where possible. A card contains the event, a point to verify, the source timestamp in Beijing time and a link. Date-only releases retain the original publication date. A quiet window produces a short status. Failure of all sources fails the job.

## Subscriptions

- `config/intelligence_subscriptions.json` selects any matching tag, with a small priority bonus for earlier tags. Defaults cover mainland, Hong Kong and US markets, Chinese and US models, AI research, applications, operator activity and crypto. Add literal terms or map synonyms under `keywords`. Use `exclude` for headline exclusions and `focus` for specific checks. The story limit is 1–9 and the age limit is 1–72 hours (36 by default).
- `config/intelligence_sources.json` lists regulators, exchanges, media, vendors, papers and model repositories. Set `primary` only for verified direct publishers. A vendor claim still needs independent verification. A repository creation date need not be a release date. A healthy endpoint may have no recent news. A market section need not indicate a listing venue.
- `config/intelligence_social.json` lists announcements, incident feeds, public authors and operator activity. Add an authorized HTTPS RSS/Atom feed such as `{"name":"Vendor","kind":"weibo","author":"numeric UID","url":"https://example.org/feed.xml","tags":["中国模型","运营动态"]}`. The original Weibo URL must match the UID. For X use kind `x` and an account handle without @. Only matching status URLs qualify. Unconfigured accounts are outside coverage.
- For private changes, copy all three files into a protected directory, set `DSA_INTELLIGENCE_CONFIG_DIR` in the job environment, or use `--config`. The next run reads the changes. Keep secrets and private subscriptions outside Git.

In `intelligence_sources.json`, each source accepts an integer `timeout_seconds` from 1 to 20, defaulting to 8. OpenAI news uses 20 seconds. Anthropic news and the NVIDIA developer blog use 18 seconds. A timeout or invalid value affects only that source. Social alerts and the existing news database keep their own limits.

### Interpreting vendor updates

The bulletin reads [Kimi research](https://www.kimi.com/blog/), [Zhipu releases](https://docs.bigmodel.cn/cn/update/new-releases) and [MiniMax research](https://www.minimax.cn/blog). A Zhipu feed edit can postdate the announcement. The reader requires matching dates in the heading and link fragment and combines sections under the same dated link. Kimi retains day precision. MiniMax timestamps are converted to Beijing time. The Kimi Code and Claude Code feeds accept three-part release versions from their respective GitHub repositories and exclude prerelease tags such as canary, alpha and rc.

New content on the same date-only announcement can trigger a reply. A change to the feed timestamp alone does not. For `github_release` feeds, `packages` maps allowed package names to display names. The empty string selects tags with no package prefix. Headlines use the repository tag and a short change summary.

Microsoft Foundry, Meta machine learning and the NVIDIA developer blog provide implementation examples. Commercial adoption still needs evidence from orders or financial reports.

## Selection and continuity

The score considers age, primary sources, keywords and developments. The normal caps are two stories per source and three per topic, with exceptions for confirmed quota changes. Per-source failures appear under `errors`. The seven-day history suppresses repeats by canonical URL, title and revision. New developments from the current or preceding two Beijing dates use [Telegram replies](https://core.telegram.org/bots/api#replyparameters) to jump to the earlier message. Changed URLs also carry a prior-source link. Matching is heuristic and can miss translations. Deleted parent messages do not block delivery.

At minutes 07, 22, 37 and 52 the hourly monitor reads a smaller set of feeds. Only explicit quota grants and resets within 90 minutes qualify. Predictions, ordinary outages and questions do not qualify. The digest can catch up on announcements under 24 hours old. The [codex-reset.com](https://codex-reset.com/) [public timeline](https://codex-reset.com/developers) is a third-party relay. Check the author, post link, timestamp and announcement status. Personal eligibility depends on your account.

Regular messages, replies, alerts and pending receipts together use at most nine messages per Beijing window (00–12, 12–18 and 18–24). One spot is reserved for each bulletin. Excess reply groups are reconsidered at the next run. Ambiguous sends are never automatically retried.

## Operations

```bash
python scripts/run_intelligence.py --preview
python scripts/run_intelligence.py --preview --analyze
python scripts/run_intelligence.py --preview --edition flash
python scripts/run_intelligence.py --test --analyze
python scripts/run_intelligence.py --status
python scripts/run_intelligence.py --send --analyze
python -m pytest -q tests/test_intelligence*.py
```

Preview sends nothing. Test sends a labeled private message outside regular history. Status reads receipts for the current window. Production delivery requires Linux file locking and deduplicates the regular edition. Supply `DSA_SCHEDULED_REPORT_CHANNEL=telegram`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` and optionally `TELEGRAM_MESSAGE_THREAD_ID` in the process environment.

Optional `--analyze` uses the existing signed-in `GENERATION_BACKEND=codex_cli` and `CODEX_HOME` to edit public headlines and short extracts with URLs removed. It has a 120-second cap, one call per bulletin, no tools and no alternate provider. The editor checks IDs, quotes, numbers and versions. Check original sources for accuracy. Missing or rejected edits fall back to the headline and a rule-based check. Alerts skip the model.

Substitute absolute application and protected settings directories for `@DSA_ROOT@` and `@DSA_CONFIG@` in `scripts/daily-stock-analysis-intelligence@.service`. The settings directory holds `scheduled-delivery.env` and optional `intelligence.env` for model and subscription settings. Install the service and both timers in systemd. Missed schedules do not trigger catch-up bursts.

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now daily-stock-analysis-intelligence-{digest,flash}.timer
systemctl list-timers 'daily-stock-analysis-intelligence*'
sudo journalctl -u daily-stock-analysis-intelligence@digest.service -n 15
sudo journalctl -u daily-stock-analysis-intelligence@flash.service -n 15
```

Roll back with `sudo systemctl disable --now daily-stock-analysis-intelligence-{digest,flash}.timer`. Wait for running jobs to finish and restore the previous units and code. Preserve `data/intelligence` for per-destination receipts. Confirmed records expire after 30 days. Check unresolved sends against Telegram before any manual intervention.

## Interfaces

The original intelligence API and the bulletin share `http.py` and `feeds.py` under `src/intelligence`. Each request connects to a validated public address and verifies TLS against the original hostname. No global DNS changes are needed. Source adapters return timezone-aware Article and SourceResult values. Selection, optional editing, Telegram HTML and SQLite receipts have separate modules. The CLI wires them to the scheduled Telegram sender. Stock and research histories, schedules, holdings and trading remain independent. Research previews also use standalone snapshot and private file utilities.

Design references include [TrendRadar](https://github.com/sansan0/TrendRadar), [RSS to Telegram Bot](https://github.com/Rongronggg9/RSS-to-Telegram-Bot) and [TradingAgents](https://github.com/TauricResearch/TradingAgents) for topic filtering, readable Telegram delivery and separate research roles.
