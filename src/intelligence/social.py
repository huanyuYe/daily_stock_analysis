"""Read opt-in operator feeds and vendor announcements, never personal account usage."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime
import json
from pathlib import Path
import re
from urllib.parse import urlsplit

from .feeds import clean
from .http import FeedError, fetch_bytes
from .models import Article, SourceResult
from .sources import fetch_feed


_ALERT_KINDS = {"announcement", "weibo", "x", "codex_reset"}
_AI = re.compile(r"\b(?:AI|LLMs?|GPT|ChatGPT|Codex|OpenAI|Claude|Anthropic|agents?|Sora)\b|大模型|智能体", re.I)
_UNCERTAIN = re.compile(
    r"[?？]|\b(?:if|maybe|may|might|could|possibly|how to|not|never|no|failed|unexpected|"
    r"investigating|incorrectly|unable|error|bug|passwords?|next|every|normally|automatically|daily|rumou?r)\b|n['’]t\b|"
    r"可能|预计|传闻|网传|疑似|尚未|还未|并未|没有|不会|取消|错误|异常|故障|失败|如何|每周|每天|到期|下次",
    re.I,
)
_LIMIT = r"(?:(?:rate|usage|weekly|message|token)\s+)?(?:limits?|quotas?)"
_GRANT = re.compile(
    rf"\b(?:we(?:['’]ve| have| just)?|openai|anthropic) (?:just )?(?:reset|increased|doubled|raised) "
    rf"(?:[\w'’-]+ ){{0,5}}{_LIMIT}\b|\b{_LIMIT} (?:(?:have|has|are|were|been|now|just) ){{1,4}}"
    r"(?:reset|increased|doubled|raised)\b|"
    r"(?:额度|配额|限额|用量)(?:现已|已经|已|刚刚)(?:重置|翻倍|提高|提升|上调)|"
    r"(?:额度|配额|限额|用量)(?:限时)?翻倍|"
    r"(?:现已|已经|已|刚刚)(?:为.{1,12}?)?(?:重置|提高|提升|上调).{0,16}?(?:额度|配额|限额|用量)",
    re.I,
)
_STAGES = {"resolved": "已恢复", "monitoring": "观察中", "identified": "已定位", "investigating": "调查中"}


def _grant(text: str) -> str:
    """Require an affirmative announcement, never infer a grant from a support question."""
    for line in re.split(r"[。！!\n]|(?<=\.)\s+", text):
        if _GRANT.search(line) and not _UNCERTAIN.search(line):
            return line.strip()
    return ""


def _original(url: str, kind: str, author: str) -> str:
    """Bind a licensed syndication feed to the configured account, not just its display name."""
    if kind == "weibo":
        if not re.fullmatch(r"[0-9]+", author):
            raise FeedError("invalid Weibo UID")
        base = f"weibo.com/{author}/"
        pattern = rf"https://(?:www\.)?{re.escape(base)}([a-zA-Z0-9]+)"
    else:
        if not re.fullmatch(r"[a-zA-Z0-9_]{1,15}", author):
            raise FeedError("invalid X handle")
        base = f"x.com/{author}/status/"
        pattern = rf"https://(?:x|twitter)\.com/{author}/status/([0-9]+)"
    match = re.fullmatch(pattern + r"/?(?:[?#].*)?", url, flags=re.I)
    return f"https://{base}{match[1]}" if match else ""


def _resets(spec: dict) -> tuple[Article, ...]:
    """Data: https://codex-reset.com/ . Only the documented timeline, never a forecast."""
    if spec["url"] != "https://codex-reset.com/api/timeline":
        raise FeedError("invalid reset timeline")
    data = json.loads(fetch_bytes(spec["url"], headers={"User-Agent": spec["user_agent"]}, redirects=0))
    events = data.get("events") if isinstance(data, dict) else None
    if not isinstance(events, list):
        raise FeedError("invalid reset events")
    items = []
    malformed = False
    for event in events:
        if (not isinstance(event, dict) or event.get("group") != "reset"
                or event.get("announcement_state") != "announced"):
            continue
        if not all(isinstance(event.get(k), str) for k in ("url", "summary", "announced_at")):
            malformed = True
            continue
        url = _original(event["url"], "x", spec["author"])
        if not url or url.rsplit("/", 1)[-1] != str(event.get("id")):
            continue
        summary = clean(re.sub(r"https?://\S+", "", event["summary"][:2000]))
        if (not re.search(r"\bresets?\b", summary, re.I)
                or re.search(r"\b(?:banked|rumou?r|forecast|not|maybe|no|cancelled|canceled)\b|[?？]", summary, re.I)):
            continue
        try:
            published = datetime.fromisoformat(event["announced_at"].replace("Z", "+00:00"))
        except ValueError:
            malformed = True
            continue
        if published.utcoffset() is None:
            malformed = True
            continue
        title = f"Codex 额度重置公告 · {spec['author']} 的 X 动态"
        items.append(Article(spec["name"], title, url, published, summary[:400],
                             tuple(spec["tags"]), event_id=url, urgent=True, kind="codex_reset"))
    if malformed and not items:
        raise FeedError("invalid reset announcements")
    return tuple(items)


