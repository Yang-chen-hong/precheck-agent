"""第一段：证据定位（evidence_locate）。

为什么不和判定合成一步：
- 合在一起时，模型会"先有结论再找证据"，找不到证据也会硬给一个判定；
- 拆开后 `coverage=none` 是一个**可计数的中间结果**，能单独统计"定位不到"的比例；
- 定位结果可以落盘回放，评测时能逐条核对引文是否真的在稿件里。
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from .llm import call_llm

from .schemas import Coverage, Evidence, EvidenceSpan, RubricItem

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """你是作业稿件的证据定位器。给定若干条检查要求，你要在稿件里找出能支撑（或反驳）每条要求的原文片段。

硬性规则：
1. evidence_quote 必须是稿件里的**原文字符串**，逐字复制，不得改写、不得概括、不得拼接多段。
2. 找不到就填 coverage="none"，evidence_quote 与 evidence_location 都留空字符串。**禁止编造引文**。
3. coverage 三档：
   - "full"：有完整支撑（该写的都写了）
   - "partial"：只写了一半（例如要求"含实验原理与公式推导"，稿件只有原理没有推导）
   - "none"：完全找不到
4. 每条要求通常给一条最有代表性的证据。**例外**：要求本身带数量（"至少 3 处原文""3 组平行数据"
   "5 个例子"）时，请按条给出多个片段（最多 4 条），每条都必须是独立的一处原文，
   不要让一条引文代表全部。
5. 只判断**这一条要求**：要求彼此是拆开核对的，别的条目写没写不影响这条。
6. 稿件开头的【提交文件信息】行里有文件名和正文字数：涉及"文件命名""字数/篇幅"的要求，
   证据直接引用这一行（例如"文件名：202530224014_杨陈宏_课设报告.docx"），不要因为正文里没有就判 none。
7. 只输出 JSON，不要解释、不要 Markdown 代码块。"""

LOCATE_PROMPT_TEMPLATE = """请为下列每条要求定位证据。

【输出 JSON】
{{"evidence": [{{"item_id": "R1", "evidence_quote": "稿件原文", "evidence_location": "第 2 章 / 3.1 节", "coverage": "full|partial|none"}}]}}

同一个 item_id 可以出现多条（数量类要求按条给），最多 4 条。

【检查要求】
{items_block}

【稿件正文（带段落编号）】
---
{submission_text}
---

