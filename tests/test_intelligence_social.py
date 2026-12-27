"""Real RSS, Atom and reset timeline shapes, without live requests."""

import json
from pathlib import Path

import pytest

from src.intelligence import social, sources
from src.intelligence.models import BEIJING


CONFIG = Path(__file__).resolve().parents[1] / "config/intelligence_social.json"


def subscriptions(tmp_path, *specs):
    path = tmp_path / "social.json"
    path.write_text(json.dumps(list(specs)), encoding="utf-8")
    return path


def rss(url, title, summary=""):
    return f"""<rss><channel><item>
        <link>{url}</link><title>{title}</title><description>{summary}</description>
        <pubDate>Tue, 03 Feb 2026 19:00:00 GMT</pubDate>
        </item></channel></rss>""".encode()


@pytest.mark.parametrize("text", [
    "We've reset all Codex usage limits to celebrate.",
    "We've just reset everyone's weekly limits to celebrate.",
    "ChatGPT limits have been doubled for Pro users.",
    "GPT 的额度已重置，请登录查看。",
    "我们已为所有用户重置 Codex 本周限额。",
    "千问调用配额现已上调",
    "Claude 额度限时翻倍",
])
def test_explicit_additional_usage(text):
    assert social._grant(text)


@pytest.mark.parametrize("text", [
    "Can you reset my weekly usage limits?",
    "We've reset your password.",
    "We reset your password and not the usage limits.",
    "We have not reset usage limits.",
    "Limits have been reset incorrectly for some users",
    "Your weekly Codex limits are reset automatically",
    "How to reset quotas",
    "Codex 无法登录，额度每周一重置",
    "网传 ChatGPT 额度已重置？",
    "疑似 ChatGPT 额度已重置",
    "如何确认 GPT 配额已重置",
    "ChatGPT 服务已恢复，限额不变",
])
def test_troubleshooting_and_routine_resets_are_not_grants(text):
    assert not social._grant(text)


def test_only_announced_operator_events_include_original_and_beijing_date(tmp_path, monkeypatch):
    spec = next(s for s in json.loads(CONFIG.read_text()) if s["kind"] == "codex_reset")
    record = dict(id="1234", group="reset", announcement_state="announced",
                  announced_at="2026-02-03T19:00:00Z", summary="Global reset. https://t.co/example",
                  url=f"https://x.com/{spec['author']}/status/1234")

    def fetch(url, *, headers, redirects):
        assert url == "https://codex-reset.com/api/timeline"
        assert "https://" in headers["User-Agent"] and redirects == 0
        return json.dumps({"events": [
            record, dict(record, announcement_state="none"), dict(record, group="credits"),
            dict(record, id="5555"), dict(record, url="https://x.com/other/status/1234"),
            dict(record, summary="Banked reset only"), dict(record, summary="Maybe a reset?"),
            dict(record, summary="Upgraded model quality"),
            dict(record, announced_at="2026-02-03T19:00:00"), dict(record, announced_at="bad"),
            dict(record, url=None), dict(record, summary=None),
        ]}).encode()

    monkeypatch.setattr(social, "fetch_bytes", fetch)
    result, = social.collect(subscriptions(tmp_path, spec), urgent_only=True)
    assert not result.error
    article, = result.items
    assert article.urgent and article.published.astimezone(BEIJING).hour == 3
    assert article.url == article.event_id == record["url"]
    assert article.published.astimezone(BEIJING).day == 4 and spec["author"] in article.title
    assert not article.primary
    assert article.summary == "Global reset." and "转引" in article.source


def test_incident_tracks_updated_at_and_current_stage_without_urgent_alert(tmp_path, monkeypatch):
    status = {"kind": "status", "name": "service", "url": "https://example.org/status.atom",
              "tags": ["美国模型", "运营动态"]}
    path = subscriptions(tmp_path, status)
    payload = b"""<feed xmlns="http://www.w3.org/2005/Atom"><entry>
        <title>Codex limits have been reset</title>
        <link href="https://example.org//incidents/42"/>
        <published>2026-02-02T19:00:00Z</published><updated>2026-02-03T02:05:00Z</updated>
        <summary>Status: Resolved. Earlier status: Investigating</summary>
        </entry></feed>"""
    monkeypatch.setattr(sources, "fetch_bytes", lambda *a, **kw: payload)
    assert social.collect(path, urgent_only=True) == []
    incident, = social.collect(path)[0].items
    assert incident.primary and incident.title.startswith("已恢复") and not incident.urgent
    assert incident.published.astimezone(BEIJING).strftime("%d %H:%M") == "03 10:05"
    assert incident.event_id == "https://example.org/incidents/42"
    payload = payload.replace(b"Status: Resolved", b"Status: Monitoring")
    changed, = social.collect(path)[0].items
    assert changed.event_id == incident.event_id and changed.title.startswith("观察中")


