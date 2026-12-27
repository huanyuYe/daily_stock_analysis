"""RSS/Atom field extraction shared by the database service and scheduled readers."""

from __future__ import annotations

from collections.abc import Iterator
from html import unescape
from itertools import islice
import re
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit
from xml.etree import ElementTree as ET


def clean(text: str) -> str:
    """Strip inbound markup and invisible formatting. Renderers escape plain text on output."""
    text = re.sub(r"<[^<>]{1,4096}>", " ", unescape(text))
    text = re.sub(r"[\x00-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2066-\u2069]", " ", text)
    return " ".join(text.split())


_SECRET = re.compile(r"token|password|credential|api[_-]?key|signature|secret|cookie|"
                     r"(?:^|[_-])(?:key|auth|authorization|passwd|sig|session|sessionid)$", re.I)


def canonical_url(url: str) -> str:
    """Keep public article anchors, discard tracking and reject secret-bearing links."""
    if len(url) > 640 or re.search(r'[\s\x00-\x1f\x7f<>"\\]', url):
        return ""
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        if (parts.scheme != "https" or parts.username is not None or parts.port not in (None, 443)
                or host.endswith((".local", ".internal", ".localhost"))
                or not re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", host)):
            return ""
        params = []
        for name, value in parse_qsl(parts.query, keep_blank_values=True):
            if _SECRET.search(name):
                return ""
            if not name.lower().startswith(("utm_", "fbclid", "gclid")):
                params.append((name, value))
        if any(_SECRET.search(name) for name in re.findall(r"([\w-]+)=", unquote(parts.fragment))):
            return ""
        canonical = urlunsplit((parts.scheme, host, parts.path, urlencode(params), parts.fragment))
        return canonical if len(canonical) <= 640 else ""
    except ValueError:
        return ""


class _NoDTD(ET.TreeBuilder):
    def doctype(self, name, pubid, system):
        raise ValueError("RSS/Atom feeds must not declare a DTD")


def _text(node: ET.Element, *fields: str) -> str:
    for field in fields:
        found = node.find(f"./{{*}}{field}")
        if found is not None:
            text = "".join(found.itertext()).strip()
            if text:
                return text
    return ""


def iter_feed(content: bytes, limit: int, *, prefer_updated: bool = False) -> Iterator[tuple[str, str, str, str]]:
    """Yield title, summary, link and source timestamp. Leave policy to callers."""
    try:
        root = ET.fromstring(content, parser=ET.XMLParser(target=_NoDTD()))
    except (ET.ParseError, LookupError) as exc:
        raise ValueError("invalid RSS/Atom feed") from exc

    kind = root.tag.rsplit("}", 1)[-1].lower()
    if kind == "rss":
        for node in islice(root.iterfind("./{*}channel/{*}item"), limit):
            link = _text(node, "link")
            guid = node.find("./{*}guid")
            if not link and guid is not None and guid.get("isPermaLink", "true").lower() != "false":
                value = (guid.text or "").strip()
                if value.lower().startswith(("https://", "http://")):
                    link = value
            published = _text(node, "pubDate", "published", "date")
            updated = _text(node, "updated") if prefer_updated else ""
            yield (_text(node, "title"), _text(node, "encoded", "description", "summary"), link, updated or published)
    elif kind == "feed":
        timestamps = ("updated", "published") if prefer_updated else ("published", "updated")
        for node in islice(root.iterfind("./{*}entry"), limit):
            link = next((el.get("href").strip() for el in node.iterfind("./{*}link")
                         if (el.get("rel") or "alternate").lower() == "alternate" and el.get("href")), "")
            yield (_text(node, "title"), _text(node, "summary", "content"), link, _text(node, *timestamps))
    else:
        raise ValueError("unsupported feed format; expected RSS or Atom")
