"""Read public news into dated, attributable articles without calling the analysis pipeline."""

from __future__ import annotations

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime
from email.utils import parsedate_to_datetime
import json
from pathlib import Path
import re
from urllib.parse import parse_qs, quote, unquote, urljoin, urlsplit
from zoneinfo import ZoneInfo

from lxml import etree, html

from src.intelligence.feeds import canonical_url, clean, iter_feed
from src.intelligence.http import DEFAULT_FEED_TIMEOUT_SECONDS, FeedError, fetch_bytes
from src.intelligence.models import Article, BEIJING, SourceResult


def _timestamp(raw: str, kind: str) -> tuple[datetime, bool]:
    value = raw.strip()
    if kind == "anthropic":
        value = datetime.strptime(value, "%b %d, %Y").date().isoformat()
    only_date = bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", value))
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        stamp = parsedate_to_datetime(value)
    if stamp.tzinfo is None:
        if kind in {"csrc", "eastmoney", "hkma", "deepseek"} or (only_date and kind in {"kimi", "zhipu"}):
            stamp = stamp.replace(tzinfo=BEIJING)
        elif only_date and kind == "anthropic":
            stamp = stamp.replace(tzinfo=ZoneInfo("America/Los_Angeles"))
        else:
            raise ValueError("Unspecified publication time zone")
    return stamp, only_date


def _article_link(base: str, link: str, hosts: tuple[str, ...]) -> str:
    if not link.startswith(("https://", "/", "#")) or any(ch.isspace() for ch in link):
        return ""
    url = canonical_url(urljoin(base, link))
    host = urlsplit(url).hostname or ""
    if hosts and not any(host == label or host.endswith("." + label) for label in hosts):
        return ""
    return url


def _newsroom(kind: str, content: bytes) -> Iterator[tuple[str, str, str, str]]:
    """Read dates from the same card as each headline, including pinned entries."""
    doc = html.fromstring(content.decode("utf-8"))
    if kind == "minimax":
        for card in doc.xpath("//a[starts-with(@href,'/blog/')]//article[.//h2 and .//time[@datetime]]"):
            yield (card.xpath("string(.//h2)"), card.xpath("string(.//p)"),
                   card.xpath("string(ancestor::a[1]/@href)"), card.xpath("string(.//time/@datetime)"))
    elif kind == "kimi":
        for link in doc.xpath("//a[starts-with(@href,'/en/blog/') and @aria-label]"):
            day = link.xpath("string(../div/p)").strip()
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
                yield link.get("aria-label"), "", link.get("href"), day
    elif kind == "deepseek":
        day = ""
        for head in doc.xpath("//article//h2 | //article//h3"):
            if head.tag == "h2":
                match = re.search(r"\d{4}-\d{2}-\d{2}", head.text_content())
                day = match.group() if match else ""
            elif day and head.get("id"):
                following = head.getnext()
                note = following.text_content() if following is not None and following.tag == "p" else ""
                yield head.text_content(), note, "#" + quote(head.get("id")), day
    elif kind == "anthropic":
        for stamp in doc.xpath("//time"):
            links = stamp.xpath("../..//a[@href][.//h2 or .//h3]")
            if len(links) == 1:
                link = links[0]
                title = link.xpath(".//h2|.//h3")[0].text_content()
                yield title, link.xpath("string(.//p)"), link.get("href"), stamp.text_content()


def _rows(value: object) -> Iterator[dict]:
    if not isinstance(value, list):
        raise ValueError("Expected an article list")
    return (row for row in value if isinstance(row, dict))


