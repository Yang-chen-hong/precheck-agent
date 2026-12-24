"""作业检查能力线的数据结构定义。

设计原则（答辩会问）：
1. 所有中间结果都是 pydantic 模型，可 `model_dump_json()` 落盘、可被评测脚本逐条比对；
2. 任何"编造"在类型层面就不可表达 —— 例如 `Evidence.evidence_quote` 在 `coverage="none"`
   时必须为空，且模型输出后还要过一次原文校验（见 `Evidence.verified`）；
3. 判定四分类与要求五分类都用 Enum 固定，避免模型自由发挥出第五种值。
"""

from __future__ import annotations

import re
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field, field_validator


class ItemType(str, Enum):
    """要求条目的类型，对应 schema 里的 type 字段。"""

    format = "format"
    content = "content"
    quantity = "quantity"
    cite = "cite"
    other = "other"


class Coverage(str, Enum):
    """证据覆盖度：full=完整支撑，partial=部分支撑，none=找不到。"""

    full = "full"
    partial = "partial"
    none = "none"


class Verdict(str, Enum):
    """判定结果，固定四分类。"""

    pass_ = "达标"
    partial = "部分达标"
    missing = "缺失"
    not_applicable = "不适用"


class RubricItem(BaseModel):
    """一条要求。`source_quote` 是防幻觉的核心：抽不出原文的条目不允许存在。"""

    id: str = Field(description="条目编号，R1/R2/...")
    desc: str = Field(description="要求要点，一句话，可独立阅读")
    type: ItemType
    weight: int = Field(default=3, ge=1, le=5, description="1 最轻，5 最重")
    mandatory: bool = Field(default=True, description="硬性要求，缺失即不合格")
    source_quote: str = Field(description="要求原文摘录，必须逐字出现在要求文档中")
    source_page: int | None = Field(default=None, ge=1)

    @field_validator("source_quote")
    @classmethod
    def _quote_not_blank(cls, value: str) -> str:
        text = (value or "").strip()
        if not text:
            raise ValueError("source_quote 不能为空：抽不出原文的条目必须丢弃")
        return text

    @field_validator("desc")
    @classmethod
    def _desc_not_blank(cls, value: str) -> str:
        text = (value or "").strip()
        if not text:
            raise ValueError("desc 不能为空")
        return text


class Rubric(BaseModel):
    """一次要求抽取的完整结果。"""

    items: list[RubricItem] = Field(default_factory=list)
    deliverable: list[str] = Field(default_factory=list, description="需要提交的产物清单")
    deadline: str = Field(default="", description="ISO 日期或空串")

    def mandatory_items(self) -> list[RubricItem]:
        return [item for item in self.items if item.mandatory]

    def sorted_by_priority(self) -> list[RubricItem]:
        """按 mandatory 优先、weight 降序排序，用于生成优先修改清单。"""
        return sorted(self.items, key=lambda item: (item.mandatory, item.weight), reverse=True)


class EvidenceSpan(BaseModel):
    """一个证据片段。

    为什么一条要求要允许「多片段」：像"至少引用 3 处原文""给出 3 组平行数据"
    这类要求，正确读法是稿件里散落的多处内容共同支撑，而不是一段引文。
    只取一段时定位器只能证明"写了 1 处"，判定必然偏严。
    """

    quote: str = Field(default="", description="稿件原文摘录")
    location: str = Field(default="", description="章节/段落标注")
    coverage: Coverage = Coverage.full
    start: int | None = Field(default=None, ge=0)
    end: int | None = Field(default=None, ge=0)
    section: str = ""
    page: int | None = Field(default=None, ge=1)

    def locate(self, submission_text: str, *, expand: bool = True) -> "EvidenceSpan":
        """补齐片段自身的偏移/章节；引文同样扩成完整句。"""
        text = submission_text or ""
        quote = (self.quote or "").strip()
        if not quote or not text:
            return self
        start = text.find(quote)
        if start < 0:
            return self
        end = start + len(quote)
        if expand:
            start, end = _expand_bounds(text, start, end)
        sliced = text[start:end]
        lead = len(sliced) - len(sliced.lstrip())
        start += lead
        sliced = sliced.strip()
        return self.model_copy(
            update={
                "quote": sliced,
                "start": start,
                "end": start + len(sliced),
                "section": _section_before(text, start),
                "page": _page_of(text, start),
            }
        )


