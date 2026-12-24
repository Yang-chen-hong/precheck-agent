"""证据验证 Agent：判定器（judge）之外的第二判官。

为什么需要它（答辩会问"你凭什么信模型的判定"）：
judge 是「自己判、自己声明有证据」，一旦引文是模型改写出来的、或者覆盖度与结论对不上，
报告里就会出现一条看起来很确定的错判，而置信度那一路信号也被这条假证据带高。
这个 Agent 不复用 judge 的 prompt 与上下文，独立做四件事：

  1. 引文核验（确定性）：引文能不能在稿件原文里逐字找到；
  2. 自洽核验（确定性）：覆盖度与判定是否说得通（完整证据却判缺失、没有证据却判达标）；
  3. 冲突核验（确定性）：规则通道是否给出相反结论；
  4. 模型复核（按需）：前 3 项都过、但结论仍可能过松/过严时，让第二个 Agent 只看
     「证据 + 判定」独立表态。

处置原则：**只降级，不翻案**。
verifier 不把「达标」改成「缺失」—— 改判需要完整上下文，而指出疑点只需要局部证据，
后者可靠得多。所以它只做两件事：下调 confidence、置 needs_review，交人工复核。

成本控制：确定性能核的绝不调模型；模型复核只落在少数"吃不准"的条目上
（引文只能近似匹配、模型自报把握低、证据完整却只判部分达标）。
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any, Iterable

from .llm import call_llm
from .schemas import Coverage, Evidence, Judgement, RubricItem, Verdict, _normalize

logger = logging.getLogger(__name__)

# 验证不通过时对置信度打折：保留"这条曾有结论"的信息，但明确低于门槛
FLAG_PENALTY = 0.5
_VERIFY_CONCURRENCY = 6

AGENT_SYSTEM = """你是判定复核员（第二判官）。你不重新判作业，只回答一个问题：
给出的判定，与给出的证据是否一致？

规则：
1. 只看给出的证据，禁止脑补稿件里没有的内容；
2. 证据只支撑一半却判「达标」、证据说的是别的要素、理由与引文对不上 → agree=false；
3. 证据确实支撑该判定 → agree=true，不要因为"可以更好"就否定；
4. note 一句话，点出证据里的关键词，或指出缺什么；
5. 只输出 JSON，不要解释、不要 Markdown 代码块。"""

AGENT_PROMPT = """请复核下面这条判定的内部一致性。

【检查要求】{item_id}：{desc}
【要求原文】"{source_quote}"

【稿件中的证据】
- 覆盖度：{coverage}
- 引文："{quote}"
- 位置：{location}

【被判定的结论】
- 判定：{verdict}
- 理由：{reason}

