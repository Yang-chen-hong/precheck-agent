"""Baseline：单段 prompt 一次性判定（对照组）。

存在的意义：证明"两段式"不是过度设计。
这个 baseline 就是"加个 prompt"能做到的最好程度——把要求和稿件一起给模型，
让它直接输出每条要求的判定与理由，不要求给原文证据、不给覆盖度。

评测时用同一批 case、同一个模型跑 baseline 与 two-stage，就能把
"拆分证据定位"这一步的增益单独隔离出来。
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from .llm import call_llm
from .schemas import CheckReport, Coverage, Evidence, Judgement, ReportRow, Rubric, RubricItem
from .schemas import Verdict

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """你是作业检查助手。给你一份老师的要求和一份学生稿件，请逐条判断是否达标。

输出 JSON：{"items":[{"id":"R1","desc":"要求要点","mandatory":true,"verdict":"达标|部分达标|缺失|不适用","reason":"理由"}]}

规则：只输出 JSON；判定要克制，看不清就写"部分达标"。"""

USER_PROMPT_TEMPLATE = """【老师的要求】
---
{requirement_text}
---

【学生稿件】
---
{submission_text}
---

逐条判断是否达标，输出 JSON。"""


async def run_baseline(
    requirement_text: str,
    submission_text: str,
    *,
    submission_name: str = "submission",
    assignment_id: str = "baseline",
) -> tuple[CheckReport, list[dict[str, Any]]]:
    """单段式基线：一次调用直接拿判定。

    Returns:
        (report, dropped)。baseline 不做证据定位，所以 `Evidence` 一律为 none。
    """
    prompt = USER_PROMPT_TEMPLATE.format(
        requirement_text=requirement_text[:20000],
        submission_text=_with_metadata(submission_text, submission_name)[:30000],
    )
    raw = await call_llm(prompt, SYSTEM_PROMPT)
    payload = _loads_json(raw) or {}
    entries = payload.get("items") or []

    rows: list[ReportRow] = []
    dropped: list[dict[str, Any]] = []
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            dropped.append({"index": index, "reason": "不是对象"})
            continue
        verdict_raw = str(entry.get("verdict") or "").strip()
        try:
            verdict = Verdict(verdict_raw)
        except ValueError:
            dropped.append({"index": index, "reason": f"非法 verdict：{verdict_raw}"})
            continue
        item = RubricItem(
            id=str(entry.get("id") or f"R{index + 1}"),
            desc=str(entry.get("desc") or "").strip() or "未命名要求",
            type="other",
            weight=3,
            mandatory=bool(entry.get("mandatory", True)),
            source_quote=str(entry.get("desc") or "").strip() or "（baseline 未保留原文）",
        )
        evidence = Evidence(item_id=item.id, evidence_quote="", evidence_location="", coverage=Coverage.none)
        judgement = Judgement(
            item_id=item.id,
            verdict=verdict,
            reason=str(entry.get("reason") or "").strip() or "（baseline 未给理由）",
            fix_suggestion="",
        )
        rows.append(ReportRow(item=item, evidence=evidence, judgement=judgement))

    report = CheckReport(
        assignment_id=assignment_id,
        submission_name=submission_name,
        rows=rows,
        dropped_items=dropped,
        rubric=Rubric(items=[row.item for row in rows]),
    )
    return report, dropped


def _with_metadata(submission_text: str, submission_name: str) -> str:
    """与 two-stage 保持一致的元信息（文件名 + 字数），保证对比公平。"""
    chars = len(re.sub(r"\s+", "", submission_text))
    header = f"【提交文件信息】文件名：{submission_name}；正文约 {chars} 字"
    return f"{header}\n\n{submission_text}"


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


__all__ = ["run_baseline"]