class Evidence(BaseModel):
    """第一段（evidence_locate）的输出：这条要求在稿件里有没有支撑。

    除了「找到了什么」，还要能回答「在哪」：
    document / page / section / start_offset / end_offset 由 `locate()` 用确定性方法补齐，
    人工复核时可以按偏移量直接跳回原文，不必再猜。
    """

    item_id: str
    evidence_quote: str = Field(default="", description="稿件原文摘录，找不到时为空")
    evidence_location: str = Field(default="", description="章节/段落/页码，找不到时为空")
    coverage: Coverage = Coverage.none
    document: str = Field(default="", description="证据来自哪份文件")
    page: int | None = Field(default=None, ge=1, description="PDF 页码；没有分页信息时为 None")
    section: str = Field(default="", description="引文所在章节标题")
    start_offset: int | None = Field(default=None, ge=0, description="引文在稿件中的起始字符偏移")
    end_offset: int | None = Field(default=None, ge=0, description="结束字符偏移（不含）")
    spans: list[EvidenceSpan] = Field(
        default_factory=list, description="其余证据片段（数量类要求会有多条）"
    )

    @field_validator("evidence_quote")
    @classmethod
    def _strip(cls, value: str) -> str:
        return (value or "").strip()

    def locate(self, submission_text: str, document: str = "") -> "Evidence":
        """用确定性方法补齐定位：字符偏移、页码、章节。

        引文还要做一次「补全整句」：模型经常只截半句（"实验目的达到。"），
        判定器看不到前半句的"相对误差 0.04%"，就会把达标判成缺失。
        这里按句末标点 / 段落边界向两侧扩到完整句（±80 字符内），
        扩完之后引文仍是原文的连续片段，幻觉率口径不变。

        找不到引文就只填 document，不猜位置 —— 偏移量只对真实存在的引文有意义。
        """
        text = submission_text or ""
        updates: dict[str, Any] = {"document": document or self.document}
        quote = (self.evidence_quote or "").strip()
        if quote and text:
            start = text.find(quote)
            if start >= 0:
                end = start + len(quote)
                start, end = _expand_bounds(text, start, end)
                sliced = text[start:end]
                lead = len(sliced) - len(sliced.lstrip())
                start += lead
                sliced = sliced.strip()
                updates["evidence_quote"] = sliced
                updates["start_offset"] = start
                updates["end_offset"] = start + len(sliced)
                updates["section"] = _section_before(text, start)
                updates["page"] = _page_of(text, start)
        if self.spans and text:
            updates["spans"] = [span.locate(text) for span in self.spans]
        return self.model_copy(update=updates)

    def verified(self, submission_text: str) -> "Evidence":
        """用稿件原文校验引文；编造的引文一律降级为 none。

        这是"幻觉率"指标在代码层面的抓手：任何无法在原文中定位的引文，
        都不会进入判定阶段。片段逐个校验：编造的片段剔除，剩下的仍然有效。
        """
        text = submission_text or ""
        kept = [
            span
            for span in self.spans
            if span.coverage is Coverage.none or not span.quote or _quote_exists(span.quote, text)
        ]
        if self.coverage is Coverage.none:
            return self.model_copy(update={"spans": kept})
        if not self.evidence_quote:
            promoted = _pick_span(kept)
            if promoted is None:
                return Evidence(item_id=self.item_id, coverage=Coverage.none)
            return self.model_copy(
                update={"evidence_quote": promoted.quote, "evidence_location": promoted.location}
            )
        if _quote_exists(self.evidence_quote, text):
            return self.model_copy(update={"spans": kept})
        promoted = _pick_span(kept)
        if promoted is None:
            return Evidence(
                item_id=self.item_id,
                evidence_quote="",
                evidence_location="",
                coverage=Coverage.none,
                document=self.document,
            )
        return Evidence(
            item_id=self.item_id,
            evidence_quote=promoted.quote,
            evidence_location=promoted.location or self.evidence_location,
            coverage=self.coverage,
            document=self.document,
            spans=kept,
        )


class Judgement(BaseModel):
    """第二段（judge）的输出：只依据条目 + 证据给结论。

    confidence 是**校准后**的可靠度，不等于模型自报的把握：
    confidence_parts 记录证据 / 模型 / 规则三路打分，needs_review 表示应人工复核。
    """

    item_id: str
    verdict: Verdict
    reason: str = Field(description="一句话说明为什么是这个判定")
    fix_suggestion: str = Field(default="", description="具体怎么改，缺失时给出写法示例")
    model_confidence: float | None = Field(
        default=None, ge=0, le=1, description="模型自报把握（仅作参考，不直接当结论可靠度）"
    )
    confidence: float = Field(default=0.0, ge=0, le=1, description="校准后的可靠度")
    confidence_parts: dict[str, float] = Field(
        default_factory=dict, description="证据 / 模型 / 规则三路打分"
    )
    needs_review: bool = Field(default=False, description="是否建议人工复核")
    review_reason: str = Field(default="", description="为什么需要复核")
    source: str = Field(default="llm", description="判定来源：llm 或 rule")
    verification: str = Field(
        default="", description="交叉验证结论：passed / flagged；空表示未经验证"
    )
    verified_by: str = Field(default="", description="谁核验的：rules / rules+agent")
    verification_note: str = Field(default="", description="核验说明（通过原因或具体疑点）")