现在输出 JSON。"""


class EvidenceLocateError(RuntimeError):
    """证据定位失败（模型不可用 / 输出无法解析）。"""


async def locate_evidence(
    items: list[RubricItem],
    submission_text: str,
    *,
    chunk_size: int = 5,
    max_retries: int = 1,
) -> dict[str, Evidence]:
    """对每条要求定位证据。

    Args:
        items: 待定位的条目（通常是一次抽取的全部条目）。
        submission_text: 稿件正文，段落之间用空行分隔。
        chunk_size: 每次调用带多少条要求（太长会降低定位精度）。
        max_retries: 单批 JSON 解析失败时的重试次数。

    Returns:
        {item_id: Evidence}。未定位到的条目也会出现在结果里，coverage=none。
    """
    if not items:
        return {}

    text = (submission_text or "").strip()
    if not text:
        # 没有正文时，所有条目都只能是 none，但仍然返回完整映射
        return {
            item.id: Evidence(item_id=item.id, coverage=Coverage.none) for item in items
        }

    if len(text) > 30000:
        logger.warning("稿件过长（%d 字），截断到 30000 字用于定位", len(text))
        text = text[:30000]

    numbered = _number_paragraphs(text)
    result: dict[str, Evidence] = {}

    import asyncio

    chunks = [items[i : i + chunk_size] for i in range(0, len(items), chunk_size)]
    semaphore = asyncio.Semaphore(3)

    async def _one_chunk(chunk):
        async with semaphore:
            return await _locate_chunk(chunk, numbered, max_retries=max_retries)

    for located in await asyncio.gather(*(_one_chunk(c) for c in chunks)):
        result.update(located)

    # 兜底：任何没有返回的条目按 none 处理
    for item in items:
        result.setdefault(item.id, Evidence(item_id=item.id, coverage=Coverage.none))

    # 统一做一次原文校验：编造的引文降级为 none
    verified: dict[str, Evidence] = {}
    for item_id, evidence in result.items():
        checked = evidence.verified(submission_text)
        if checked.coverage is not evidence.coverage:
            logger.warning("条目 %s 的引文在稿件中定位失败，已降级为 none", item_id)
        verified[item_id] = checked
    return verified


async def _locate_chunk(
    chunk: list[RubricItem],
    numbered_text: str,
    *,
    max_retries: int,
) -> dict[str, Evidence]:
    items_block = "\n".join(f"- {item.id}：{item.desc}" for item in chunk)
    prompt = LOCATE_PROMPT_TEMPLATE.format(items_block=items_block, submission_text=numbered_text)
    last_error = ""

    for attempt in range(max_retries + 1):
        raw = await call_llm(prompt, system_prompt=SYSTEM_PROMPT)
        payload = _loads_json(raw)
        if payload is None or not isinstance(payload.get("evidence"), list):
            last_error = "输出不是含 evidence 数组的 JSON"
            logger.warning("证据定位第 %d 次失败（%d 条）：%s", attempt + 1, len(chunk), last_error)
            if attempt < max_retries:
                prompt = (
                    "你上一次的输出不是合法 JSON。请严格按 "
                    '{"evidence":[{item_id, evidence_quote, evidence_location, coverage}]} 输出。'
                )
            continue
        return _parse_evidence(payload["evidence"], chunk)

    logger.error("证据定位最终失败：%s", last_error)
    return {item.id: Evidence(item_id=item.id, coverage=Coverage.none) for item in chunk}


def _parse_evidence(entries: list[Any], chunk: list[RubricItem]) -> dict[str, Evidence]:
    """解析一批定位结果；type/coverage 非法时按 none 处理。

    同一条要求允许多条证据（数量类要求）：第一条当主证据，其余进 spans，
    判定器与报告都能看到"写了 3 处"而不是"只写了 1 处"。
    """
    valid_ids = {item.id for item in chunk}
    grouped: dict[str, list[Evidence]] = {}

    for entry in entries:
        if not isinstance(entry, dict):
            continue
        item_id = str(entry.get("item_id") or "").strip()
        if item_id not in valid_ids:
            continue
        raw_coverage = str(entry.get("coverage") or "none").strip().lower()
        try:
            coverage = Coverage(raw_coverage)
        except ValueError:
            coverage = Coverage.none
        quote = str(entry.get("evidence_quote") or "").strip()
        location = str(entry.get("evidence_location") or "").strip()
        if coverage is not Coverage.none and not quote:
            # 说有证据却不给原文 → 视为没找到
            coverage = Coverage.none
        if coverage is Coverage.none:
            quote, location = "", ""
        grouped.setdefault(item_id, []).append(
            Evidence(
                item_id=item_id,
                evidence_quote=quote,
                evidence_location=location,
                coverage=coverage,
            )
        )

    parsed: dict[str, Evidence] = {}
    for item in chunk:
        parsed[item.id] = _merge_entries(item.id, grouped.get(item.id) or [])
    return parsed


def _merge_entries(item_id: str, entries: list[Evidence]) -> Evidence:
    """把同一条目的多条证据合并成一条：主证据取第一条，其余进 spans。"""
    usable = [entry for entry in entries if entry.coverage is not Coverage.none and entry.evidence_quote]
    if not usable:
        return Evidence(item_id=item_id, coverage=Coverage.none)
    main = usable[0]
    spans = [
        EvidenceSpan(quote=entry.evidence_quote, location=entry.evidence_location, coverage=entry.coverage)
        for entry in usable[1:]
    ]
    return Evidence(
        item_id=item_id,
        evidence_quote=main.evidence_quote,
        evidence_location=main.evidence_location,
        coverage=main.coverage,
        spans=spans,
    )


def _number_paragraphs(text: str) -> str:
    """给段落加编号，方便模型填 evidence_location，也方便人工核对。"""
    paragraphs = [para.strip() for para in re.split(r"\n\s*\n", text) if para.strip()]
    if not paragraphs:
        paragraphs = [text.strip()]
    return "\n\n".join(f"[P{index + 1}] {para}" for index, para in enumerate(paragraphs))


def _loads_json(raw: str) -> dict[str, Any] | None:
    if not raw:
        return None
    text = raw.strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    if fenced:
        text = fenced.group(1)
    else:
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end <= start:
            return None
        text = text[start : end + 1]
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


__all__ = ["locate_evidence", "EvidenceLocateError"]
