"""文档解析：按后缀注册解析器，新增格式只加一个函数。

设计动机（答辩被问"格式那么多，规则怎么写"）：
判定逻辑只依赖**纯文本 + Markdown 标题结构**，与文件格式无关。
所以新增一种格式，只需要注册一个 `bytes -> str` 的解析函数，
不需要动任何判定、规则、报告代码。

    from .parsers import register_parser, parse_document

    @register_parser(".html")
    def _read_html(path: pathlib.Path) -> str:
        ...

内置支持：.md / .txt / .docx / .pdf
"""

from __future__ import annotations

import pathlib
import re
from typing import Callable

Parser = Callable[[pathlib.Path], str]

# 后缀 -> 解析函数。注意：这里只负责"变纯文本"，不做任何判定。
_REGISTRY: dict[str, Parser] = {}


class DocumentParseError(RuntimeError):
    """文档解析失败（格式不支持 / 扫描件无文字层 / 文件损坏）。"""


def register_parser(suffix: str, parser: Parser | None = None):
    """注册一个解析器。可当装饰器用，也可直接调用。

    Args:
        suffix: 文件后缀，带点，大小写不敏感，例如 ".html"。
        parser: 解析函数；为 None 时返回装饰器。
    """

    def _register(func: Parser) -> Parser:
        _REGISTRY[suffix.lower()] = func
        return func

    return _register(parser) if parser is not None else _register


def supported_suffixes() -> set[str]:
    """当前已注册的格式集合。"""
    return set(_REGISTRY)


def parse_document(path: str | pathlib.Path) -> str:
    """解析文档为纯文本。

    支持 .md/.txt/.docx/.pdf（可扩展）。PDF 没有文字层时抛 `DocumentParseError`，
    而不是返回空串——空串会让上层误以为"稿件是空的"。
    """
    file_path = pathlib.Path(path)
    if not file_path.exists():
        raise DocumentParseError(f"文件不存在：{file_path}")

    suffix = file_path.suffix.lower()
    parser = _REGISTRY.get(suffix)
    if parser is None:
        raise DocumentParseError(
            f"不支持的格式 {suffix}；支持 {', '.join(sorted(_REGISTRY))}"
        )
    raw = parser(file_path)
    if suffix == ".pdf":
        raw = _promote_pdf_headings(raw)
    return _normalize_text(raw)


# ---------- 内置解析器 ----------


@register_parser(".md")
@register_parser(".txt")
def _read_plain(path: pathlib.Path) -> str:
    return path.read_text(encoding="utf-8", errors="ignore")


@register_parser(".docx")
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
        # 级别与 md 对齐：Heading 1 → "# "，Heading 2 → "## "，以此类推
        style = (paragraph.style.name or "").lower() if paragraph.style else ""
        match = re.search(r"heading\s*(\d+)", style)
        if match:
            level = min(int(match.group(1)), 6)
            blocks.append(f"{'#' * level} {text}")
        else:
            blocks.append(text)
    return "\n\n".join(blocks)


@register_parser(".pdf")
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
            pages.append(text)
    if not pages:
        raise DocumentParseError("PDF 没有文字层（可能是扫描件），请先 OCR")
    return "\n\n".join(pages)


# 编号标题：Word/PDF 里常见（"一、案情摘要" "（一）概述" "1. 引言" "1.1 背景"）
_NUM_HEADING = re.compile(
    r"^(?:[一二三四五六七八九十]+[、.．]|（[一二三四五六七八九十]+）|\([一二三四五六七八九十]+\)"
    r"|\d+(?:\.\d+)*[、.．]|\d+)\s*.+$"
)


def _promote_pdf_headings(text: str) -> str:
    """把 PDF 里"看起来像标题"的行补成 Markdown 标题，与 md/docx 统一形态。

    为什么需要：PDF 没有样式信息，标题只剩一行文字。如果这里不还原，
    "章节数"和引文（引用了标题行）会与 md/docx 不一致 —— 格式无关性就断了。
    """
    lines = text.splitlines()
    first_content_seen = False
    out: list[str] = []
    for line in lines:
        s = line.strip()
        if not s or s.startswith("[第 "):
            out.append(line)
            continue
        is_title = not first_content_seen and len(s) <= 30 and not s.endswith(("。", "；", ";", "，", ","))
        is_heading = bool(_NUM_HEADING.match(s)) or (
            len(s) <= 12 and not s.endswith(("。", "；", ";", "，", ","))
        )
        first_content_seen = True
        if s.startswith("#"):
            out.append(line)
        elif is_title:
            out.append(f"# {s}")
        elif is_heading:
            out.append(f"## {s}")
        else:
            out.append(line)
    return "\n".join(out)


def _normalize_text(text: str) -> str:
    """统一换行、压缩多余空行，保留段落分隔（定位阶段靠段落切分）。

    注意：不再改写原有的标题标记 —— 改写会让字数与"原文引文"差几个字符，
    而评测的幻觉检查是拿引文与原始 submission.md 做子串匹配的。
    标题级别在各自解析器里直接对齐（md 原样、docx 按 Heading 级、pdf 按首个内容行/编号行）。
    """
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


__all__ = [
    "DocumentParseError",
    "parse_document",
    "register_parser",
    "supported_suffixes",
    "Parser",
]