@pytest.mark.parametrize("kind,author,url", [
    ("weibo", "12345", "https://weibo.com/12345/abcDEF"),
    ("x", "example", "https://x.com/example/status/123456"),
])
def test_syndicated_posts_match_exact_account_and_drop_tracking(tmp_path, monkeypatch, kind, author, url):
    path = subscriptions(tmp_path, {"kind": kind, "name": "测试", "url": "https://feed.example.org/top",
                                    "author": author, "tags": ["运营动态"]})
    payload = rss(url + "?tracking=abc", "活动公告", "GPT 额度已重置")
    monkeypatch.setattr(sources, "fetch_bytes", lambda *a, **kw: payload)
    post, = social.collect(path, urgent_only=True)[0].items
    assert post.url == url and post.urgent and not post.primary
    assert post.title == "GPT 额度已重置"
    for link in [url.replace(f"/{author}/", "/99999/"), url.replace(".com/", ".com.fake.org/")]:
        payload = rss(link, "GPT 额度已重置")
        result, = social.collect(path)
        assert result.error and not result.items


def test_bad_timeline_isolated_from_other_announcements(tmp_path, monkeypatch):
    spec = next(s for s in json.loads(CONFIG.read_text()) if s["kind"] == "codex_reset")
    path = subscriptions(tmp_path, spec, {"kind": "announcement", "name": "vendor", "tags": ["美国模型"],
                                          "url": "https://example.org/rss"})
    monkeypatch.setattr(social, "fetch_bytes", lambda *a, **kw: b'{"events":"secret"}')
    payload = rss("https://example.org/event#one", "OpenAI developer day", "Join the product demo")
    monkeypatch.setattr(sources, "fetch_bytes", lambda *a, **kw: payload)
    failed, ok = social.collect(path)
    assert failed.error and "secret" not in failed.error and not failed.items
    post, = ok.items
    assert post.primary and post.event_id.endswith("#one") and not post.urgent
    assert not social.collect(path, urgent_only=True)[1].items


def test_large_changelog_is_date_only_and_never_polled_on_fast_path(tmp_path, monkeypatch):
    spec = next(s for s in json.loads(CONFIG.read_text()) if s["kind"] == "changelog")
    path = subscriptions(tmp_path, spec)
    calls = []

    def fetch(url, **kwargs):
        calls.append((url, kwargs["max_bytes"]))
        return rss("https://developers.openai.com/codex/changelog/#feature", "We've reset all limits")

    monkeypatch.setattr(sources, "fetch_bytes", fetch)
    assert not social.collect(path, urgent_only=True) and not calls
    item, = social.collect(path)[0].items
    assert item.primary and item.url.endswith("#feature") and item.date_only and not item.urgent
    assert calls == [(spec["url"], 6 * 1024 * 1024)]
    spec["max_bytes"] += 1
    assert social.collect(subscriptions(tmp_path, spec))[0].error
    assert len(calls) == 1


def test_daily_author_feed_discards_unrelated_posts(tmp_path, monkeypatch):
    spec = {"name": "个人博客", "kind": "author", "url": "https://example.org/rss", "tags": ["美国模型"]}
    path = subscriptions(tmp_path, spec)
    payload = rss("https://example.org/holiday", "Holiday photos")
    monkeypatch.setattr(sources, "fetch_bytes", lambda *a, **kw: payload)
    result, = social.collect(path)
    assert not result.error and not result.items
    payload = rss("https://example.org/ai/news", "Model update", "We've reset all limits")
    item, = social.collect(path)[0].items
    assert not item.urgent
    with pytest.raises(ValueError, match="Duplicate"):
        social.collect(subscriptions(tmp_path, spec, spec))
