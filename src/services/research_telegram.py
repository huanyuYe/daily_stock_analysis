"""A private, phone-sized comparison of the research dashboard's paired windows."""

from __future__ import annotations

from collections import Counter
from datetime import date, datetime
from functools import lru_cache
from io import BytesIO
import math
from zoneinfo import ZoneInfo

from PIL import Image, ImageDraw, ImageFont

from src.services.research_market import valid_code
from src.services.research_selection import BUCKETS


MARKETS = {"cn": "A 股", "hk": "港股", "us": "美股"}
_INK, _MUTED = "#112e40", "#506679"
_TEAL, _ORANGE = "#007768", "#b65b19"


def _pct(v):
    return f"{v:+.2f}%" if abs(v) >= .005 else "0.00%"


def _date(s):
    return date.fromisoformat(s).strftime("%m/%d")


def _caption(payload, test):
    cutoff = payload["dates"]
    watch = [a for a in payload["assets"] if a["scope"] == "watch"]
    active = {x["code"] for x in watch}
    fresh = [x for x in watch if x["fresh"] and x["day"] == cutoff[x["market"]]]
    ma = sum(all((x.get(f"ma{n}") or 0) > 0 for n in (5, 10, 20)) for x in fresh)
    status = payload["columns"].index("status")
    action = payload["columns"].index("action")
    events = payload["actions"]
    outcomes = Counter(e[action] for e in events if e[status] == "ok")
    slots = {}
    seen = set()
    for item in payload["picks"]:
        market, bucket, code = item["market"], item["bucket"], item["code"]
        if (market not in MARKETS or bucket not in BUCKETS or item["day"] != cutoff[market]
                or code in active or code in seen or not valid_code(code, market) or (market, bucket) in slots):
            raise ValueError("Unexpected research candidate")
        seen.add(code)
        slots[market, bucket] = code.removeprefix("HK") if market == "hk" else code

    lines = [("【测试】" if test else "") + "研究看板 · 历史模拟"]
    ranked = [(r["strategy"] - r["matched"], m) for m, r in payload["rotation"].items() if r["n"]]
    if ranked:
        delta, market = max(ranked)
        if delta >= .005:
            lines.append(f"{MARKETS[market]}分层选股领先同仓位随机组合 {delta:.2f} 个百分点，"
                         f"最大回撤 {abs(payload['rotation'][market]['drawdown']):.2f}%。")
        else:
            lines.append("有可比数据的市场中，分层选股均未跑赢同仓位随机组合。")
    lines += ["", f"名单外候选 · {len(seen)} 只", "顺序为 A 股 / 港股 / 美股"]
    for bucket in BUCKETS:
        label = "跨行业" if bucket == "跨行业探索" else bucket
        lines.append(label.ljust(4, "　") + "　" + " / ".join(slots.get((m, bucket), "—") for m in MARKETS))
    if seen:
        lines.append("跟踪 5 个交易日，仅供观察。")

    lines += ["", f"信号回放 · {sum(outcomes.values()):,} / {len(events):,} 条可评估",
              f"买入 {outcomes['buy']} · 加仓 {outcomes['add']} · 减仓 {outcomes['reduce']:,} · 卖出 {outcomes['sell']}",
              "", "行情截至 " + " · ".join(f"{name} {_date(cutoff[m])}" for m, name in MARKETS.items()),
              f"观察 {len(watch)} 只，行情更新 {len(fresh)} 只，均线齐全 {ma} 只。"]
    for m, name in MARKETS.items():
        latest = max((a.get("last_observed") or "" for a in watch if a["market"] == m), default="")
        if latest and latest < cutoff[m]:
            lines.append(f"{name}最近信号为 {_date(latest)}，之后缺记录。")
    if any(r.get("mixed_basis") for r in payload["rotation"].values()):
        lines.append("部分组合的复权口径不同，结果仅供参考。")
    return "\n".join(lines)


@lru_cache(maxsize=48)
def _font(size, face):
    fonts = {
        "cn": ("wqy-zenhei.ttc", "NotoSansCJK-Regular.ttc", "Hiragino Sans GB.ttc", "msyh.ttc"),
        "bold": ("DejaVuSans-Bold.ttf", "Arial Bold.ttf", "arialbd.ttf"),
        "num": ("DejaVuSans.ttf", "Arial.ttf", "arial.ttf"),
    }
    for name in fonts[face]:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    raise RuntimeError("Research charts require a Chinese font and DejaVu Sans or Arial")


def _validate_series(payload):
    """Use a common scale and never silently substitute unmatched random returns."""
    if set(payload["rotation"]) != set(MARKETS) or set(payload["dates"]) != set(MARKETS):
        raise ValueError("Expected three research markets")
    extent = 0
    for m, r in payload["rotation"].items():
        curve = r["curve"]
        if len(curve) != r["n"] or len(r["gaps"]) != r["missing"]:
            raise ValueError("Incomplete research series")
        if not curve:
            continue
        end = date.fromisoformat(payload["dates"][m])
        prev = date.fromisoformat(curve[0]["entry_day"])
        for i, row in enumerate(curve):
            day = date.fromisoformat(row["day"])
            if day > end or day < prev or (i and day == prev):
                raise ValueError("Out-of-order dates in research series")
            prev = day
            for key in ("strategy", "matched"):
                value = row[key]
                if not math.isfinite(value):
                    raise ValueError("Non-finite research returns")
                extent = max(extent, abs(value))
        if not math.isfinite(r["drawdown"]) or any(curve[-1][k] != r[k] for k in ("strategy", "matched")):
            raise ValueError("Research totals disagree with plotted returns")
    return max(5, math.ceil(extent / 5) * 5)


