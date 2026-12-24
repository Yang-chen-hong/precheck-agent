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
_WORD_LIMIT_TAIL = re.compile(r"(\d+)\s*(?:字|字符)\s*(?:以内|以下|之内)")
_PAGE_COUNT = re.compile(r"(?:不少于|至少|不低于)\s*(\d+)\s*页")
_HEADING = re.compile(r"^(#{1,6})\s*(.+)$")
_PAGE_MARK = re.compile(r"\[第\s*\d+\s*页\]")

# 全文口径的作用域词：数量要求落在这些词上，才是统计整篇字数
_GLOBAL_SCOPE = ("正文", "全文", "整篇", "文章", "论文", "报告", "作业", "篇幅", "字数", "全篇")
_DOC_HEADING = ("报告", "说明书", "论文", "课程设计", "作业")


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


def _constraint_from(text: str) -> tuple[int, bool, str | None] | None:
    """从一段要求文字里取出数量要求，返回 (阈值, 是否上限, 作用域短语)。

    作用域 = 数量词前面的那个短语（"源文本简介（100 字以内）" → "源文本简介"）；
    落在「正文/全文/报告」这类词上就是全文口径，返回 None 表示不限章节。
    """
    candidates: list[tuple[re.Match[str], bool]] = []
    match = _WORD_COUNT.search(text)
    if match:
        candidates.append((match, False))
    for pattern in (_WORD_LIMIT, _WORD_LIMIT_TAIL):
        match = pattern.search(text)
        if match:
            candidates.append((match, True))
    if not candidates:
        return None
    match, upper = min(candidates, key=lambda pair: pair[0].start())
    required = int(match.group(1))
    prefix = text[: match.start()].strip(" ，,。:：的")
    clauses = [part.strip(" 的") for part in re.split(r"[：:，,。；;（(、]", prefix)]
    clauses = [part for part in clauses if part]
    clause = clauses[-1] if clauses else ""
    if not clause or any(word in clause for word in _GLOBAL_SCOPE):
        return required, upper, None
    return required, upper, clause


def resolve_constraint(item: RubricItem) -> tuple[int, bool, str | None] | None:
    """这条要求的数量约束。

    先看 desc；desc 里没有数量词才退回 source_quote，且只接受全文口径 ——
    同一句原文常并排多个数量要求（"源文本简介（100 字以内）、译文（不少于 600 字）"），
    拿整句去找，会把简介的 100 字算成译文的 600 字，这是偏严错判的根源之一。
    """
    constraint = _constraint_from(item.desc or "")
    if constraint is not None:
        return constraint
    fallback = _constraint_from(item.source_quote or "")
    if fallback is not None and fallback[2] is None:
        return fallback
    return None


def _section_by_phrase(phrase: str, text: str) -> tuple[str, str] | None:
    """按作用域短语找章节；找不到返回 None（不猜）。"""
    keywords = [phrase[-length:] for length in (6, 5, 4, 3, 2) if len(phrase) >= length]
    for heading, body in split_sections(text).items():
        # 文档标题（"xx 报告""xx 说明书"）不是章节，否则"说明书不少于 2000 字"会匹配到标题行
        if any(word in heading for word in _DOC_HEADING):
            continue
        if any(keyword and keyword in heading for keyword in keywords):
            return heading, body
    return None


def section_for(item: RubricItem, text: str) -> tuple[str, str] | None:
    """这条要求所指的章节（标题, 正文）；全文口径或找不到章节时返回 None。"""
    constraint = resolve_constraint(item)
    if constraint is None or constraint[2] is None:
        return None
    return _section_by_phrase(constraint[2], text)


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
    "Conclusion", "References", "Abstract", "Appendix", "Methods", "Results", "Discussion",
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


# ---------------- 英语作文结构确定性检查 ----------------