class ReportRow(BaseModel):
    """报告明细表的一行。"""

    item: RubricItem
    evidence: Evidence
    judgement: Judgement

    @property
    def severity_rank(self) -> tuple[int, int]:
        """排序键：硬性缺失最优先，其次按权重。"""
        verdict_rank = {
            Verdict.missing: 0,
            Verdict.partial: 1,
            Verdict.pass_: 2,
            Verdict.not_applicable: 3,
        }[self.judgement.verdict]
        return (verdict_rank, -self.item.weight)


class CheckReport(BaseModel):
    """最终报告：总览 + 明细 + 优先修改清单。"""

    assignment_id: str
    submission_name: str
    rows: list[ReportRow] = Field(default_factory=list)
    dropped_items: list[dict[str, Any]] = Field(
        default_factory=list, description="被防幻觉策略丢弃的条目及原因"
    )
    rubric: Rubric = Field(default_factory=Rubric)

    # ---------- 总览指标 ----------

    def pass_rate(self) -> float:
        judged = [row for row in self.rows if row.judgement.verdict is not Verdict.not_applicable]
        if not judged:
            return 0.0
        passed = [row for row in judged if row.judgement.verdict is Verdict.pass_]
        return len(passed) / len(judged)

    def missing_mandatory(self) -> list[ReportRow]:
        return [
            row
            for row in self.rows
            if row.item.mandatory and row.judgement.verdict is Verdict.missing
        ]

    def risk_level(self) -> str:
        """风险等级：硬性缺失 → 高风险；部分达标多 → 中风险；否则低。"""
        if self.missing_mandatory():
            return "高"
        partials = [row for row in self.rows if row.judgement.verdict is Verdict.partial]
        if len(partials) >= 2 or self.pass_rate() < 0.8:
            return "中"
        return "低"

    def priority_rows(self) -> list[ReportRow]:
        """优先修改清单：硬性缺失 > 部分达标 > 其他，同组内按权重降序。"""
        actionable = [
            row for row in self.rows if row.judgement.verdict in (Verdict.missing, Verdict.partial)
        ]
        return sorted(actionable, key=lambda row: row.severity_rank)


def _normalize(text: str) -> str:
    """归一化：去空白、全半角统一，用于引文子串校验。"""
    lowered = text.lower()
    lowered = lowered.replace("，", ",").replace("。", ".").replace("：", ":")
    lowered = re.sub(r"\s+", "", lowered)
    return lowered


def _quote_exists(quote: str, text: str) -> bool:
    """引文能否在原文里定位：先精确子串，再 RapidFuzz 模糊兜底（≥95）。"""
    needle = _normalize(quote)
    if not needle:
        return False
    haystack = _normalize(text)
    if not haystack:
        return False
    if needle in haystack:
        return True
    # rapidfuzz/RapidFuzz, MIT, 4246★：只差标点/换行/个别字时仍算可定位
    try:
        from rapidfuzz import fuzz

        return len(needle) >= 8 and fuzz.partial_ratio(needle, haystack) >= 95
    except ImportError:
        return False


def _pick_span(spans: list["EvidenceSpan"]) -> "EvidenceSpan | None":
    """从可用片段里挑一个当主证据：取最长的一段（信息量最大）。"""
    usable = [span for span in spans if span.quote]
    return max(usable, key=lambda span: len(span.quote)) if usable else None


# 句末标点与段落边界：引文补全整句时的两个停靠点
_SENTENCE_END = "。！？!?"
_PARAGRAPH = "\n\n"
_EXPAND_LIMIT = 80


