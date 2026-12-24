"""第二段：逐条判定（judge）。

约束：只拿「条目 + 第一段证据」，不拿稿件全文。
理由：把全文喂进来，模型会绕开证据、用常识补判——这正是幻觉的主要来源。
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from .llm import call_llm

from .schemas import Coverage, Evidence, Judgement, RubricItem, Verdict

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """你是作业达标判定器。你只依据两样东西判定：一条检查要求，以及该要求在稿件中找到的证据。

硬性规则：
1. 只能使用给出的证据，禁止引入任何新的稿件内容或学科常识。
2. 判定四选一：
   - "达标"：证据完整支撑该要求
   - "部分达标"：证据只支撑一部分（如要求含两个要素，只找到一个）
   - "缺失"：coverage="none"，或证据不支持该要求
   - "不适用"：该要求与这份作业的类型明显不符（例如要求"提交源码"但这是纯理论作业，且要求本身允许）
3. fix_suggestion 必须具体：缺什么就写"补什么、写在哪一节"，不要写"请完善"。
4. reason 一句话，必须引用证据里的内容或说明"未找到相关段落"。
5. 证据可能有多条（数量类要求，如"至少 3 处原文"）：多段引文合起来支撑同一条要求，
   请按整体判断，不要因为第一条只写了一处就判部分达标。
6. 只输出 JSON，不要解释、不要 Markdown 代码块。"""

JUDGE_PROMPT_TEMPLATE = """请判定这条要求是否达标。

【检查要求】
- 编号：{item_id}
- 要点：{desc}
- 类型：{item_type}
- 是否硬性：{mandatory}
- 要求原文："{source_quote}"

【稿件中定位到的证据】
- 覆盖度：{coverage}
- 证据原文："{evidence_quote}"
- 位置：{evidence_location}
{extra_spans}

【输出 JSON】
{{"item_id": "{item_id}", "verdict": "达标|部分达标|缺失|不适用", "reason": "一句话理由", "fix_suggestion": "具体怎么改", "confidence": 0.0}}

confidence 是 0–1 的把握程度，只作参考，最终可靠度会由系统按证据重新校准。

现在输出 JSON。"""


class JudgeError(RuntimeError):
    """判定失败。"""


async def judge_items(
    pairs: list[tuple[RubricItem, Evidence]],
    *,
    max_retries: int = 1,
) -> dict[str, Judgement]:
    """逐条判定。

    Args:
        pairs: (条目, 证据) 列表。
        max_retries: 单条 JSON 解析失败时的重试次数。

    Returns:
        {item_id: Judgement}。失败的条目会退化为"部分达标 + 需人工复核"，不会静默丢弃。
    """
    import asyncio

    semaphore = asyncio.Semaphore(6)  # 并发 6 条：太快会被服务端限流

    async def _one(item, evidence):
        async with semaphore:
            return item.id, await _judge_one(item, evidence, max_retries=max_retries)

    # 串行 15 条约 150 秒，并发 6 条降到 30 秒上下
    judged = await asyncio.gather(*(_one(item, ev) for item, ev in pairs))
    return dict(judged)


async def _judge_one(
    item: RubricItem,
    evidence: Evidence,
    *,
    max_retries: int,
) -> Judgement:
    # coverage=none 时不需要调用模型：没有证据就是缺失（除非条目本身被标为不适用）
    if evidence.coverage is Coverage.none:
        return Judgement(
            item_id=item.id,
            verdict=Verdict.missing,
            reason="稿件中未找到能支撑该要求的段落",
            fix_suggestion=_default_fix(item),
        )

    prompt = JUDGE_PROMPT_TEMPLATE.format(
        item_id=item.id,
        desc=item.desc,
        item_type=item.type.value,
        mandatory="是" if item.mandatory else "否",
        coverage=evidence.coverage.value,
        source_quote=item.source_quote,
        evidence_quote=evidence.evidence_quote,
        evidence_location=evidence.evidence_location or "未标注",
        extra_spans=_spans_block(evidence),
    )

    for attempt in range(max_retries + 1):
        raw = await call_llm(prompt, system_prompt=SYSTEM_PROMPT)
        payload = _loads_json(raw)
        judgement = _parse_judgement(payload, item) if payload else None
        if judgement is not None:
            return judgement
        logger.warning(
            "判定第 %d 次解析失败（%s）：%s", attempt + 1, item.id, (raw or "")[:80]
        )
        if attempt < max_retries:
            prompt = (
                f"你上一次的输出不是合法 JSON。请只输出 "
                f'{{"item_id":"{item.id}","verdict":"达标|部分达标|缺失|不适用",'
                f'"reason":"...","fix_suggestion":"...","confidence":0.0}}'
            )

    return Judgement(
        item_id=item.id,
        verdict=Verdict.partial,
        reason="判定输出无法解析，已降级为部分达标，建议人工复核",
        fix_suggestion=_default_fix(item),
        model_confidence=0.0,
        source="llm",
    )


def _parse_judgement(payload: dict[str, Any], item: RubricItem) -> Judgement | None:
    verdict_raw = str(payload.get("verdict") or "").strip()
    try:
        verdict = Verdict(verdict_raw)
    except ValueError:
        return None

    reason = str(payload.get("reason") or "").strip()
    fix = str(payload.get("fix_suggestion") or "").strip()
    model_confidence = _as_confidence(payload.get("confidence"))

    # 逻辑一致性校验：coverage=none 却被判"达标"，这种自相矛盾直接纠正
    if verdict is Verdict.pass_ and not reason:
        return None

    return Judgement(
        item_id=item.id,
        verdict=verdict,
        reason=reason or "（模型未给出理由）",
        fix_suggestion=fix or _default_fix(item),
        model_confidence=model_confidence,
        source="llm",
    )


def _spans_block(evidence: Evidence) -> str:
    """把多片段证据拼成提示里的附加段落；没有片段时留空行，不破坏模板。"""
    spans = [span for span in evidence.spans if span.quote]
    if not spans:
        return ""
    lines = ["- 其余证据片段："]
    for index, span in enumerate(spans, start=1):
        location = span.location or "未标注"
        lines.append(f'  {index}. 「{span.quote[:200]}」（{location}，覆盖度 {span.coverage.value}）')
    return "\n".join(lines)


def _as_confidence(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return max(0.0, min(1.0, number))


def _default_fix(item: RubricItem) -> str:
    """按类型给一个可执行的默认修改建议，避免"请完善"这种空话。"""
    mapping = {
        "format": "按老师要求调整文件格式/命名/排版，改完重新导出。",
        "content": f"在报告中补一节，对应「{item.desc}」，写清做法与依据。",
        "quantity": f"补充内容直到满足「{item.desc}」的数量要求。",
        "cite": "补上参考文献列表，并在正文引用处标注序号。",
        "other": f"对照「{item.desc}」补充缺失内容。",
    }
    return mapping.get(item.type.value, mapping["other"])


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


__all__ = ["judge_items", "JudgeError"]
