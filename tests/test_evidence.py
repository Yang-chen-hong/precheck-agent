"""证据驱动判定的单元测试：定位、置信度校准、人工复核标记。"""

from precheck.assignment.confidence import REVIEW_THRESHOLD, calibrate
from precheck.assignment.report import render_markdown
from precheck.assignment.schemas import (
    CheckReport,
    Coverage,
    Evidence,
    ItemType,
    Judgement,
    ReportRow,
    Rubric,
    RubricItem,
    Verdict,
)

TEXT = (
    "# 实验报告\n\n"
    "## 3.1 结果分析\n\n"
    "本次实验测得的数据与理论值偏差在 5% 以内。\n\n"
    "## 4 结论\n\n"
    "可以认为模型有效。"
)


def _item(item_id: str = "R1") -> RubricItem:
    return RubricItem(
        id=item_id,
        desc="须包含结果分析",
        type=ItemType.content,
        weight=4,
        mandatory=True,
        source_quote="须包含结果分析",
    )


def test_locate_fills_offsets_and_section():
    ev = Evidence(
        item_id="R1",
        evidence_quote="本次实验测得的数据与理论值偏差在 5% 以内。",
        coverage=Coverage.full,
    ).locate(TEXT, "report.md")

    assert ev.document == "report.md"
    assert ev.start_offset is not None and ev.end_offset is not None
    assert TEXT[ev.start_offset : ev.end_offset] == ev.evidence_quote
    assert "结果分析" in ev.section
    assert ev.page is None  # 没有分页符就不猜页码


def test_locate_page_from_form_feed():
    paged = "第一页内容\f第二页内容\n## 结果\n第二页的结论"
    ev = Evidence(item_id="R1", evidence_quote="第二页的结论", coverage=Coverage.full).locate(paged, "a.pdf")
    assert ev.page == 2


def test_locate_missing_quote_keeps_no_offsets():
    ev = Evidence(item_id="R1", evidence_quote="原文里没有这句话", coverage=Coverage.full).locate(TEXT, "report.md")
    assert ev.start_offset is None
    assert ev.section == ""


def test_contiguous_quote_落回原文的连续片段():
    from precheck.assignment.schemas import contiguous_quote

    joined = "3.1 结果分析：本次实验测得的数据与理论值偏差在 5% 以内。 / 可以认为模型有效。"
    out = contiguous_quote(TEXT, joined)
    assert out in TEXT  # 拼接引文在原文里不连续，必须退化成一个真实片段
    assert "本次实验测得" in out

    keep = contiguous_quote(TEXT, "原文里没有这句")
    assert keep == "原文里没有这句"  # 找不到就原样保留，交给核验判假


def test_calibrate_rule_missing_is_confident():
    ev = Evidence(item_id="R1", coverage=Coverage.none)
    judgement = Judgement(
        item_id="R1", verdict=Verdict.missing, reason="规则判定：未找到", source="rule"
    )
    out = calibrate(judgement, ev)
    assert out.confidence >= REVIEW_THRESHOLD
    assert out.needs_review is False


def test_calibrate_pass_without_evidence_needs_review():
    ev = Evidence(item_id="R1", coverage=Coverage.none)
    judgement = Judgement(
        item_id="R1", verdict=Verdict.pass_, reason="看起来没问题", model_confidence=0.95
    )
    out = calibrate(judgement, ev)
    assert out.needs_review is True
    assert "没有找到任何证据" in out.review_reason


def test_calibrate_rule_conflict_needs_review():
    ev = Evidence(
        item_id="R1", evidence_quote="数据偏差 5%", coverage=Coverage.full
    ).locate(TEXT, "report.md")
    judgement = Judgement(
        item_id="R1", verdict=Verdict.partial, reason="写了一半", model_confidence=0.8
    )
    out = calibrate(judgement, ev, rule_agrees=False)
    assert out.needs_review is True
    assert "不一致" in out.review_reason


def test_report_render_includes_confidence_and_review_section():
    ev = Evidence(item_id="R1", coverage=Coverage.none)
    judgement = calibrate(
        Judgement(item_id="R1", verdict=Verdict.pass_, reason="嗯", model_confidence=0.9), ev
    )
    report = CheckReport(
        assignment_id="t",
        submission_name="report.md",
        rows=[ReportRow(item=_item(), evidence=ev, judgement=judgement)],
        rubric=Rubric(items=[_item()]),
    )
    md = render_markdown(report)
    assert "| 编号 | 要求 | 判定 | 置信度 | 证据定位 | 修改建议 |" in md
    assert "建议人工复核" in md