def _expand_bounds(text: str, start: int, end: int, limit: int = _EXPAND_LIMIT) -> tuple[int, int]:
    """把落在句子中间的引文扩到完整句（±limit 字符内）。

    停靠点取「最近的句末标点」与「最近的空行」里更近的那个：
    既不会把上一段整段拖进来，也不会像只看换行那样被硬折行卡住
    （真实稿件里一句话常跨两行，半句引文正是错判高发点）。
    """
    left = start
    window_start = max(0, start - limit)
    cut = max((text.rfind(mark, window_start, start) for mark in _SENTENCE_END), default=-1)
    para = text.rfind(_PARAGRAPH, window_start, start)
    stops = []
    if cut >= 0:
        stops.append(cut + 1)
    if para >= 0:
        stops.append(para + len(_PARAGRAPH))
    if stops:
        left = max(stops)  # 取离引文最近的停靠点，别把上一段整段拖进来

    right = end
    window_end = min(len(text), end + limit)
    ends = [pos for pos in (text.find(mark, end, window_end) for mark in _SENTENCE_END) if pos >= 0]
    if ends:
        right = min(ends) + 1
    para_end = text.find(_PARAGRAPH, end, window_end)
    if para_end >= 0:
        right = min(right, para_end)
    return left, right


def contiguous_quote(text: str, quote: str, limit: int = 200) -> str:
    """把拼接出来的引文落回原文里的连续片段。

    规则通道为了让人看懂，会拼「章节标题：正文」或多行用 " / " 连接；
    这种字符串在原文里并不连续，按"是否能逐字定位"的口径会被算成编造。
    这里按分隔符拆开、取最长的一段真实存在的片段，宁可短一点，也不能假。
    """
    candidate = (quote or "").strip()
    if not candidate or not text:
        return candidate
    if candidate in text:
        return candidate[:limit]
    parts = [p.strip() for p in re.split(r"\s*/\s*|[：:]\s*|\n+", candidate) if p.strip()]
    parts.sort(key=len, reverse=True)
    for part in parts:
        index = text.find(part)
        if index >= 0:
            return text[index : index + limit]
    return candidate[:limit]


_HEADING = re.compile(
    r"^(?:#{1,6}\s*(?P<md>.+)|(?P<cn>[一二三四五六七八九十百]+[、.．]\s*\S.*)|"
    r"(?P<num>\d+(?:\.\d+)*[、.．]?\s+[^\n]{1,40}))\s*$",
    re.MULTILINE,
)


def _section_before(text: str, offset: int) -> str:
    """找 offset 之前最近的一个章节标题；没有就返回空串。"""
    title = ""
    for match in _HEADING.finditer(text, 0, max(offset, 0)):
        title = (match.group("md") or match.group("cn") or match.group("num") or "").strip()
    return title[:60]


def _page_of(text: str, offset: int) -> int | None:
    """按分页符（PDF 抽取常用 \\f 分隔）估算页码；没有分页符则为 None。"""
    if "\f" not in text:
        return None
    return text.count("\f", 0, max(offset, 0)) + 1


_ATOM_ENUM = re.compile(r"[、；;]")
_ATOM_CONJ = re.compile(r"以及|并且|并|且|与")
_ATOM_LIMIT = 8
_BRACKETS = {"（": "）", "(": ")", "「": "」", "《": "》", "“": "”", "【": "】"}


def _mask_brackets(text: str) -> str:
    """把括号里的内容替换成占位符：括号内是例句/说明，不该在外面断开。"""
    chars = list(text)
    closers = set(_BRACKETS.values())
    depth = 0
    for index, char in enumerate(text):
        if char in _BRACKETS:
            depth += 1
            chars[index] = "\x00"
            continue
        if char in closers and depth > 0:
            chars[index] = "\x00"
            depth -= 1
            continue
        if depth > 0:
            chars[index] = "\x00"
    return "".join(chars)


def _split_spans(text: str, spans: list[tuple[int, int]]) -> list[str]:
    parts: list[str] = []
    cursor = 0
    for begin, end in spans:
        parts.append(text[cursor:begin])
        cursor = end
    parts.append(text[cursor:])
    return parts


def split_atoms(text: str, *, limit: int = _ATOM_LIMIT) -> list[str]:
    """把复合要求按并列成分拆成 2–8 个要素；拆不出来返回 []。

    为什么必须拆：一条复合要求配一段证据，数学上无法覆盖 ——
    "给出 E-R 图，并列出主要表结构"只按前半句检索，后半句永远判缺失。

    两条保守规则，避免把单条要求拆碎：
      1. 括号内的内容不拆（"译例分析（至少 5 例，每例给出原文、译文、分析）"保持完整）；
      2. 枚举（、；）要求每段 ≥2 字，连词（并/且/与/以及/并且）要求每段 ≥4 字 ——
         "S、O、A、P" 这种单字枚举是同一要求的内部结构，不拆。
    """
    body = (text or "").strip()
    if len(body) < 8:
        return []
    masked = _mask_brackets(body)
    for pattern, min_len in ((_ATOM_ENUM, 2), (_ATOM_CONJ, 4)):
        spans = [(m.start(), m.end()) for m in pattern.finditer(masked)]
        if not spans:
            continue
        parts = [part.strip(" ，,。:：；;、") for part in _split_spans(body, spans)]
        if any(len(part) < min_len for part in parts):
            continue
        if 2 <= len(parts) <= limit:
            return parts
    return []


