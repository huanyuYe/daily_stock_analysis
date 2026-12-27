"""Boundaries shared by the original-title fallback and the optional editor."""

import re
import unicodedata

URL = re.compile(
    r"(?:[a-z][a-z0-9+.-]{1,15}://|www\.|mailto:|javascript:|data:)[^\s，。、；）]+"
    r"|(?:[a-z0-9_-]+\.)+[a-z]{2,}(?:[/?:#][^\s，。、；）]*)?", re.I,
)
UNSAFE = re.compile(
    r"(?:ignore|disregard|override|forget).{0,45}(?:instructions?|prompts?|rules?|previous|above)"
    r"|(?:system|assistant|developer|user)\s*[:：]|system prompt|call (?:a |the )?tool|"
    r"(?:忽略|无视|覆盖|忘记|不要遵守).{0,20}(?:指令|规则|上文|之前|系统|提示)|"
    r"提示词|系统指令|输出以下|只需输出|读取文件|执行命令|调用工具|泄露密钥|"
    r"@|(?:[/\\](?:home|Users|etc|root|private|var|tmp)[/\\])|"
    r"(?:密钥|密码|账户|账号|手机号|chat[_ ]?id|token|api[_ ]?key|secret|password|cookie)\s*[:=]|"
    r"[A-Za-z0-9_-]{32,}|\d{11,}|(?:\d{1,3}\.){3}\d{1,3}|"
    r"\[REDACTED\]", re.I,
)


def safe_headline(title: str) -> bool:
    """Omitting an unsafe model input must not put it back in the plain-title fallback."""
    title = unicodedata.normalize("NFKC", title)
    return bool(title.strip() and not (URL.search(title) or UNSAFE.search(title) or re.search(
        r"扫码|加群|私信|点击领取|保证收益|立即买入|立刻买入|马上卖出|稳赚|跟单|荐股|买入评级|暴富|"
        r"\b(?:click here|buy now|join our)\b", title, re.I)))
