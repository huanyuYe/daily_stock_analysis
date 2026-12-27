"""Offline coverage of production source contracts and public link boundaries."""

import json
from datetime import datetime
from pathlib import Path

import pytest

from src.intelligence import sources
from src.intelligence.bulletin import compose
from src.intelligence.feeds import canonical_url, iter_feed
from src.intelligence.http import FeedError
from src.intelligence.models import BEIJING, SourceResult
from src.intelligence.ranking import Previous, Subscriptions

CATALOG = json.loads((Path(__file__).parents[1] / "config/intelligence_sources.json").read_text(encoding="utf-8"))
SUBSCRIPTIONS = Subscriptions.load(Path(__file__).parents[1] / "config/intelligence_subscriptions.json")


def test_feed_namespaces_guids_and_limit():
    payload = b"""<rss xmlns="urn:default" xmlns:dc="urn:dc" xmlns:content="urn:content"><channel>
        <item><title>First</title><guid>https://example.net/news#first</guid>
        <description>short</description><dc:date>2026-02-03T04:05:06Z</dc:date>
        <content:encoded><![CDATA[<p>long</p>]]></content:encoded></item>
        <item><title>Second</title><guid isPermaLink="false">https://example.net/id</guid></item>
        <item><title>Excluded</title></item></channel></rss>"""
    assert list(iter_feed(payload, 2)) == [
        ("First", "<p>long</p>", "https://example.net/news#first", "2026-02-03T04:05:06Z"),
        ("Second", "", "", ""),
    ]


def test_atom_dates_are_distinct_and_status_can_prefer_updated():
    payload = b"""<feed xmlns="http://www.w3.org/2005/Atom"><entry>
        <title>Version A</title><published>2026-03-02T08:11:00Z</published>
        <updated>2026-03-02T23:10:00Z</updated><link rel="self" href="https://example.net/self"/>
        <link href="https://example.net/release"/><content><p>notes</p></content></entry></feed>"""
    assert list(iter_feed(payload, 1)) == [("Version A", "notes", "https://example.net/release", "2026-03-02T08:11:00Z")]
    assert next(iter_feed(payload, 1, prefer_updated=True))[-1] == "2026-03-02T23:10:00Z"


@pytest.mark.parametrize("payload", [
    b"<html>not a feed</html>", b"<rss>", b'<!DOCTYPE rss [<!ENTITY f "dtd">]><rss>&f;</rss>',
])
def test_reject_non_feed_markup(payload):
    with pytest.raises(ValueError):
        list(iter_feed(payload, 10))


@pytest.mark.parametrize("url", [
    "javascript:alert(1)", "http://example.net/headline", "https://127.0.0.1/news", "https://x.local/",
    "https://a:b@example.net/", "https://example.net:8080/", "https://a.b/%22?token=oops",
    "https://example.net/?s%65cret=oops", "https://example.net/#access_token=oops",
    "https://example.net/?key=oops", "https://example.net/#access_token%3Dvalue",
    "https://example.net/?id=" + "x" * 625,
])
def test_bad_links_never_become_article_urls(url):
    assert canonical_url(url) == ""


def test_feed_omits_missing_time_zone_repeated_and_untrusted_links(monkeypatch):
    payload = """<rss><channel>
        <item><link>https://example.net/a?utm_campaign=xyz&amp;item=a%2Fb#v</link>
        <pubDate>Thu, 03 Dec 2026 19:15:00 GMT</pubDate><description>&lt;b&gt;标题&lt;/b&gt; &#x202E; 1</description></item>
        <item><link>/a?item=a%2Fb#v</link><title>duplicate</title><pubDate>2026-12-03T20:15:00Z</pubDate></item>
        <item><link>/b</link><title>missing</title></item>
        <item><link>/c</link><title>no zone</title><pubDate>2026-12-03 20:15</pubDate></item>
        <item><link>//example.net.evil.com/d</link><title>redirect</title><pubDate>2026-12-03T02:15:00Z</pubDate></item>
        </channel></rss>"""
    monkeypatch.setattr(sources, "fetch_bytes", lambda *a, **kw: payload.encode())
    result = sources._source({"name": "test", "url": "https://example.net/feed", "tags": ["AI前沿"]})
    assert not result.error
    article, = result.items
    assert article.url == "https://example.net/a?item=a%2Fb#v"
    assert article.title == "标题 1" and article.tags == ("AI前沿",)
    assert article.published.astimezone(BEIJING).strftime("%d %H:%M") == "04 03:15"
    assert not article.date_only and not article.primary


def _read(monkeypatch, kind, data):
    spec = next(s for s in CATALOG if s.get("kind") == kind)
    body = data if isinstance(data, str) else json.dumps(data)
    monkeypatch.setattr(sources, "fetch_bytes", lambda *a, **kw: body.encode())
    result = sources._source(spec)
    assert not result.error
    article, = result.items
    return article


