"""流水线：解析 → 抽取 → 定位 → 判定 → 报告。

对外只暴露 `run_check` 一个协程，便于 Skill、CLI、评测脚本三处复用同一套逻辑。
"""

from __future__ import annotations

import logging
import pathlib
import re
import uuid
from dataclasses import dataclass, field
from typing import Any

from .evidence_locator import locate_evidence
from .format_checks import collect_facts, precheck, split_sections
from .judge import judge_items
from .report import render_markdown
from .requirement_extractor import extract_requirement
from .schemas import (
    CheckReport,
    Coverage,
    Evidence,
    EvidenceSpan,
    Judgement,
    ReportRow,
    Rubric,
    RubricItem,
    Verdict,
    contiguous_quote,
)

logger = logging.getLogger(__name__)

_QUANTITY = re.compile(r"(?:至少|不少于|不低于)\s*(\d+)\s*(?:处|例|次|条|篇|个|组|项)")

from .parsers import DocumentParseError, parse_document, supported_suffixes

# 兼容旧调用方：`from .pipeline import SUPPORTED_SUFFIXES`
SUPPORTED_SUFFIXES = supported_suffixes()


@dataclass
class CheckResult:
    """一次检查的完整产物，供报告、记忆闭环与评测共同使用。"""

    report: CheckReport
    markdown: str
    rubric: Rubric
    evidence: dict[str, Evidence] = field(default_factory=dict)
    judgements: dict[str, Judgement] = field(default_factory=dict)
    dropped_items: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """评测脚本用的扁平结构：每条一行。"""
        return {
            "assignment_id": self.report.assignment_id,
            "submission_name": self.report.submission_name,
            "deadline": self.rubric.deadline,
            "rows": [
                {
                    "item_id": row.item.id,
                    "desc": row.item.desc,
                    "type": row.item.type.value,
                    "weight": row.item.weight,
                    "mandatory": row.item.mandatory,
                    "source_quote": row.item.source_quote,
                    "coverage": row.evidence.coverage.value,
                    "evidence_quote": row.evidence.evidence_quote,
                    "evidence_location": row.evidence.evidence_location,
                    "document": row.evidence.document,
                    "page": row.evidence.page,
                    "section": row.evidence.section,
                    "start_offset": row.evidence.start_offset,
                    "end_offset": row.evidence.end_offset,
                    "verdict": row.judgement.verdict.value,
                    "reason": row.judgement.reason,
                    "fix_suggestion": row.judgement.fix_suggestion,
                    "confidence": row.judgement.confidence,
                    "confidence_parts": row.judgement.confidence_parts,
                    "needs_review": row.judgement.needs_review,
                    "review_reason": row.judgement.review_reason,
                    "source": row.judgement.source,
                    "verification": row.judgement.verification,
                    "verified_by": row.judgement.verified_by,
                    "verification_note": row.judgement.verification_note,
                }
                for row in self.report.rows
            ],
            "dropped_items": self.dropped_items,
        }


async def run_check(
    requirement_text: str,
    submission_text: str,
    *,
    submission_name: str = "submission",
    assignment_id: str | None = None,
) -> CheckResult:
    """跑完整条检查链路。

    Args:
        requirement_text: 要求文档正文。
        submission_text: 学生稿件正文。
        submission_name: 用于报告标题与记忆键。
        assignment_id: 不传则自动生成（用于提醒去重）。

    Returns:
        CheckResult（含报告 Markdown 与结构化数据）。

    Raises:
        RequirementExtractionError: 要求抽取失败。
        DocumentParseError: 稿件为空。
    """
    if not (submission_text or "").strip():
        raise DocumentParseError("稿件正文为空，无法检查（扫描件请先做 OCR）")

    aid = assignment_id or uuid.uuid4().hex[:8]

    rubric, dropped = await extract_requirement(requirement_text)
    logger.info("抽取完成：%d 条要求，deadline=%r", len(rubric.items), rubric.deadline)

    return await evaluate_with_rubric(
        rubric,
        submission_text,
        submission_name,
        assignment_id=aid,
        dropped=dropped,
    )


