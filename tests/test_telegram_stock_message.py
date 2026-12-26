"""Check summary tables and cards for scheduled Telegram stock reports."""

from dataclasses import replace
from html import unescape

from scripts.qqbot_passive_report import StockDigest
from scripts.telegram_stock_message import _cell_width, render_stock_messages


def _digest(code: str, name: str, **fields) -> StockDigest:
    return replace(
        StockDigest(
            name=name, code=code, action="观望", score="60", trend="震荡",
            conclusion="等待放量确认", quote="当前价 53.30｜涨跌幅 -4.31%",
            technical="MA5 50.72，MA10 50.01，MA20 48.72", latest="最新公告发布",
            sentiment="未提供", earnings="未提供", empty_position="未提供", held_position="未提供",
            guardrail="未提供", watch="未提供", plan="未提供", position="未提供",
            risk="未提供", bullish="未提供", bearish="未提供", sectors="未提供",
        ),
        **fields,
    )


def test_summary_all_codes_and_only_selected_cards_with_safe_html():
    watch = _digest("HK00981", "中芯国际")
    active = _digest("GOOGL", "A&B <C> 📈", action="买入", conclusion="突破 < 100 & 确认")
    summary, details = render_stock_messages(
        [watch, active], {active.code}, report_name="report_20261202.md", report_label="复盘 <港股>",
    )
    assert "复盘 &lt;港股&gt; · 2026-12-02" in summary
    assert "HK00981" in summary and "GOOGL*" in summary
    assert "等待放量确认" not in summary and "HK00981" not in details
    assert "A&amp;B &lt;C&gt;" in details and "📈" not in details
    assert "突破 &lt; 100 &amp; 确认" in details
    assert summary.count("<pre>") == summary.count("</pre>") == 1
    assert details.index("结论") < details.index("指标") < details.index("新闻")
    assert "MA5 50.72，MA10 50.01，MA20 48.72" in details
    assert "最新公告发布" in details


def test_card_has_blank_lines_between_sections_and_line_breaks_between_data_types():
    stock = _digest(
        "300394",
        "天孚通信",
        technical="MA5 50，MA10 49，MA20 48，支撑位 47，压力位 52；均线结构 震荡；量比 1.2",
        quote="收盘51｜涨跌幅1%",
        latest="公司发布公告",
        earnings="等待业绩预告",
        risk="盘后报价未更新",
    )
    _, details = render_stock_messages([stock], {stock.code}, report_name="report_20261204.md")

    assert (
        "观望 · 评分 60 · 震荡\n\n"
        "<b>结论</b>\n等待放量确认\n\n"
        "<b>指标</b>\nMA5 50，MA10 49，MA20 48\n支撑位 47，压力位 52\n"
        "均线结构 震荡\n量比 1.2\n行情　收盘51｜涨跌幅1%\n\n"
        "<b>限制</b>\n盘后报价未更新\n\n"
        "<b>新闻</b>\n动态　公司发布公告\n业绩　等待业绩预告"
    ) in details


def test_mixed_cjk_and_latin_names_align_and_long_name_keeps_entire_code():
    rows = [_digest("HK01377", "中文全称待核实（HK01377）"), _digest("AMD", "AMD")]
    summary, = render_stock_messages(rows, set(), report_name="report_20261202.md")
    table = unescape(summary.partition("<pre>")[2].partition("</pre>")[0]).splitlines()
    positions = [
        [sum(map(_cell_width, line[:index])) for index, ch in enumerate(line) if ch == "│"]
        for line in (table[0], *table[2:])
    ]
    assert positions[0] == positions[1] == positions[2]
    assert "HK01377" in table[2] and "…" in table[2]
    assert "仅摘要" in summary


def test_all_summary_pages_precede_bounded_complete_cards():
    rows = [
        _digest(
            f"{index:06d}", "&公司<研究>" * 30,
            conclusion="&<" * 200, technical="&<" * 200, latest="&<" * 200,
            quote="&<" * 200, earnings="&<" * 200, risk="&<" * 200,
        )
        for index in range(1, 54)
    ]
    selected = {item.code for item in rows[::5]}
    messages = render_stock_messages(rows, selected, report_name="report_20261202.md")
    summary, details = [message for message in messages if "<pre>" in message], [
        message for message in messages if "<pre>" not in message
    ]
    assert len(summary) >= 3 and len(details) > 1
    assert messages == summary + details
    assert all(len(message.encode("utf-16-le")) <= 3800 * 2 for message in messages)
    assert all(sum(item.code in page for page in summary) == 1 for item in rows)
    assert all(sum(item.code in page for page in details) == (item.code in selected) for item in rows)