def test_regulators_and_media_follow_original_domains_and_publication_time(monkeypatch):
    article = _read(monkeypatch, "csrc", {"data": {"results": [
        {"title": "征求意见", "url": "//www.csrc.gov.cn/news", "publishedTimeStr": "2026-01-02 18:45:23"},
    ]}})
    assert article.primary and article.published.isoformat() == "2026-01-02T18:45:23+08:00"
    assert article.url == "https://www.csrc.gov.cn/news"
    article = _read(monkeypatch, "eastmoney", {"data": {"list": [
        None, {}, {"title": "字段不完整", "showTime": "2026-01-02 19:00:00"},
        {"title": "公告", "uniqueUrl": "https://stock.eastmoney.com/a/a.html", "showTime": "2026-01-02 19:00:01"},
    ]}})
    assert not article.primary and article.published.hour == 19 and not article.date_only
    article = _read(monkeypatch, "hkma", {"result": {"records": [
        {"title": "新聞稿", "date": "2026-01-02", "link": "https://www.hkma.gov.hk/chi/news/"},
    ]}})
    assert article.primary and article.date_only and article.published.date().isoformat() == "2026-01-02"


def test_firm_newsrooms_do_not_invent_a_time(monkeypatch):
    article = _read(monkeypatch, "deepseek", """<article><h2>时间: 2026-01-04</h2>
        <h3 id="chat">搜索更新</h3><p>新特性</p><h2>未公布</h2><h3 id="x">待发布</h3></article>""")
    assert article.primary and article.date_only and article.url.endswith("#chat")
    assert article.published.day == 4 and article.summary == "新特性"
    article = _read(monkeypatch, "anthropic", """<article><header><time>Jan 5, 2026</time></header>
        <a href="/news/event"><h2>Conference</h2><p>New event</p></a></article>""")
    assert article.primary and article.date_only and article.published.day == 5
    assert article.summary == "New event" and article.title == "Conference"


def test_chinese_newsrooms_bind_dates_to_cards_and_collapse_pinned_duplicates(monkeypatch):
    card = """<div><a href="/en/blog/research" aria-label="Kimi research"></a>
        <div><p>2026-12-22</p></div></div>"""
    kimi = _read(monkeypatch, "kimi", card * 2 + '<div><a href="/en/blog/other" aria-label="No date"></a></div>')
    assert kimi.title == "Kimi research" and kimi.url == "https://www.kimi.com/en/blog/research"
    assert kimi.date_only and kimi.published.isoformat() == "2026-12-22T00:00:00+08:00"
    minimax = _read(monkeypatch, "minimax", """
        <time datetime="2025-12-01T12:00:00Z"></time>
        <a href="/blog/partner"><article><h2>企业合作</h2><p>落地详情</p>
        <time datetime="2026-12-22T18:11:34.000Z"></time></article></a>
        <a href="/blog/other"><article><h2>Missing time</h2></article></a>""")
    assert minimax.title == "企业合作" and minimax.summary == "落地详情"
    assert minimax.published.astimezone(BEIJING).day == 23 and not minimax.date_only


def test_release_notes_use_announcement_date_and_keep_sections_with_same_anchor(monkeypatch):
    def note(day, text):
        return f"""<item><title>{day}</title><link>https://docs.bigmodel.cn/cn/update/new-releases#2026-11-23</link>
            <description>{text}</description><pubDate>Thu, 03 Dec 2026 07:41:34 GMT</pubDate></item>"""

    first = note("2026-11-23", "💬 模型更新。支持图像。")
    earlier = _read(monkeypatch, "zhipu", "<rss><channel>" + first + "</channel></rss>")
    notes = first + note("2026-11-23", "增加接口。")
    notes += note("2026-12-03", "标题日期与原文不符")
    article = _read(monkeypatch, "zhipu", "<rss><channel>" + notes + "</channel></rss>")
    assert article.primary and "模型更新" in article.title and "增加接口" in article.title
    assert article.date_only and article.published.isoformat() == "2026-11-23T00:00:00+08:00"
    assert "支持图像" in article.summary and "标题日期" not in article.summary
    now = datetime(2026, 11, 23, 12, 15, tzinfo=BEIJING)
    result = SourceResult(article.source, (article,))
    history = [Previous(earlier, now.replace(hour=7), 42)]
    page, = compose([result], SUBSCRIPTIONS, history, now).pages
    assert page.reply_to == 42 and "增加接口" in page.text
    history.append(Previous(article, now, 43))
    edited = notes.replace("03 Dec", "10 Dec")
    refresh = _read(monkeypatch, "zhipu", "<rss><channel>" + edited + "</channel></rss>")
    assert not compose([SourceResult(article.source, (refresh,))], SUBSCRIPTIONS, history, now).stats["selected"]