async def evaluate_with_rubric(
    rubric: Rubric,
    submission_text: str,
    submission_name: str,
    *,
    assignment_id: str,
    dropped: list[dict[str, Any]] | None = None,
) -> CheckResult:
    """用已有 rubric 检查一份稿件（不重新抽取）。

    为什么单独提供这个入口：教师端批量检查时，要求文档只抽一次、全班复用同一份 rubric ——
    省掉 N-1 次抽取调用，也保证每份稿子按同样的条目编号比较（否则编号漂移没法横向统计）。
    """
    # 文件名与字数不在正文里，但"命名规范""不少于 N 字"这类要求要靠它们判断。
    # 作为元信息拼在正文前面：定位与引文校验都用这份 context，引文仍然可核对。
    document_context = _with_metadata(submission_text, submission_name)

    evidence = await locate_evidence(rubric.items, document_context)
    located = sum(1 for item in evidence.values() if item.coverage.value != "none")
    logger.info("定位完成：%d/%d 条找到证据", located, len(evidence))

    # 可数事实（文件名、字数）不交给模型：代码直接算，覆盖模型的判定
    facts = collect_facts(submission_name, submission_text)
    computed = precheck(rubric.items, facts, submission_text)
    for item_id, evidence_item in computed.items():
        evidence[item_id] = evidence_item
    logger.info("确定性前置检查覆盖 %d 条（文件名/字数/章节/公式等）", len(computed))

    # 判定前先把证据坐实：引文补全整句、补上「文件 · 章节 · 字符偏移」，
    # 数量类要求再补一节正文。判定器看到的必须是判定所需的全部证据 ——
    # 半句引文/单个例证都会让"写了 5 例"被读成"只写了 1 例"。
    for item in rubric.items:
        evidence_item = evidence[item.id]
        # 规则通道的引文是为可读性拼的（"章节：正文" / 多行用 / 连接），原文里不连续；
        # 统一回退到连续片段，保证报告里每条引文都能逐字核对（幻觉率口径）。
        if evidence_item.evidence_quote:
            fixed = contiguous_quote(document_context, evidence_item.evidence_quote)
            if fixed != evidence_item.evidence_quote:
                evidence_item = evidence_item.model_copy(update={"evidence_quote": fixed})
        evidence_item = evidence_item.locate(submission_text, submission_name)
        scope = _scope_span(item, evidence_item, submission_text)
        if scope is not None:
            evidence_item = evidence_item.model_copy(
                update={"spans": [*evidence_item.spans, scope]}
            )
        evidence[item.id] = evidence_item

    pairs = [(item, evidence[item.id]) for item in rubric.items]
    judgements = await judge_items(pairs)

    # 确定性条目的判定直接采用规则结果：能算的事实不再让模型复判，
    # 避免出现「证据明明在、还被判部分达标」的噪声。
    verdict_of = {
        Coverage.full: Verdict.pass_,
        Coverage.partial: Verdict.partial,
        Coverage.none: Verdict.missing,
    }
    for item_id, evidence_item in computed.items():
        verdict = verdict_of[evidence_item.coverage]
        judgements[item_id] = Judgement(
            item_id=item_id,
            verdict=verdict,
            reason=f"规则判定：{evidence_item.evidence_location or '确定性检查'}",
            fix_suggestion="" if verdict is Verdict.pass_ else "按规则检查结果补齐/修正（见证据位置）",
            source="rule",
        )

    # 证据驱动：把引文坐实到「文件 · 章节 · 字符偏移」，再按三路信号校准置信度。
    # 低于门槛或证据不足的条目标记 needs_review，报告里单列，不混进自动结论。
    from .confidence import calibrate

    rows: list[ReportRow] = []
    rule_agrees_map: dict[str, bool | None] = {}
    for item in rubric.items:
        located = evidence[item.id]
        rule_item = computed.get(item.id)
        rule_agrees = None
        if rule_item is not None:
            rule_agrees = verdict_of[rule_item.coverage] is judgements[item.id].verdict
        rule_agrees_map[item.id] = rule_agrees
        judgement = calibrate(judgements[item.id], located, rule_agrees=rule_agrees)
        judgements[item.id] = judgement
        rows.append(ReportRow(item=item, evidence=located, judgement=judgement))

    # 交叉验证：在判定器之外再当一次"第二判官"，只降级不翻案。
    # 引文造假、覆盖度与判定不自洽、规则通道冲突一律转人工复核，
    # 避免一条看起来很确定的错判直接进报告。
    # 核验用 document_context 而不是裸正文：定位阶段看的就是它（文件头元信息在里面），
    # 用裸正文核验会把"文件名/字数"这类证据误判成编造。
    from .verifier import verify_judgements

    verified = await verify_judgements(
        [(row.item, row.evidence, row.judgement) for row in rows],
        submission_text=document_context,
        rule_agrees=rule_agrees_map,
    )
    rows = [
        ReportRow(item=row.item, evidence=row.evidence, judgement=verified[row.item.id])
        for row in rows
    ]
    judgements = {row.item.id: row.judgement for row in rows}

    report = CheckReport(
        assignment_id=assignment_id,
        submission_name=submission_name,
        rows=rows,
        dropped_items=dropped or [],
        rubric=rubric,
    )

    return CheckResult(
        report=report,
        markdown=render_markdown(report),
        rubric=rubric,
        evidence=evidence,
        judgements=judgements,
        dropped_items=dropped or [],
    )


def _scope_span(
    item: RubricItem, evidence: Evidence, text: str, limit: int = 800
) -> EvidenceSpan | None:
    """数量类要求（"至少 3 处/5 例"）：把所在章节正文补成一条证据片段。

    只看一句引文时，判定器会把"写了 5 例"读成"只写了 1 例"，一律判部分达标。
    补上整节正文后，数量够不够由判定器自己数，不引入"按关键词计数"的规则误判。
    """
    if not _QUANTITY.search(item.desc or "") or not evidence.section:
        return None
    body = split_sections(text).get(evidence.section)
    if not body:
        return None
    block = body.strip()[:limit]
    if not block or block == evidence.evidence_quote:
        return None
    if text.find(block) < 0:
        # 片段必须能在原文里逐字定位，否则宁可不要（不能给验证环节制造假引文）
        return None
    return EvidenceSpan(
        quote=block,
        location=f"章节「{evidence.section}」正文",
        coverage=evidence.coverage,
    )


def _with_metadata(submission_text: str, submission_name: str) -> str:
    """把文件名与字数作为元信息拼进正文。

    为什么需要：像"文件命名为 学号_姓名_报告.docx""正文不少于 2000 字"这类要求，
    依据不在正文段落里，只在文件名和字数量上。不告诉模型，它只能瞎猜——
    实测中这类条目是错判的主要来源。
    """
    from .format_checks import count_chars

    chars = count_chars(submission_text)
    header = f"【提交文件信息】文件名：{submission_name}；正文约 {chars} 字"
    return f"{header}\n\n{submission_text}"


__all__ = ["run_check", "CheckResult", "parse_document", "DocumentParseError"]
