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
from .format_checks import collect_facts, precheck
from .judge import judge_items
from .report import render_markdown
from .requirement_extractor import extract_requirement
from .schemas import CheckReport, Evidence, Judgement, ReportRow, Rubric

logger = logging.getLogger(__name__)

SUPPORTED_SUFFIXES = {".md", ".txt", ".docx", ".pdf"}


class DocumentParseError(RuntimeError):
    """文档解析失败（格式不支持 / 扫描件无文字层）。"""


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
                    "verdict": row.judgement.verdict.value,
                    "reason": row.judgement.reason,
                    "fix_suggestion": row.judgement.fix_suggestion,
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

    # 文件名与字数不在正文里，但"命名规范""不少于 N 字"这类要求要靠它们判断。
    # 作为元信息拼在正文前面：定位与引文校验都用这份 context，引文仍然可核对。
    document_context = _with_metadata(submission_text, submission_name)

    evidence = await locate_evidence(rubric.items, document_context)
    located = sum(1 for item in evidence.values() if item.coverage.value != "none")
    logger.info("定位完成：%d/%d 条找到证据", located, len(evidence))

    # 可数事实（文件名、字数）不交给模型：代码直接算，覆盖模型的判定
    facts = collect_facts(submission_name, submission_text)
    for item_id, computed in precheck(rubric.items, facts, submission_text).items():
        evidence[item_id] = computed
    deterministic = len(precheck(rubric.items, facts, submission_text))
    logger.info("确定性前置检查覆盖 %d 条（文件名/字数）", deterministic)

    pairs = [(item, evidence[item.id]) for item in rubric.items]
    judgements = await judge_items(pairs)

    rows = [
        ReportRow(item=item, evidence=evidence[item.id], judgement=judgements[item.id])
        for item in rubric.items
    ]
    report = CheckReport(
        assignment_id=aid,
        submission_name=submission_name,
        rows=rows,
        dropped_items=dropped,
        rubric=rubric,
    )

    return CheckResult(
        report=report,
        markdown=render_markdown(report),
        rubric=rubric,
        evidence=evidence,
        judgements=judgements,
        dropped_items=dropped,
    )


def _with_metadata(submission_text: str, submission_name: str) -> str:
    """把文件名与字数作为元信息拼进正文。

    为什么需要：像"文件命名为 学号_姓名_报告.docx""正文不少于 2000 字"这类要求，
    依据不在正文段落里，只在文件名和字数量上。不告诉模型，它只能瞎猜——
    实测中这类条目是错判的主要来源。
    """
    chars = len(re.sub(r"\s+", "", submission_text))
    header = f"【提交文件信息】文件名：{submission_name}；正文约 {chars} 字"
    return f"{header}\n\n{submission_text}"


def parse_document(path: str | pathlib.Path) -> str:
    """解析文档为纯文本。

    支持 .md/.txt/.docx/.pdf。PDF 没有文字层时抛 `DocumentParseError`，
    而不是返回空串——空串会让上层误以为"稿件是空的"。
    """
    file_path = pathlib.Path(path)
    if not file_path.exists():
        raise DocumentParseError(f"文件不存在：{file_path}")

    suffix = file_path.suffix.lower()
    if suffix not in SUPPORTED_SUFFIXES:
        raise DocumentParseError(
            f"不支持的格式 {suffix}；支持 {', '.join(sorted(SUPPORTED_SUFFIXES))}"
        )

    if suffix in {".md", ".txt"}:
        return _normalize_text(file_path.read_text(encoding="utf-8", errors="ignore"))

    if suffix == ".docx":
        return _normalize_text(_read_docx(file_path))

    return _normalize_text(_read_pdf(file_path))


def _read_docx(path: pathlib.Path) -> str:
    try:
        from docx import Document
    except ImportError as exc:  # 基座自带 python-docx（skills/builtin/docx 依赖它）
        raise DocumentParseError("缺少 python-docx，无法解析 docx") from exc

    try:
        document = Document(str(path))
    except Exception as exc:  # noqa: BLE001 - 损坏的 docx
        raise DocumentParseError(f"docx 打不开：{exc}") from exc

    blocks: list[str] = []
    for paragraph in document.paragraphs:
        text = paragraph.text.strip()
        if not text:
            continue
        # 标题段落加 markdown 前缀，保留章节结构给定位阶段用
        style = (paragraph.style.name or "").lower() if paragraph.style else ""
        if style.startswith("heading"):
            blocks.append(f"## {text}")
        else:
            blocks.append(text)
    return "\n\n".join(blocks)


def _read_pdf(path: pathlib.Path) -> str:
    try:
        from pypdf import PdfReader
    except ImportError:
        try:
            from PyPDF2 import PdfReader  # type: ignore[no-redef]
        except ImportError as exc:
            raise DocumentParseError("缺少 PDF 解析库（pypdf），无法解析 pdf") from exc

    try:
        reader = PdfReader(str(path))
    except Exception as exc:  # noqa: BLE001
        raise DocumentParseError(f"pdf 打不开：{exc}") from exc

    pages: list[str] = []
    for index, page in enumerate(reader.pages, start=1):
        text = (page.extract_text() or "").strip()
        if text:
            pages.append(f"[第 {index} 页]\n{text}")
    if not pages:
        raise DocumentParseError("PDF 没有文字层（可能是扫描件），请先 OCR")
    return "\n\n".join(pages)


def _normalize_text(text: str) -> str:
    """统一换行、压缩多余空行，保留段落分隔（定位阶段靠段落切分）。"""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


__all__ = ["run_check", "CheckResult", "parse_document", "DocumentParseError"]
