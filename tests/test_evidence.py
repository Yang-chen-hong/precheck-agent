"""证据驱动判定的单元测试：定位、置信度校准、人工复核标记。"""

import asyncio

from precheck.assignment.confidence import REVIEW_THRESHOLD, calibrate
from precheck.assignment.report import render_markdown
from precheck.assignment.schemas import (
    CheckReport,
    Coverage,
    Evidence,
    EvidenceSpan,
    ItemType,
    Judgement,
    ReportRow,
    Rubric,
    RubricItem,
    Verdict,
)
from precheck.assignment.verifier import verify_judgements

TEXT = (
    "# 实验报告\n\n"
    "## 3.1 结果分析\n\n"
    "本次实验测得的数据与理论值偏差在 5% 以内。\n\n"
    "## 4 结论\n\n"
    "可以认为模型有效。"
)
QUOTE = "本次实验测得的数据与理论值偏差在 5% 以内。"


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


# ---------------- 要素原子化：复合要求拆成可独立核对的小条 ----------------


def test_split_atoms_拆分并列要素但保留括号内容():
    from precheck.assignment.schemas import split_atoms

    desc = (
        "报告须包含：源文本简介（100 字以内）、译文（不少于 600 字）、"
        "译例分析（至少 5 例，每例给出原文、译文、分析）、总结"
    )
    atoms = split_atoms(desc)
    assert len(atoms) == 4
    assert atoms[0].endswith("（100 字以内）")  # 括号内的"、"不能拆出去
    assert atoms[-1] == "总结"


def test_split_atoms_单字枚举与单一要求不拆():
    from precheck.assignment.schemas import split_atoms

    # "S、O、A、P" 是同一要求的内部结构，拆开会把一条要求变成四条噪声
    assert split_atoms("按 S、O、A、P 四个部分书写病程记录") == []
    assert split_atoms("数据须为原始记录，不得只给处理后的结果") == []


def test_split_atoms_按连词拆出一句话里的并列动作():
    from precheck.assignment.schemas import split_atoms

    atoms = split_atoms("给出 E-R 图，并列出主要表结构。")
    assert atoms == ["给出 E-R 图", "列出主要表结构"]


def test_parse_rubric_把复合要求展开成要素条目():
    from precheck.assignment.schemas import parse_rubric

    raw = {
        "items": [
            {
                "id": "R3",
                "desc": "报告须包含：源文本简介（100 字以内）、译文（不少于 600 字）、总结",
                "type": "content",
                "weight": 4,
                "mandatory": True,
                "source_quote": "报告须包含：源文本简介（100 字以内）、译文（不少于 600 字）、总结。",
            }
        ]
    }
    rubric, dropped = parse_rubric(raw)
    assert not dropped
    assert [item.id for item in rubric.items] == ["R3a", "R3b", "R3c"]
    assert all(item.source_quote.endswith("总结。") for item in rubric.items)


def test_parse_rubric_优先采用模型给出的要素():
    from precheck.assignment.schemas import parse_rubric

    raw = {
        "items": [
            {
                "id": "R2",
                "desc": "不确定度须给出 A 类与 B 类评定，并合成",
                "type": "content",
                "source_quote": "不确定度须给出 A 类与 B 类评定，并合成。",
                "atoms": ["给出 A 类评定", "给出 B 类评定", "两类合成为合成不确定度"],
            }
        ]
    }
    rubric, _ = parse_rubric(raw)
    assert [item.desc for item in rubric.items] == [
        "给出 A 类评定",
        "给出 B 类评定",
        "两类合成为合成不确定度",
    ]


# ---------------- 引文自包含：半句引文补成整句 ----------------


def test_locate_把半句引文扩成整句():
    text = (
        "## 八、结论\n\n"
        "测得 g = 9.79 m/s²，与当地重力加速度理论值 9.794 m/s² 相比，相对误差为 0.04%，\n"
        "实验目的达到。"
    )
    ev = Evidence(item_id="R5", evidence_quote="实验目的达到。", coverage=Coverage.full).locate(text)
    assert "相对误差为 0.04%" in ev.evidence_quote
    assert text[ev.start_offset : ev.end_offset] == ev.evidence_quote