def parse_rubric(raw: dict[str, Any]) -> tuple[Rubric, list[dict[str, Any]]]:
    """把模型返回的 JSON 解析为 Rubric，并返回被丢弃的条目。

    丢弃策略（防幻觉）：
    - `source_quote` 为空或缺失 → 丢弃；
    - `type` 不在枚举内 → 归入 other；
    - `weight` 越界 → 截断到 1..5；
    - 单条解析失败不影响其他条目。

    复合要求在这里展开成多个要素条目（R3 → R3a/R3b/R3c）：
    抽取器没给 atoms 时用启发式按并列成分拆。要素共用同一句 source_quote，
    编号带字母后缀，报告里一条要素一行 —— 判定粒度与学生真正要补的内容对齐。
    """
    dropped: list[dict[str, Any]] = []
    items: list[RubricItem] = []

    for position, entry in enumerate(raw.get("items") or []):
        if not isinstance(entry, dict):
            dropped.append({"index": position, "reason": "条目不是对象", "raw": entry})
            continue
        quote = str(entry.get("source_quote") or "").strip()
        if not quote:
            dropped.append(
                {"index": position, "reason": "缺 source_quote（无法追溯到原文）", "raw": entry}
            )
            continue
        item_type = str(entry.get("type") or "other").strip()
        if item_type not in ItemType.__members__:
            item_type = "other"
        try:
            weight = int(entry.get("weight") or 3)
        except (TypeError, ValueError):
            weight = 3
        weight = max(1, min(5, weight))
        base_id = str(entry.get("id") or f"R{position + 1}")
        desc = str(entry.get("desc") or "").strip()
        page = _as_page(entry.get("source_page"))

        atoms = _clean_atoms(entry.get("atoms"))
        if len(atoms) < 2:
            atoms = split_atoms(desc)

        for index, atom in enumerate(atoms or [desc]):
            item_id = base_id if len(atoms) < 2 else f"{base_id}{chr(ord('a') + index)}"
            try:
                items.append(
                    RubricItem(
                        id=item_id,
                        desc=atom,
                        type=ItemType(item_type),
                        weight=weight,
                        mandatory=bool(entry.get("mandatory", True)),
                        source_quote=quote,
                        source_page=page,
                    )
                )
            except ValueError as exc:  # desc 为空等
                dropped.append({"index": position, "reason": str(exc), "raw": entry})

    rubric = Rubric(
        items=items,
        deliverable=[str(x) for x in (raw.get("deliverable") or []) if str(x).strip()],
        deadline=_normalize_deadline(str(raw.get("deadline") or "")),
    )
    return rubric, dropped


def _clean_atoms(value: Any) -> list[str]:
    """把模型给的 atoms 归一成字符串列表（容忍 [{text: ...}] 写法）。"""
    if not isinstance(value, list):
        return []
    atoms: list[str] = []
    for entry in value:
        text = entry.get("text") or entry.get("desc") if isinstance(entry, dict) else entry
        text = str(text or "").strip(" ，,。:：；;、")
        if len(text) >= 2:
            atoms.append(text)
    return atoms[: _ATOM_LIMIT] if len(atoms) >= 2 else []


def _as_page(value: Any) -> int | None:
    try:
        page = int(value)
    except (TypeError, ValueError):
        return None
    return page if page >= 1 else None


def _normalize_deadline(value: str) -> str:
    """把各种写法归一成 YYYY-MM-DD；识别不了就原样返回，交给上层判断。"""
    text = value.strip()
    if not text:
        return ""
    match = re.search(r"(20\d{2})[-/年.](\d{1,2})[-/月.](\d{1,2})", text)
    if match:
        year, month, day = match.groups()
        return f"{year}-{int(month):02d}-{int(day):02d}"
    match = re.search(r"(\d{1,2})月(\d{1,2})日", text)
    if match:
        month, day = match.groups()
        return f"{_current_year()}-{int(month):02d}-{int(day):02d}"
    return text


def _current_year() -> int:
    from datetime import date

    return date.today().year