def _records(kind: str, url: str, content: bytes, prefer_updated: bool) -> Iterator[tuple[str, str, str, str]]:
    if kind == "feed":
        yield from iter_feed(content, 40, prefer_updated=prefer_updated)
    elif kind == "zhipu":
        # Mintlify pubDate can be the documentation edit time. Sections share one date anchor.
        sections = {}
        for day, note, link, _ in iter_feed(content, 40):
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", day) and link == url.removesuffix("/rss.xml") + "#" + day:
                body = re.sub(r"^\W+", "", clean(note[:12000]))
                if body:
                    sections.setdefault((link, day), []).append(body)
        for (link, day), notes in sections.items():
            distinct = sorted(set(notes))
            headlines = [note.split("。", 1)[0][:max(24, 60 // len(distinct))] for note in distinct]
            yield " · ".join(headlines), " ".join(distinct), link, day
    elif kind in {"anthropic", "deepseek", "kimi", "minimax"}:
        yield from _newsroom(kind, content)
    elif kind in {"csrc", "eastmoney", "hkma", "papers", "models"}:
        data = json.loads(content)
        if kind == "csrc":
            for row in _rows(data["data"]["results"]):
                yield row.get("title"), row.get("memo") or "", row.get("url"), row.get("publishedTimeStr")
        elif kind == "eastmoney":
            for row in _rows(data["data"]["list"]):
                yield row.get("title"), row.get("summary") or "", row.get("uniqueUrl"), row.get("showTime")
        elif kind == "hkma":
            for row in _rows(data["result"]["records"]):
                yield row.get("title"), "", row.get("link"), row.get("date")
        elif kind == "papers":
            for row in _rows(data):
                paper = row.get("paper")
                identifier = paper.get("id") if isinstance(paper, dict) else None
                if isinstance(identifier, str) and re.fullmatch(r"\d{4}\.\d{4,5}", identifier):
                    yield paper.get("title"), paper.get("summary") or "", "/papers/" + identifier, paper.get("publishedAt")
        else:
            author, = parse_qs(urlsplit(url).query)["author"]
            for model in _rows(data):
                identifier = model.get("id")
                if (not model.get("private", False) and isinstance(identifier, str)
                        and re.fullmatch(re.escape(author) + r"/[\w-][\w.-]*", identifier)):
                    yield ("模型仓库创建 " + identifier, model.get("pipeline_tag") or "",
                           "/" + identifier, model.get("createdAt"))
    else:
        raise FeedError("unknown source format")


def _read(name: str, url: str, tags: tuple[str, ...], *, kind: str = "feed", primary: bool = False,
          hosts: tuple[str, ...] = (), prefer_updated: bool = False, max_bytes: int = 2 * 1024 * 1024,
          timeout_seconds: int = DEFAULT_FEED_TIMEOUT_SECONDS) -> SourceResult:
    items = {}
    try:
        if not url.startswith("https://"):
            raise FeedError("HTTPS source required")
        if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= 20:
            raise FeedError("invalid source timeout")
        content = fetch_bytes(url, max_bytes=max_bytes, timeout=timeout_seconds)
        for title, summary, link, raw_date in _records(kind, url, content, prefer_updated):
            if not all(isinstance(x, str) for x in (title, summary, link, raw_date)):
                continue
            try:
                target = _article_link(url, link, hosts)
                published, date_only = _timestamp(raw_date, kind)
            except (ValueError, OverflowError):
                continue
            body = clean(summary[:12000])[:900]
            heading = clean(title[:12000])[:240] or body[:100]
            if target and heading:
                items.setdefault(target, Article(name, heading, target, published, body, tags,
                                                 date_only=date_only, primary=primary))
            if len(items) == 40:
                break
    except FeedError as exc:
        return SourceResult(name, (), str(exc))
    except (ValueError, TypeError, KeyError, RecursionError, etree.LxmlError):
        return SourceResult(name, (), "invalid source data")
    return SourceResult(name, tuple(items.values()), "" if items else "no usable dated articles")


def fetch_feed(name: str, url: str, tags: tuple[str, ...], *, prefer_updated: bool = False,
               max_bytes: int = 2 * 1024 * 1024) -> SourceResult:
    """Social/status feeds may point at another site. Callers check the publisher's domain."""
    return _read(name, url, tags, prefer_updated=prefer_updated, max_bytes=max_bytes)


def _releases(result: SourceResult, spec: dict) -> SourceResult:
    # GitHub Atom also includes pre-releases. A feed of only canaries is healthy but quiet.
    prefix = spec["url"].removesuffix("/releases.atom") + "/releases/tag/"
    releases = [a for a in result.items if a.url.startswith(prefix)]
    stable = []
    for article in releases:
        package, _, version = unquote(article.url[len(prefix):]).rpartition("@")
        product = spec["packages"].get(package)
        if not product or not re.fullmatch(r"v?\d+\.\d+\.\d+", version):
            continue
        # Strip the generated Changesets header, including its contributor handle.
        note = re.sub(r"^(?:What's changed\s+|\d+\.\d+\.\d+ (?:Patch|Minor|Major) Changes "
                      r"#\d+ [a-f0-9]+ Thanks @[\w-]+\s*!\s*-\s*)", "", article.summary)
        title = f"{product} {version}" + (f" · {note[:100]}" if note else "")
        stable.append(replace(article, title=title, summary=note))
    return SourceResult(result.source, tuple(stable), "" if releases else "no releases for this repository")


def _source(spec: dict) -> SourceResult:
    url = spec["url"]
    hosts = tuple(spec.get("hosts") or [urlsplit(url).hostname])
    kind = spec.get("kind", "feed")
    result = _read(spec["name"], url, tuple(spec["tags"]), kind="feed" if kind == "github_release" else kind,
                   hosts=hosts, primary=spec.get("primary", False),
                   timeout_seconds=spec.get("timeout_seconds", DEFAULT_FEED_TIMEOUT_SECONDS))
    return _releases(result, spec) if not result.error and kind == "github_release" else result


def collect(path: Path) -> list[SourceResult]:
    """Bound the fan-out and preserve catalog order for deterministic ranking."""
    catalog = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(catalog, list) or not 1 <= len(catalog) <= 48:
        raise ValueError("Expected 1 to 48 intelligence sources")
    for source in catalog:
        if (not isinstance(source, dict)
                or not all(isinstance(source.get(k), str) and source[k] for k in ("name", "url"))
                or not urlsplit(source["url"]).hostname
                or not isinstance(source.get("primary", False), bool)
                or not source.get("tags")
                or any(not isinstance(group, list) or not all(isinstance(x, str) and x.strip() for x in group)
                       for group in (source["tags"], source.get("hosts", [])))):
            raise ValueError("Invalid intelligence source configuration")
        if source.get("kind") == "github_release":
            packages = source.get("packages")
            if not isinstance(packages, dict) or not packages or not all(
                    isinstance(v, str) and v.strip() for v in packages.values()):
                raise ValueError("Expected release package names")
    if len({s["name"] for s in catalog}) != len(catalog):
        raise ValueError("Duplicate intelligence source names")
    with ThreadPoolExecutor(max_workers=6) as pool:
        return list(pool.map(_source, catalog))