def test_locate_不跨段落扩张():
    text = "第一段结论。\n\n第二段开头。"
    ev = Evidence(item_id="R1", evidence_quote="第二段开头。", coverage=Coverage.full).locate(text)
    assert ev.evidence_quote == "第二段开头。"


# ---------------- 多片段证据：数量类要求不只取一处 ----------------


def test_多片段证据_主片段与其余片段分开存():
    from precheck.assignment.evidence_locator import _merge_entries

    merged = _merge_entries(
        "R3c",
        [
            Evidence(item_id="R3c", evidence_quote=QUOTE, coverage=Coverage.full),
            Evidence(item_id="R3c", evidence_quote="可以认为模型有效。", coverage=Coverage.full),
        ],
    )
    assert merged.evidence_quote == QUOTE
    assert [span.quote for span in merged.spans] == ["可以认为模型有效。"]
    assert merged.coverage is Coverage.full


def test_片段造假同样被拦下():
    evidence = Evidence(
        item_id="R1",
        evidence_quote=QUOTE,
        coverage=Coverage.full,
        spans=[EvidenceSpan(quote="本实验彻底推翻了量子力学。")],
    )
    judgement = calibrate(
        Judgement(item_id="R1", verdict=Verdict.pass_, reason="有分析", model_confidence=0.9),
        evidence,
    )
    out = asyncio.run(
        verify_judgements([(_item(), evidence, judgement)], submission_text=TEXT, use_agent=False)
    )["R1"]
    assert out.verification == "flagged"
    assert "片段" in out.verification_note


# ---------------- 规则作用域：字数要求绑定到自己的章节 ----------------


TRANSLATION = (
    "# 翻译实践报告\n\n"
    "## 一、源文本简介\n\n"
    "源文本选自《经济学人》2024 年一篇关于城市绿地的评论，约 600 词。\n\n"
    "## 二、译文\n\n"
    "城市绿地常被视为生活的装饰，但在气候变暖的背景下，它的作用远不止于此。\n"
)


def test_字数规则绑定自己的章节作用域():
    from precheck.assignment.format_checks import collect_facts, precheck

    quote = "源文本简介（100 字以内）、译文（不少于 600 字）"
    intro = RubricItem(
        id="R3a", desc="源文本简介（100 字以内）", type=ItemType.quantity, source_quote=quote
    )
    translated = RubricItem(
        id="R3b", desc="译文（不少于 600 字）", type=ItemType.quantity, source_quote=quote
    )
    whole = RubricItem(
        id="R2", desc="报告正文不少于 1500 字", type=ItemType.quantity, source_quote="报告正文不少于 1500 字。"
    )
    facts = collect_facts("翻译实践报告.docx", TRANSLATION)
    result = precheck([intro, translated, whole], facts, TRANSLATION)

    assert result["R3a"].coverage is Coverage.full  # 简介 ~45 字 ≤ 100，达标
    assert "源文本简介" in result["R3a"].evidence_location
    assert result["R3b"].coverage is Coverage.partial  # 译文不足 600 字
    assert result["R2"].coverage is Coverage.none  # 全文口径：远不足 1500 字


def test_作用域章节找不到时不拿全文兜底():
    from precheck.assignment.format_checks import collect_facts, precheck

    item = RubricItem(
        id="R9",
        desc="附录说明不超过 200 字",
        type=ItemType.quantity,
        source_quote="附录说明不超过 200 字。",
    )
    facts = collect_facts("翻译实践报告.docx", TRANSLATION)
    # 找不到「附录说明」这一节 → 规则不参与，交回模型；绝不能拿 830 字全文去比 200
    assert "R9" not in precheck([item], facts, TRANSLATION)