_BODY_PARAS = re.compile(r"(?:至少|不少于|不低于)\s*(\d+)\s*个?\s*(?:body\s*paragraphs?|主体段|正文段)", re.I)
_IN_TEXT_CITE = re.compile(
    r"\(([A-Z][A-Za-z&.\-]+(?:\s*(?:&|and)\s*[A-Z][A-Za-z.\-]+)?(?:\s*et\s+al\.)?),\s*(?:19|20)\d{2}[a-z]?\)"
)
_REF_ENTRY = re.compile(r"^[A-Z][^\n]{0,90}\((?:19|20)\d{2}\)\.")
_EXAMPLE_CUE = re.compile(r"for example|for instance|such as|e\.g\.|\([A-Z][^)]{0,60}(?:19|20)\d{2}\)", re.I)


def _body_sections(text: str) -> list[tuple[str, str]]:
    out = []
    for heading, body in split_sections(text).items():
        if heading.strip().lower().startswith("body"):
            out.append((heading, body))
    return out


def _split_before_references(text: str) -> str:
    for heading in split_sections(text):
        if heading.strip().lower().rstrip("s") in ("reference", "参考文献"):
            idx = text.find(heading)
            if idx > 0:
                return text[:idx]
    return text


def _reference_entries(text: str) -> list[str] | None:
    for heading, body in split_sections(text).items():
        if heading.strip().lower().rstrip("s") in ("reference", "参考文献"):
            lines = [ln.strip() for ln in body.splitlines() if ln.strip() and not ln.strip().startswith("#")]
            return lines
    return None


def _check_body_paragraph_count(item: RubricItem, text: str) -> Evidence | None:
    m = _BODY_PARAS.search(item.desc or "")
    if not m:
        return None
    need = int(m.group(1))
    bodies = _body_sections(text)
    if not bodies:
        return Evidence(item_id=item.id, evidence_quote="", evidence_location="未找到 body paragraph 章节", coverage=Coverage.none)
    n = len(bodies)
    cov = Coverage.full if n >= need else Coverage.partial
    return Evidence(
        item_id=item.id,
        evidence_quote=" / ".join(h for h, _ in bodies)[:120],
        evidence_location=f"body paragraphs：{n} 个（要求 ≥{need}）",
        coverage=cov,
    )


def _check_topic_sentence(item: RubricItem, text: str) -> Evidence | None:
    if "topic sentence" not in (item.desc or "").lower():
        return None
    bodies = _body_sections(text)
    if not bodies:
        return None
    ok, bad = [], []
    for heading, body in bodies:
        lines = [ln.strip() for ln in body.splitlines() if ln.strip() and not ln.strip().startswith("#")]
        first = lines[0] if lines else ""
        first_sentence = re.split(r"(?<=[.!?])\s+", first)[0].strip()
        if first_sentence and len(first_sentence.split()) >= 5:
            ok.append(first_sentence)
        else:
            bad.append(heading)
    if not ok:
        return Evidence(item_id=item.id, evidence_quote="", evidence_location="各 body 段开头未找到完整主题句", coverage=Coverage.none)
    return Evidence(
        item_id=item.id,
        evidence_quote=" / ".join(ok[:3])[:200],
        evidence_location=f"{len(ok)}/{len(bodies)} 个 body 段有主题句" + (f"；缺：{'、'.join(bad)}" if bad else ""),
        coverage=Coverage.full if not bad else Coverage.partial,
    )


def _check_body_examples(item: RubricItem, text: str) -> Evidence | None:
    desc = (item.desc or "").lower()
    if not (("example" in desc or "evidence" in desc or "例子" in desc or "证据" in desc) and ("body paragraph" in desc or "每段" in desc or "each" in desc)):
        return None
    bodies = _body_sections(text)
    if not bodies:
        return None
    ok, bad = [], []
    for heading, body in bodies:
        if _EXAMPLE_CUE.search(body) or _IN_TEXT_CITE.search(body):
            ok.append(heading)
        else:
            bad.append(heading)
    if not ok:
        return Evidence(item_id=item.id, evidence_quote="", evidence_location="各 body 段未见例子或证据", coverage=Coverage.none)
    return Evidence(
        item_id=item.id,
        evidence_quote=" / ".join(ok)[:120],
        evidence_location=f"{len(ok)}/{len(bodies)} 个 body 段有例子/引用",
        coverage=Coverage.full if not bad else Coverage.partial,
    )