@pytest.mark.parametrize("repo,tag", [
    ("anthropics/claude-code", "v2.1.1"),
    ("MoonshotAI/kimi-code", "%40moonshot-ai%2Fkimi-code%402.11.1"),
    ("MoonshotAI/kimi-code", "kimi-code-desktop%401.8.1"),
])
def test_release_feeds_check_repository_and_skip_preview_only_windows(monkeypatch, repo, tag):
    spec = next(s for s in CATALOG if s["url"] == f"https://github.com/{repo}/releases.atom")

    def entry(owner, version):
        return f"""<entry><title>Incorrect version 9.9.9</title><updated>2026-12-28T00:00:00Z</updated>
            <summary>2.11.1 Patch Changes #7334 9775320 Thanks @contributor ! - Optimize prompts</summary>
            <link href="https://github.com/{owner}/releases/tag/{version}"/></entry>"""

    content = entry(repo, tag + "-canary.20261227022320-5196b4b") + entry(repo, tag + "-rc.1")
    monkeypatch.setattr(sources, "fetch_bytes", lambda *a, **kw: f"<feed>{content}</feed>".encode())
    quiet = sources._source(spec)
    assert not quiet.items and not quiet.error
    content += entry("other/repo", tag) + entry(repo, "other%401.2.3") + entry(repo, tag)
    article, = sources._source(spec).items
    assert article.url == f"https://github.com/{repo}/releases/tag/{tag}" and article.primary
    assert article.summary == "Optimize prompts" and "9.9.9" not in article.title
    now = datetime(2026, 12, 28, 12, 15, tzinfo=BEIJING)
    page, = compose([sources._source(spec)], SUBSCRIPTIONS, [], now).pages
    assert "Optimize prompts" in page.text and tag.split("%40")[-1] in page.text
    assert "智能体" in page.text and "@contributor" not in page.text
    content = entry("other/repo", tag)
    assert sources._source(spec).error


def test_papers_and_models_keep_original_provenance(monkeypatch):
    article = _read(monkeypatch, "papers", [
        {"paper": {"id": "2612.10123", "title": "Experiment", "summary": "Abstract",
                   "publishedAt": "2026-12-01T02:00:00Z", "submittedOnDailyAt": "2026-12-03T03:00:00Z"}},
    ])
    assert article.url == "https://huggingface.co/papers/2612.10123" and article.published.day == 1
    model = {"id": "moonshotai/Example", "createdAt": "2026-05-01T10:30:00.000Z"}
    article = _read(monkeypatch, "models", [model, dict(model, id="fake/Other"), dict(model, private=True, id="moonshotai/X")])
    assert article.primary and "仓库创建" in article.title
    assert article.url == "https://huggingface.co/moonshotai/Example"


def test_catalog_domain_failures_are_isolated_and_redacted(monkeypatch, tmp_path):
    catalog = [dict(name=n, tags=["AI前沿"], url=f"https://example.net/{n}") for n in ("down", "bad", "ok")]
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps(catalog))

    def response(url, *, max_bytes, timeout):
        assert max_bytes == 2 * 1024 * 1024
        assert timeout == 8
        if url.endswith("down"):
            raise FeedError("HTTP 429")
        if url.endswith("bad"):
            return b"<html>private debug message</html>"
        return b"""<rss><channel><item><link>/first</link><title>News</title>
            <pubDate>2026-04-02T02:00:00Z</pubDate></item></channel></rss>"""

    monkeypatch.setattr(sources, "fetch_bytes", response)
    failed, invalid, ok = sources.collect(path)
    assert failed.error == "HTTP 429" and not failed.items
    assert invalid.error and "private" not in invalid.error
    assert ok.source == "ok" and len(ok.items) == 1 and not ok.error
    path.write_text(json.dumps(catalog * 2))
    with pytest.raises(ValueError, match="Duplicate"):
        sources.collect(path)


def test_catalog_bounds_individual_timeouts_and_keeps_social_defaults(monkeypatch, tmp_path):
    catalog = [dict(name=str(i), tags=["AI前沿"], url=f"https://example.net/{i}", timeout_seconds=v)
               for i, v in enumerate([20, 21, 0, True, "8", None])]
    path = tmp_path / "sources.json"
    path.write_text(json.dumps(catalog))
    calls = []

    def fetch(url, *, timeout, max_bytes):
        calls.append((url, timeout))
        raise FeedError("feed timed out")

    monkeypatch.setattr(sources, "fetch_bytes", fetch)
    first, *invalid = sources.collect(path)
    assert first.error == "feed timed out"
    assert all(item.error == "invalid source timeout" for item in invalid)
    sources.fetch_feed("social", "https://example.net/social", ("运营动态",))
    assert calls == [("https://example.net/0", 20), ("https://example.net/social", 8)]
