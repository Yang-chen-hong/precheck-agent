"""确定性前置检查：把"可数的事实"从模型手里拿回来。

适用两类要求：
1. 文件命名 —— 用正则看学号、扩展名、是否含姓名；
2. 字数/篇幅 —— 直接数字符数，与要求里的阈值比。

为什么必须这么做：让模型"读一遍估计正文字数"是不可靠的，它既看不到字符计数，
也不该负责算术。这类条目如果交给模型，结果只能靠猜；实测中它一律判"未找到"。
代码算出来的结论是可复现的，而且引文就是稿件开头的文件信息行，可核对。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .schemas import Coverage, Evidence, RubricItem

_STUDENT_ID = re.compile(r"\d{8,}")
_WORD_COUNT = re.compile(r"(?:不少于|至少|不低于|大于等于)\s*(\d+)\s*(?:字|字符)")
_WORD_LIMIT = re.compile(r"(?:不超过|不多于|不得超过|以内|以下)\s*(\d+)\s*(?:字|字符)")
_PAGE_COUNT = re.compile(r"(?:不少于|至少|不低于)\s*(\d+)\s*页")
_HEADING = re.compile(r"^(#{1,6})\s*(.+)$")
_PAGE_MARK = re.compile(r"\[第\s*\d+\s*页\]")


def split_sections(text: str) -> dict[str, str]:
    """按 Markdown 标题切分章节，返回 {标题: 该节正文（含标题行）}。

    编号标题（"一、案情摘要"）由各格式的解析器在解析阶段补成 Markdown 标题，
    这里只认 `#` 开头的行 —— 避免把正文里的编号列表误当成章节。
    """
    sections: dict[str, str] = {}
    current = ""
    buffer: list[str] = []
    for line in (text or "").splitlines():
        match = _HEADING.match(line)
        if match:
            if current:
                sections[current] = "\n".join(buffer)
            current = match.group(2).strip()
            buffer = [line]
        else:
            buffer.append(line)
    if current:
        sections[current] = "\n".join(buffer)
    return sections


def count_chars(text: str) -> int:
    """统计有效字符数（去空白），与报告里的"正文约 N 字"口径一致。"""
    # PDF 解析会插入 [第 N 页] 标记；它不属于正文，字数统计前剔除，保证跨格式一致
    cleaned = _PAGE_MARK.sub("", text or "")
    return len(re.sub(r"\s+", "", cleaned))


def verdict_for_count(actual: int, required: int, *, upper: bool = False, section: bool = False) -> str:
    """按判定细则把"实际量 vs 要求量"映射成三档。

    - 全文下限类（不少于 N）：≥100% 达标，50%–99% 部分达标，<50% 缺失（等同于没写）；
    - 章节下限类：该节存在就至少是"部分达标"，只有整节没写才算缺失——
      因为"这一节写了但不够"与"整份报告没写"在语义上差别很大；
    - 上限类（不超过 N）：≤N 达标，超了判部分达标（内容存在但违规）。
    """
    if upper:
        return "达标" if actual <= required else "部分达标"
    if actual >= required:
        return "达标"
    if section:
        return "部分达标" if actual > 0 else "缺失"
    if actual >= required * 0.5:
        return "部分达标"
    return "缺失"


def section_for(item: RubricItem, text: str) -> tuple[str, str] | None:
    """找到这条要求所指的章节，返回 (标题, 正文)；找不到返回 None。

    做法：取要求描述里"不少于/不超过"之前的短语作为章节名（如"译文不少于 600 字" → "译文"），
    再在标题里找包含该短语的一节。找不到就不猜，交回模型。
    """
    desc = f"{item.desc} {item.source_quote}"
    match = _WORD_COUNT.search(desc) or _WORD_LIMIT.search(desc)
    if not match:
        return None
    prefix = desc[: match.start()].strip(" ，,。:：的")
    if not prefix:
        return None
    # 取最后 2–6 个字作为章节关键词，避免把"报告正文"整句当标题
    keywords = [prefix[-length:] for length in (6, 5, 4, 3, 2)]
    for heading, body in split_sections(text).items():
        # 文档标题（"xx 报告""xx 说明书"）不是章节，否则"说明书不少于 2000 字"会匹配到标题行
        if any(word in heading for word in ("报告", "说明书", "论文", "课程设计", "作业")):
            continue
        if any(keyword and keyword in heading for keyword in keywords):
            return heading, body
    return None


@dataclass
class FormatFacts:
    """从提交物里直接能算出来的事实。"""

    file_name: str
    char_count: int
    has_student_id: bool
    extension: str


def collect_facts(file_name: str, text: str) -> FormatFacts:
    stripped = re.sub(r"\s+", "", text or "")
    suffix = ""
    if "." in file_name:
        suffix = "." + file_name.rsplit(".", 1)[1].lower()
    return FormatFacts(
        file_name=file_name,
        char_count=len(stripped),
        has_student_id=bool(_STUDENT_ID.search(file_name)),
        extension=suffix,
    )


_SECTION_HINTS = (
    "实验目的", "实验原理", "实验器材", "实验试剂", "实验步骤", "数据记录", "数据处理",
    "误差分析", "实验结论", "摘要", "关键词", "引言", "研究进展", "机制分析",
    "存在问题", "展望", "结论", "参考文献", "目录", "致谢",
)
_SECTION_DEMAND = ("包含", "包括", "须有", "应有", "章节", "一节", "分为", "由以下", "给出", "列出", "提供", "写明")
_SECTION_QUANTITY = re.compile(
    r"(不少于|不超过|至少|至多|[0-9一二三四五六七八九十]+\s*(篇|张|页|字|个|幅|条|项|种))"
)
_UNIT_PATTERN = re.compile(r"(mg/L|g/L|mol/L|mmol/L|μS/cm|uS/cm|mg|mL|L\b|℃|nm|min|h\b)")


def _section_groups(item: RubricItem) -> list[list[str]]:
    """从“须包含 X”类条目里取出章节名；斜杠表示二选一（『研究进展/机制分析』）。

    数量词只看 item.desc：source_quote 里常带着同一句的数量要求（如“须附至少 3 张截图”），
    用 source_quote 会把“截图包含图2 数据记录”这类条目也误跳过。
    """
    desc = item.desc or ""
    full = f"{desc} {getattr(item, 'source_quote', '')}"
    if _SECTION_QUANTITY.search(desc):
        return []
    if not any(w in desc for w in _SECTION_DEMAND):
        return []
    groups: list[list[str]] = []
    for match in re.finditer(r"[「“\"《]([^」”\"》]+)[」”\"》]", full):
        for part in re.split(r"[、，,；;]", match.group(1)):
            alts = [
                re.sub(r"（.*?）|\(.*?\)", "", a).strip()
                for a in re.split(r"[/／]", part)
            ]
            alts = [a for a in alts if len(a) >= 2]
            if alts:
                groups.append(alts)
    for hint in _SECTION_HINTS:
        if any(hint in alt for group in groups for alt in group):
            continue
        if hint in full:
            groups.append([hint])
    return groups


def _check_section_presence(item: RubricItem, text: str) -> Evidence | None:
    """章节存在性：标题里能找到就算达标；只在一行开头出现（如“关键词：”）也算。"""
    groups = _section_groups(item)
    if not groups:
        return None
    headings = list(split_sections(text).keys())
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]

    sections = split_sections(text)

    def preview(heading: str) -> str:
        body = (sections.get(heading) or "").strip().splitlines()
        body_text = " ".join(ln.strip() for ln in body[:12] if ln.strip())
        return (f"{heading}：{body_text[:500]}").strip()

    def found(alt: str) -> str | None:
        for heading in headings:
            if alt in heading:
                return heading
        for ln in lines:
            if ln.startswith(alt):
                return ln[:40]
        return None

    hit: list[str] = []
    miss: list[str] = []
    quotes: list[str] = []
    for group in groups:
        matched = next((m for m in (found(alt) for alt in group) if m), None)
        label = "/".join(group)
        if matched:
            hit.append(f"{label}→「{matched}」")
            quotes.append(matched if matched not in sections else preview(matched))
        else:
            miss.append(label)
    if not hit:
        return Evidence(
            item_id=item.id,
            evidence_quote="",
            evidence_location="未找到相关章节标题",
            coverage=Coverage.none,
        )
    return Evidence(
        item_id=item.id,
        evidence_quote=quotes[0],
        evidence_location=("章节：" + "；".join(hit)) + (f"；未找到：{'、'.join(miss)}" if miss else ""),
        coverage=Coverage.full if not miss else Coverage.partial,
    )


_SOLUTION_LINE = re.compile(r"^\s*(?:\d+\s*[\.、．]\s*)?解\s*[：:]", re.M)
_REF_LINE = re.compile(r"^\s*(?:\[\d+\]|\d+\s*[\.、．])\s*.+$", re.M)
_YEAR = re.compile(r"(?:19|20)\d{2}")


def _check_solution_steps(item: RubricItem, text: str) -> Evidence | None:
    """“须写出解题过程 / 只写答案不写过程不得分”：数一数有几步“解：”。"""
    desc = item.desc or ""
    if not ("解题过程" in desc or ("过程" in desc and ("只写答案" in desc or "只给答案" in desc))):
        return None
    hits = _SOLUTION_LINE.findall(text)
    if not hits:
        return Evidence(item_id=item.id, evidence_quote="", evidence_location="未找到“解：”开头的过程", coverage=Coverage.none)
    lines = [ln.strip() for ln in text.splitlines() if _SOLUTION_LINE.match(ln)]
    coverage = Coverage.full if len(lines) >= 3 else Coverage.partial
    return Evidence(
        item_id=item.id,
        evidence_quote=" / ".join(lines[:2])[:160],
        evidence_location=f"共找到 {len(lines)} 段“解：”过程",
        coverage=coverage,
    )


def _check_recent_refs(item: RubricItem, text: str) -> Evidence | None:
    """“近 N 年文献不少于 M 篇”：直接从参考文献行里数年份。"""
    desc = item.desc or ""
    if "文献" not in desc:
        return None
    import datetime as _dt
    import re as _re

    span = _re.search(r"近\s*([0-9一二三四五六七八九十]+)\s*年", desc)
    need = _re.search(r"(?:不少于|至少|≥|不低于)\s*(\d+)\s*篇", desc)
    if not span or not need:
        return None
    try:
        years = 5 if span.group(1).isdigit() else 5
    except Exception:  # noqa: BLE001
        years = 5
    need_n = int(need.group(1))
    now_year = _dt.datetime.now().year
    refs = [ln.strip() for ln in text.splitlines() if _REF_LINE.match(ln)]
    recent = []
    for ln in refs:
        found_years = [int(y) for y in _YEAR.findall(ln)]
        if any(now_year - years <= y <= now_year + 1 for y in found_years):
            recent.append(ln)
    if len(recent) >= need_n:
        return Evidence(item_id=item.id, evidence_quote=" / ".join(recent[:2])[:160],
                        evidence_location=f"参考文献中近 {years} 年共 {len(recent)} 篇（要求 ≥{need_n}）",
                        coverage=Coverage.full)
    return Evidence(item_id=item.id, evidence_quote=" / ".join(recent[:2])[:160],
                    evidence_location=f"参考文献中近 {years} 年仅 {len(recent)} 篇（要求 ≥{need_n}）",
                    coverage=Coverage.partial if recent else Coverage.none)


def _check_formula_units(item: RubricItem, text: str) -> Evidence | None:
    """要求“写出公式/带单位”的条目：在正文里找公式行与单位，能算就直接算。"""
    desc = item.desc or ""
    if "公式" in desc and any(k in desc for k in ("写出", "给出", "包含", "列出", "注明", "写出计算公式")):
        hits = []
        for ln in text.splitlines():
            s = ln.strip()
            if not s or s.startswith("#"):
                continue
            if ("=" in s or "＝" in s) and any(op in s for op in ("×", "÷", "∫", "∑", "/", "^", "≈", "**", "+", "(")):
                hits.append(s)
        if hits:
            return Evidence(
                item_id=item.id,
                evidence_quote=" / ".join(hits[:3])[:260],
                evidence_location="计算公式与代入过程所在行",
                coverage=Coverage.full,
            )
    if "单位" in desc:
        num_unit = re.compile(r"\\d+(?:\\.\\d+)?\\s*(?:mg/L|g/L|mol/L|mmol/L|μS/cm|uS/cm|mg|mL|L|℃|nm|min|h)\\b")
        unit_line = next((ln.strip() for ln in text.splitlines() if num_unit.search(ln)), None)
        if unit_line is None:
            match = _UNIT_PATTERN.search(text)
            if match:
                unit_line = next((ln.strip() for ln in text.splitlines() if match.group(0) in ln), match.group(0))
        if unit_line:
            return Evidence(
                item_id=item.id,
                evidence_quote=unit_line[:120],
                evidence_location="带单位的结果所在行",
                coverage=Coverage.full,
            )
        return Evidence(
            item_id=item.id,
            evidence_quote="",
            evidence_location="未找到带单位的结果",
            coverage=Coverage.none,
        )
    return None


def precheck(items: list[RubricItem], facts: FormatFacts, text: str = "") -> dict[str, Evidence]:
    """对能算的条目直接给证据；算不出来的不返回，留给模型。"""
    result: dict[str, Evidence] = {}
    meta_line = f"【提交文件信息】文件名：{facts.file_name}；正文约 {facts.char_count} 字"

    for item in items:
        desc = item.desc
        # 1) 文件名/命名规范
        if any(keyword in desc for keyword in ("文件名", "命名为", "命名规范", "文件命名")):
            result[item.id] = _check_naming(item, facts, meta_line)
            continue

        # 2) 字数要求：先看是否只约束某一节，再退回全文统计
        bounded = _WORD_COUNT.search(desc) or _WORD_LIMIT.search(desc)
        bounded = bounded or _WORD_COUNT.search(item.source_quote) or _WORD_LIMIT.search(item.source_quote)
        if bounded:
            required = int(bounded.group(1))
            upper = bool(_WORD_LIMIT.search(desc) or _WORD_LIMIT.search(item.source_quote))
            section = section_for(item, text) if text else None
            if section is not None:
                heading, body = section
                actual = count_chars(body)
                verdict = verdict_for_count(actual, required, upper=upper, section=True)
                coverage = {
                    "达标": Coverage.full,
                    "部分达标": Coverage.partial,
                    "缺失": Coverage.none,
                }[verdict]
                heading_line = body.splitlines()[0] if body else f"## {heading}"
                result[item.id] = Evidence(
                    item_id=item.id,
                    evidence_quote=heading_line,
                    evidence_location=f"章节「{heading}」（{actual}/{required} 字）",
                    coverage=coverage,
                )
                continue

            result[item.id] = _check_word_count(item, facts, meta_line, required, upper=upper)
            continue

        # 2.5) 章节存在性（“须包含 X 章节”）：按标题确定性判定
        if text:
            section_evidence = _check_section_presence(item, text)
            if section_evidence is not None:
                result[item.id] = section_evidence
                continue

        # 2.55) 解题过程 / 近 N 年文献
        if text:
            steps_evidence = _check_solution_steps(item, text)
            if steps_evidence is not None:
                result[item.id] = steps_evidence
                continue
            refs_evidence = _check_recent_refs(item, text)
            if refs_evidence is not None:
                result[item.id] = refs_evidence
                continue

        # 2.6) 公式 / 单位存在性：能算的直接算
        if text:
            formula_evidence = _check_formula_units(item, text)
            if formula_evidence is not None:
                result[item.id] = formula_evidence
                continue

        # 3) 页数要求：代码拿不到页数（docx 分页依赖渲染），明确交回模型
        if _PAGE_COUNT.search(desc):
            continue

    return result


def _check_naming(item: RubricItem, facts: FormatFacts, meta_line: str) -> Evidence:
    """命名检查：学号存在且扩展名不冲突就算达标；缺学号算缺失。"""
    expects_doc = any(keyword in item.desc for keyword in ("docx", "doc", "word"))
    wrong_extension = expects_doc and facts.extension not in {".docx", ".doc"}

    if not facts.has_student_id:
        return Evidence(
            item_id=item.id,
            evidence_quote=meta_line,
            evidence_location="提交文件信息行",
            coverage=Coverage.none,
        )
    if wrong_extension:
        return Evidence(
            item_id=item.id,
            evidence_quote=meta_line,
            evidence_location="提交文件信息行",
            coverage=Coverage.partial,
        )
    return Evidence(
        item_id=item.id,
        evidence_quote=meta_line,
        evidence_location="提交文件信息行",
        coverage=Coverage.full,
    )


def _check_word_count(
    item: RubricItem, facts: FormatFacts, meta_line: str, required: int, *, upper: bool = False
) -> Evidence:
    """全文口径的字数检查：达到阈值 full，达到一半 partial，不足一半 none（上限类见 verdict_for_count）。"""
    verdict = verdict_for_count(facts.char_count, required, upper=upper)
    coverage = {
        "达标": Coverage.full,
        "部分达标": Coverage.partial,
        "缺失": Coverage.none,
    }[verdict]
    return Evidence(
        item_id=item.id,
        evidence_quote=meta_line,
        evidence_location=f"提交文件信息行（{facts.char_count}/{required} 字）",
        coverage=coverage,
    )


__all__ = ["collect_facts", "precheck", "FormatFacts", "split_sections",
           "count_chars", "verdict_for_count", "section_for"]