判定与证据是否一致？输出 JSON：
{{"agree": true, "note": "一句话说明"}}"""


async def verify_judgements(
    triples: Iterable[tuple[RubricItem, Evidence, Judgement]],
    *,
    submission_text: str,
    rule_agrees: dict[str, bool | None] | None = None,
    use_agent: bool = True,
) -> dict[str, Judgement]:
    """对每条判定做交叉验证，返回更新后的判定表（按 item_id）。

    Args:
        triples: (条目, 定位后的证据, 校准后的判定)。
        submission_text: 稿件原文，用于引文核验。
        rule_agrees: 规则通道是否给出相同判定；None 表示规则没覆盖。
        use_agent: 是否启用模型复核；单测/离线评测可关掉。
    """
    agreements = rule_agrees or {}
    text = submission_text or ""
    results: dict[str, Judgement] = {}
    pending: list[tuple[RubricItem, Evidence, Judgement]] = []

    for item, evidence, judgement in triples:
        issue = _deterministic_issue(item, evidence, judgement, text, agreements.get(item.id))
        if issue is not None:
            results[item.id] = _flag(judgement, issue[0], issue[1], by="rules")
            continue
        results[item.id] = judgement.model_copy(
            update={
                "verification": "passed",
                "verified_by": "rules",
                "verification_note": "引文可定位、判定与覆盖度自洽",
            }
        )
        if use_agent and _needs_agent(judgement, evidence):
            pending.append((item, evidence, results[item.id]))

    if not pending:
        return results

    opinions = await _agent_check(pending)
    for item_id, (agree, note) in opinions.items():
        base = results[item_id]
        if agree is None:
            # 复核 Agent 挂了不影响整体：保留确定性结论，只在备注里留痕
            results[item_id] = base.model_copy(
                update={
                    "verification_note": f"{base.verification_note}；模型复核不可用（{note}）"
                }
            )
        elif agree:
            suffix = f"：{note}" if note else ""
            results[item_id] = base.model_copy(
                update={
                    "verified_by": "rules+agent",
                    "verification_note": f"{base.verification_note}；模型复核一致{suffix}",
                }
            )
        else:
            results[item_id] = _flag(
                base, "模型复核", note or "复核 Agent 认为判定与证据不一致", by="rules+agent"
            )

    return results


def _deterministic_issue(
    item: RubricItem,
    evidence: Evidence,
    judgement: Judgement,
    text: str,
    rule_agrees: bool | None,
) -> tuple[str, str] | None:
    """三项确定性核验，返回 (检查名, 疑点) 或 None。

    规则通道的"引文"是代码从原文拼出来的（可能截断、多条拼接），
    不参与逐字核验 —— 它本身就是确定性结果，没有编造的余地。
    """
    quote = (evidence.evidence_quote or "").strip()
    if judgement.source != "rule" and quote and evidence.coverage is not Coverage.none:
        if not _quote_in_text(quote, text):
            return "引文核验", "引文无法在原文中定位，疑似改写或编造"
    if judgement.source != "rule":
        # 多片段证据逐个核验：只要有一段是编的，这条结论就不能当自动结论
        span_quotes = [span.quote.strip() for span in evidence.spans if span.quote.strip()]
        bad = [span for span in span_quotes if not _quote_in_text(span, text)]
        if bad:
            return "引文核验", f"{len(bad)}/{len(span_quotes)} 个证据片段无法在原文中定位"

    if judgement.verdict is Verdict.pass_ and evidence.coverage is Coverage.none:
        return "自洽核验", "判定为达标，但没有任何证据支撑"
    if judgement.verdict is Verdict.missing and evidence.coverage is Coverage.full:
        return "自洽核验", "证据完整，却判定为缺失"
    if judgement.verdict is Verdict.pass_ and evidence.coverage is Coverage.partial:
        return "自洽核验", "证据只支撑一部分，却判定为完全达标"
    if rule_agrees is False:
        return "冲突核验", "规则通道给出相反结论"
    return None


def _needs_agent(judgement: Judgement, evidence: Evidence) -> bool:
    """哪些条目值得再花一次模型调用：确定性核验看不出问题、但结论仍可能偏。"""
    if judgement.source == "rule":
        return False
    if evidence.evidence_quote and evidence.start_offset is None:
        return True  # 引文只是近似匹配，位置坐不实
    if judgement.verdict is Verdict.partial and evidence.coverage is Coverage.full:
        return True  # 证据完整却只判部分达标：可能判得过严
    if (
        judgement.verdict is Verdict.pass_
        and judgement.model_confidence is not None
        and judgement.model_confidence < 0.6
    ):
        return True  # 自己都没把握却给了达标
    return False


async def _agent_check(
    pending: list[tuple[RubricItem, Evidence, Judgement]],
) -> dict[str, tuple[bool | None, str]]:
    """并发跑模型复核，返回 {item_id: (是否一致, 说明)}；None 表示没拿到结论。"""
    semaphore = asyncio.Semaphore(_VERIFY_CONCURRENCY)

    async def _one(item: RubricItem, evidence: Evidence, judgement: Judgement):
        async with semaphore:
            prompt = AGENT_PROMPT.format(
                item_id=item.id,
                desc=item.desc,
                source_quote=item.source_quote,
                coverage=evidence.coverage.value,
                quote=(evidence.evidence_quote or "（无）")[:300],
                location=evidence.evidence_location or "未标注",
                verdict=judgement.verdict.value,
                reason=judgement.reason,
            )
            try:
                raw = await call_llm(prompt, system_prompt=AGENT_SYSTEM)
            except Exception as exc:  # noqa: BLE001 - 复核失败不能影响主报告
                logger.warning("`%s` 模型复核失败：%s", item.id, exc)
                return item.id, (None, f"{type(exc).__name__}，仅确定性核验")  # type: ignore[return-value]
            return item.id, _parse_opinion(raw)

    pairs = await asyncio.gather(*(_one(*triple) for triple in pending))
    return dict(pairs)


def _parse_opinion(raw: str) -> tuple[bool | None, str]:
    payload = _load_json(raw)
    if payload is None or "agree" not in payload:
        return None, "输出不是可解析的 JSON"
    agree = payload.get("agree")
    if isinstance(agree, str):
        agree = agree.strip().lower() in {"true", "yes", "1", "是", "一致"}
    note = str(payload.get("note") or "").strip()
    return bool(agree), note


def _load_json(raw: str) -> dict[str, Any] | None:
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


def _quote_in_text(quote: str, text: str) -> bool:
    """引文是否真在原文里：先精确（归一化后子串），再模糊兜底。"""
    needle = _normalize(quote)
    if not needle:
        return False
    haystack = _normalize(text)
    if not haystack:
        return False
    if needle in haystack:
        return True
    try:
        from rapidfuzz import fuzz

        if len(needle) >= 8:
            return fuzz.partial_ratio(needle, haystack) >= 92
    except ImportError:  # 没装 rapidfuzz 就只认精确匹配
        pass
    return False


def _flag(judgement: Judgement, check: str, note: str, *, by: str) -> Judgement:
    """验证不通过：降置信度 + 标人工复核，判定本身不动。"""
    reason = f"证据验证未通过（{check}）：{note}"
    review_reason = f"{judgement.review_reason}；{reason}" if judgement.review_reason else reason
    return judgement.model_copy(
        update={
            "confidence": round(judgement.confidence * FLAG_PENALTY, 3),
            "needs_review": True,
            "review_reason": review_reason,
            "verification": "flagged",
            "verified_by": by,
            "verification_note": f"{check}：{note}",
        }
    )


__all__ = ["verify_judgements"]
