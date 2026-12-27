"""Encode and read the embedded JSON shared by the HTML page, SSH sync and chart preview."""

import json


def as_html(template: str, payload: dict) -> str:
    """Single-file page. Never interpolate a name, title or provider response as HTML."""
    data = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    safe = data.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    if template.count("__RESEARCH_JSON__") != 1:
        raise ValueError("Missing or duplicate data placeholder")
    return template.replace("__RESEARCH_JSON__", safe)


def published_snapshot(data: bytes) -> dict:
    """Read the embedded data without executing the dashboard's JavaScript."""
    if not data.startswith(b"<!doctype html>") or not data.rstrip().endswith(b"</html>"):
        raise ValueError("Incomplete or unexpected remote report")
    body, close, _ = data.partition(b'<script id="payload" type="application/json">')[2].partition(b"</script>")
    if not close:
        raise ValueError("Missing dashboard payload")
    payload = json.loads(body)
    if not isinstance(payload, dict) or not payload.get("generated") or not payload.get("assets"):
        raise ValueError("Missing dashboard payload")
    return payload