def _check_intext_citations(item: RubricItem, text: str) -> Evidence | None:
    desc = item.desc or ""
    if "in-text" not in desc.lower():
        return None
    m = re.search(r"(?:至少|不少于)\s*(\d+)\s*处", desc)
    need = int(m.group(1)) if m else 3
    body = _split_before_references(text)
    found = _IN_TEXT_CITE.findall(body)
    n = len(found)
    cov = Coverage.full if n >= need else (Coverage.partial if n > 0 else Coverage.none)
    return Evidence(
        item_id=item.id,
        evidence_quote="; ".join(found[:5])[:160],
        evidence_location=f"正文文内引用 {n} 处（要求 ≥{need}）",
        coverage=cov,
    )


def _check_references_list(item: RubricItem, text: str) -> Evidence | None:
    desc = item.desc or ""
    # 只接管英文议论文的 References/APA 条目；中文「参考文献 N 篇」仍走原文/模型判定，
    # 避免标题写法不同（参考资料、无标题行）被误判成缺失。
    if not ("references" in desc.lower() or "apa" in desc.lower()):
        return None
    if not any(k in desc for k in ("至少", "不少于", "条", "篇", "列表", "APA")):
        return None
    m = re.search(r"(?:至少|不少于)\s*(\d+)\s*(?:条|篇)", desc)
    need = int(m.group(1)) if m else 3
    entries = _reference_entries(text)
    if entries is None:
        return Evidence(item_id=item.id, evidence_quote="", evidence_location="未找到 References 章节", coverage=Coverage.none)
    apa = [r for r in entries if _REF_ENTRY.match(r)]
    n = len(entries)
    cov = Coverage.full if n >= need and len(apa) >= need else (Coverage.partial if n > 0 else Coverage.none)
    return Evidence(
        item_id=item.id,
        evidence_quote=" / ".join(entries[:3])[:200],
        evidence_location=f"References {n} 条（要求 ≥{need}），其中 APA 形如 {len(apa)} 条",
        coverage=cov,
    )


def _check_essay_title(item: RubricItem, text: str) -> Evidence | None:
    desc = item.desc or ""
    if "不含" in desc or "不计" in desc or "exclud" in desc.lower():
        return None
    if "英文标题" not in desc:
        return None
    m = re.search(r"^#\s+(.+)$", text, flags=re.M)
    title = m.group(1).strip() if m else ""
    if not title:
        # docx/pdf 转成的纯文本没有 markdown 标题标记：首行是英文短句时视作标题
        first = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
        if first and re.fullmatch(r"[A-Za-z0-9 ,.'\"“”\-:;?!()&]+", first) and len(first.split()) >= 3:
            title = first
    if title:
        return Evidence(
            item_id=item.id,
            evidence_quote=title[:80],
            evidence_location="文档标题",
            coverage=Coverage.full,
        )
    return Evidence(item_id=item.id, evidence_quote="", evidence_location="未找到英文标题", coverage=Coverage.none)


_ESSAY_CHECKS = (
    _check_body_paragraph_count,
    _check_topic_sentence,
    _check_body_examples,
    _check_intext_citations,
    _check_references_list,
    _check_essay_title,
)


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

        # 2) 字数要求：数量词绑定到它自己的作用域，找不到章节就交回模型
        constraint = resolve_constraint(item)
        if constraint is not None:
            required, upper, scope = constraint
            if scope is None:
                result[item.id] = _check_word_count(item, facts, meta_line, required, upper=upper)
                continue
            section = _section_by_phrase(scope, text) if text else None
            if section is None:
                # 作用域章节不存在时不能用全文兜底：
                # 「简介 100 字以内」被拿去和全文 830 字比，会把达标判成部分达标。
                continue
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

        # 2.6) 英语议论文结构：body 段数 / 主题句 / 段内例子 / 文内引用 / References / 英文标题
        if text:
            essay_evidence = None
            for check in _ESSAY_CHECKS:
                essay_evidence = check(item, text)
                if essay_evidence is not None:
                    break
            if essay_evidence is not None:
                result[item.id] = essay_evidence
                continue

        # 2.7) 公式 / 单位存在性：能算的直接算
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
           "count_chars", "verdict_for_count", "section_for", "resolve_constraint"]