def _feed(spec: dict) -> tuple[Article, ...]:
    kind = spec["kind"]
    if kind not in _ALERT_KINDS | {"status", "author", "changelog"} or not spec["url"].startswith("https://"):
        raise FeedError("invalid social feed configuration")
    limit = spec.get("max_bytes", 2 * 1024 * 1024)
    if type(limit) is not int or not 0 < limit <= 6 * 1024 * 1024:
        raise FeedError("invalid social feed size bound")
    result = fetch_feed(spec["name"], spec["url"], tuple(spec["tags"]),
                        prefer_updated=kind == "status", max_bytes=limit)
    if result.error:
        raise FeedError(result.error)
    origin = spec.get("origin", urlsplit(spec["url"]).hostname)
    items = []
    matched = False
    for article in result.items:
        parts = urlsplit(article.url)
        if kind in {"x", "weibo"}:
            url = _original(article.url, kind, spec["author"])
        elif parts.scheme == "https" and parts.netloc == origin:
            url = parts._replace(path="/" + parts.path.lstrip("/")).geturl()
        else:
            url = ""
        if not url:
            continue
        matched = True
        title = article.title
        text = f"{title}\n{article.summary}"
        if kind == "author" and (not re.search(r"\w", title) or not _AI.search(text + " " + parts.path)):
            continue
        if kind == "status":
            stage = re.search(r"(?:^|\b(?:Status:|UTC|CST)\s+)(resolved|monitoring|identified|investigating)\b",
                              article.summary[:120], re.I)
            if stage:
                title = f"{_STAGES[stage[1].lower()]} · {title}"
        grant = _grant(text) if kind in _ALERT_KINDS else ""
        # The changelog stamps releases with synthetic 00:00 UTC, not a precise launch time.
        items.append(replace(article, title=grant or title, url=url, event_id=url, urgent=bool(grant),
                             kind=kind, primary=kind in {"status", "announcement", "changelog"},
                             date_only=article.date_only or kind == "changelog"))
    if result.items and not matched:
        raise FeedError("no links for the configured social account or domain")
    return tuple(items)


def _read(spec: dict) -> SourceResult:
    name = spec.get("name", "social")
    try:
        articles = _resets(spec) if spec["kind"] == "codex_reset" else _feed(spec)
        return SourceResult(name, articles)
    except FeedError as exc:
        return SourceResult(name, (), str(exc))
    except (KeyError, ValueError, TypeError, AttributeError, OverflowError, RecursionError):
        return SourceResult(name, (), "invalid social configuration or payload")


def collect(path: Path, *, urgent_only: bool = False) -> list[SourceResult]:
    """Keep incident updates and personal essays out of the fast quota poll."""
    specs = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(specs, list) or len(specs) > 32:
        raise ValueError("Expected up to 32 social subscriptions")
    for spec in specs:
        if (not isinstance(spec, dict) or not isinstance(spec.get("tags"), list) or not spec["tags"]
                or not all(isinstance(s, str) and s.strip() for s in
                           (spec.get("name"), spec.get("url"), spec.get("kind"), *spec["tags"]))):
            raise ValueError("Invalid social subscription")
    if len({s["url"] for s in specs}) != len(specs):
        raise ValueError("Duplicate social source URL")
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(_read, (s for s in specs if not urgent_only or s.get("kind") in _ALERT_KINDS)))
    if urgent_only:
        return [replace(r, items=tuple(a for a in r.items if a.urgent)) for r in results]
    return results