def _segments(curve, gaps, key):
    """Resume wealth at the next valid entry without interpolating skipped windows."""
    previous = curve[0]["entry_day"]
    segment = [(previous, 0.0)]
    for row in curve:
        if any(previous <= gap < row["entry_day"] for gap in gaps):
            yield segment
            segment = [(row["entry_day"], segment[-1][1])]
        segment.append((row["day"], row[key]))
        previous = row["day"]
    yield segment


def render_research_photo(payload, *, test=False):
    """Return inline PNG and plain caption. Only aggregate paths and candidates leave the host."""
    extent = _validate_series(payload)
    stamp = datetime.fromisoformat(payload["generated"])
    if stamp.utcoffset() is None:
        raise ValueError("Missing snapshot timezone")
    stamp = stamp.astimezone(ZoneInfo("Asia/Shanghai"))
    caption = _caption(payload, test)
    width, height, scale = 1200, 1690, 2
    img = Image.new("RGB", (width * scale, height * scale), "white")
    draw = ImageDraw.Draw(img)

    def text(x, y, value, size, color=_INK, face="cn", align="l", strong=False, max_width=None):
        font = _font(size * scale, face)
        if max_width and draw.textlength(value, font=font) > max_width * scale:
            font = _font(int(font.size * max_width * scale / draw.textlength(value, font=font)), face)
        draw.text((x * scale, y * scale), value, fill=color, font=font,
                  anchor=align + "m", stroke_width=scale if strong else 0)

    def line(points, color, weight):
        draw.line([(round(x * scale), round(y * scale)) for x, y in points],
                  fill=color, width=weight * scale, joint="curve")

    def box(left, top, right, bottom, color, radius=0):
        draw.rounded_rectangle(tuple(v * scale for v in (left, top, right, bottom)),
                               radius=radius * scale, fill=color)

    box(0, 0, width, 244, _INK)
    text(55, 50, "DSA    /    RESEARCH", 32, "#90e3d6", "bold")
    text(1145, 50, stamp.strftime("%Y.%m.%d   %H:%M"), 33, "#e0edf1", "num", "r")
    text(54, 130, "三地选股回测", 68, "white", strong=True)
    if test:
        box(498, 93, 621, 158, "#b5f4e5", 14)
        text(559, 127, "测试", 36, _INK, align="m", strong=True)
    text(1145, 129, "5 日轮换  /  累计收益", 40, "white", align="r")
    for x, color, name in ((56, "#52dcc3", "分层选股"), (430, "#ffb16f", "同仓位随机组合")):
        line([(x, 205), (x + 65, 205)], color, 9)
        text(x + 88, 205, name, 36, "white")
    text(1145, 205, "历史模拟", 34, "#b9ccd6", align="r")

    for index, (m, label) in enumerate(MARKETS.items()):
        r = payload["rotation"][m]
        y = 244 + index * 442
        if index:
            line([(53, y), (1147, y)], "#c5d4df", 3)
        text(53, y + 64, label, 54, strong=True)
        if not r["curve"]:
            text(600, y + 211, "暂无可比较的完整窗口", 42, _MUTED, align="m")
            continue
        curve = r["curve"]
        delta = r["strategy"] - r["matched"]
        text(212, y + 65, _pct(r["strategy"]), 56, _TEAL, "bold", max_width=285)
        text(530, y + 65, _pct(r["matched"]), 50, _ORANGE, "bold", max_width=260)
        change = ("领先" if delta > 0 else "落后") + f" {abs(delta):.2f} 个百分点"
        text(1147, y + 65, change if abs(delta) >= .005 else "持平", 36, _INK, align="r", max_width=341)
        first, last = date.fromisoformat(curve[0]["entry_day"]), date.fromisoformat(curve[-1]["day"])
        left, right = 146, 1132
        mid = y + 226
        for value in (extent, 0, -extent):
            h = mid - 103 * value / extent
            text(left - 24, h, f"{value}%", 30, _MUTED, "num", "r", max_width=110)
            line([(left, h), (right, h)], "#a7bdcb" if not value else "#e0e8ec", 2)
        gaps = {g["day"] for g in r["gaps"]}

        def position(day):
            return left + (right - left) * (date.fromisoformat(day) - first).days / max(1, (last - first).days)

        for key, color, weight in (("matched", _ORANGE, 6), ("strategy", _TEAL, 9)):
            for segment in _segments(curve, gaps, key):
                line([(position(day), mid - value * 103 / extent) for day, value in segment], color, weight)
            x, h = right, mid - r[key] * 103 / extent
            box(x - 10, h - 10, x + 10, h + 10, color, 10)
        text(left, y + 382, f"{first:%Y/%m/%d} – {last:%Y/%m/%d}", 31, _MUTED, "num")
        text(1147, y + 382, f"{r['n']} 期  ·  缺 {r['missing']} 期  ·  最大回撤 {r['drawdown']:.2f}%",
             34, _MUTED, align="r", max_width=588)

    box(0, 1570, width, height, "#eaf2f4")
    text(54, 1630, f"单边成本 {payload['cost'] / 100:.2f}%　缺失期跳过　按当前样本回测，存在选择偏差",
         34, _MUTED, max_width=1092)
    out = BytesIO()
    img.resize((width, height), Image.Resampling.LANCZOS).save(out, "PNG")
    return out.getvalue(), caption
