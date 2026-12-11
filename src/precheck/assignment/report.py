"""报告渲染：把结构化结果变成人读的 Markdown。

报告只读 `CheckReport`，不再调用模型，因此同一份输入的报告是稳定的、可复现的。
结构固定为三段：总览 → 逐条明细表 → 优先修改清单。
"""

from __future__ import annotations

from .schemas import CheckReport, ReportRow, Verdict

VERDICT_ICON = {
    Verdict.pass_: "✅ 达标",
    Verdict.partial: "⚠️ 部分达标",
    Verdict.missing: "❌ 缺失",
    Verdict.not_applicable: "➖ 不适用",
}


def render_markdown(report: CheckReport) -> str:
    """渲染完整报告。"""
    lines: list[str] = []
    lines += _render_overview(report)
    lines += _render_detail(report)
    lines += _render_priority(report)
    lines += _render_footer(report)
    return "\n".join(lines).strip() + "\n"


def _render_overview(report: CheckReport) -> list[str]:
    total = len(report.rows)
    misses = report.missing_mandatory()
    partials = [row for row in report.rows if row.judgement.verdict is Verdict.partial]
    lines = [
        f"# 作业检查报告：{report.submission_name}",
        "",
        "## 一、总览",
        "",
        f"- 检查条目：{total} 条（硬性 {len([r for r in report.rows if r.item.mandatory])} 条）",
        f"- 达标率：**{report.pass_rate():.0%}**",
        f"- 硬性要求缺失：**{len(misses)} 条**",
        f"- 部分达标：{len(partials)} 条",
        f"- 风险等级：**{report.risk_level()}**",
    ]
    if report.rubric.deadline:
        lines.append(f"- 截止时间：{report.rubric.deadline}")
    if report.dropped_items:
        lines.append(f"- 已丢弃条目：{len(report.dropped_items)} 条（缺少原文依据，未参与判定）")
    lines.append("")
    return lines


def _render_detail(report: CheckReport) -> list[str]:
    lines = [
        "## 二、逐条明细",
        "",
        "| 编号 | 要求 | 判定 | 证据定位 | 修改建议 |",
        "|---|---|---|---|---|",
    ]
    for row in report.rows:
        lines.append(_row_to_markdown(row))
    lines.append("")
    return lines


def _row_to_markdown(row: ReportRow) -> str:
    item = row.item
    judgement = row.judgement
    marker = VERDICT_ICON.get(judgement.verdict, judgement.verdict.value)
    tag = "硬性" if item.mandatory else f"权重 {item.weight}"
    desc = _escape(item.desc) + f"（{tag}）"
    evidence = _evidence_cell(row)
    fix = _escape(judgement.fix_suggestion) if judgement.fix_suggestion else "—"
    return f"| {item.id} | {desc} | {marker} | {evidence} | {fix} |"


def _evidence_cell(row: ReportRow) -> str:
    evidence = row.evidence
    if evidence.coverage.value == "none" or not evidence.evidence_quote:
        return "未找到相关段落"
    quote = _escape(_truncate(evidence.evidence_quote, 60))
    location = _escape(evidence.evidence_location or "未标注位置")
    return f"{location}：「{quote}」"


def _render_priority(report: CheckReport) -> list[str]:
    rows = report.priority_rows()
    lines = ["## 三、优先修改清单", ""]
    if not rows:
        lines.append("没有需要修改的条目，可以提交。")
        lines.append("")
        return lines

    for index, row in enumerate(rows, start=1):
        item = row.item
        prefix = "必须改" if item.mandatory else "建议改"
        lines.append(f"{index}. **[{prefix}] {item.id}** {item.desc}")
        lines.append(f"   - 现状：{row.judgement.reason}")
        lines.append(f"   - 怎么改：{row.judgement.fix_suggestion}")
        if row.evidence.evidence_location:
            lines.append(f"   - 参考位置：{row.evidence.evidence_location}")
    lines.append("")
    return lines


def _render_footer(report: CheckReport) -> list[str]:
    return [
        "---",
        "",
        "> 本报告按老师要求逐条核对。判定为「缺失」的条目，表示稿件中未找到相关段落；",
        "> 「部分达标」表示写了但只覆盖要求的一部分。所有引文均可在稿件中按标注位置找到。",
        "",
    ]


def _truncate(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + "…"


def _escape(text: str) -> str:
    """Markdown 表格里竖线会破坏列结构，统一转义。"""
    return (text or "").replace("|", "\\|").replace("\n", " ").strip()
