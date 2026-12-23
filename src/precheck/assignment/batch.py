"""教师端批量检查：一份要求 + 一个班的稿件 → 班级报告 + 错误排名 + 教学建议。

流程：
1. 要求文档抽一次 rubric，全班复用（条目编号一致才能横向统计）
2. （可选）老师贴一段「参考答案/要点」→ 拆成 K1..Kn 条目，一起判
3. 逐份稿件：先定位证据、再只凭证据判定（与单人模式同一套两段式）
4. 汇总：每条要求的缺失/部分达标人数、错误率、排名、按类型的错误率
5. 自动给出教学建议（规则化，可解释，不是模型随口说的）
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any

from .llm import call_llm
from .pipeline import CheckResult, DocumentParseError, evaluate_with_rubric
from .requirement_extractor import extract_requirement
from .schemas import ItemType, Rubric, RubricItem, Verdict

logger = logging.getLogger(__name__)

__all__ = [
    "check_batch",
    "summarize",
    "render_class_report",
    "extract_reference_points",
]


# ---------- 参考答案 → 要点条目 ----------

REFERENCE_SYSTEM = """你是课程作业的参考答案解析器。把老师给的参考答案/要点拆成可逐条核对的要点。
只输出 JSON：{"points":[{"question":"第1题","point":"要点（一句话，可独立判断学生是否答到）","source_quote":"参考答案里的原文字符串"}]}
规则：
1. 每条必须能独立判断；不要补充参考答案里没有的内容；原文找不到的不要输出。
2. 要点属于某一题时，question 填「第 N 题」（如「第1题」）；参考答案按题号/编号组织；无法判断就填空字符串。
3. 同一题有多个评分点就拆成多条，都带同一个 question。"""

REFERENCE_USER = """把下面的参考答案拆成要点（保留题号）。

【参考答案】
---
{answer_key_text}
---

只输出 JSON。"""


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


async def extract_reference_points(answer_key_text: str) -> list[RubricItem]:
    """把参考答案/要点拆成 K1..Kn 条目。失败时返回空列表，不阻塞批量。"""
    text = (answer_key_text or "").strip()
    if not text:
        return []
    try:
        raw = await call_llm(REFERENCE_USER.format(answer_key_text=text[:12000]), REFERENCE_SYSTEM)
    except Exception as exc:  # noqa: BLE001
        logger.warning("参考答案解析失败：%s", exc)
        return []
    payload = _loads_json(raw) or {}
    points: list[RubricItem] = []
    for entry in payload.get("points") or []:
        if isinstance(entry, str):
            desc, quote = entry.strip(), entry.strip()
        elif isinstance(entry, dict):
            desc = str(entry.get("point") or entry.get("desc") or "").strip()
            quote = str(entry.get("source_quote") or desc).strip()
            question = str(entry.get("question") or "").strip()
        else:
            continue
        if not desc:
            continue
        qmatch = re.search(r"([0-9一二三四五六七八九十百]+)", question)
        if qmatch and not desc.startswith("第"):
            desc = f"第{qmatch.group(1)}题：{desc}"
        points.append(
            RubricItem(
                id=f"K{len(points) + 1}",
                desc=desc[:160],
                type=ItemType.content,
                weight=5,
                mandatory=True,
                source_quote=(quote or desc)[:200],
            )
        )
    logger.info("参考答案：拆出 %d 个要点", len(points))
    return points


# ---------- 批量 ----------


async def check_batch(
    requirement_text: str,
    submissions: list[tuple[str, str]],
    *,
    answer_key_text: str = "",
    max_parallel: int = 3,
    use_requirement: bool = True,
    plugin_context: str = "",
    plugin_name: str = "",
) -> tuple[Rubric, list[dict[str, Any]], list[dict[str, Any]]]:
    """批量检查。返回 (rubric, results, dropped)。

    use_requirement=False 时不抽「老师要求」条目，只保留参考答案要点（用于「只勾对错」）。
    """
    if use_requirement and (requirement_text or "").strip():
        rubric, dropped = await extract_requirement(
            requirement_text, plugin_context=plugin_context, plugin_name=plugin_name
        )
        logger.info("批量：抽取完成 %d 条要求（%d 条被丢弃）", len(rubric.items), len(dropped))
    else:
        rubric, dropped = Rubric(items=[]), []
        logger.info("批量：跳过「老师要求」抽取（未勾完整性）")

    if answer_key_text.strip():
        points = await extract_reference_points(answer_key_text)
        if points:
            rubric = rubric.model_copy(update={"items": rubric.items + points})
            logger.info("批量：合并参考答案要点 %d 条，共 %d 条", len(points), len(rubric.items))

    semaphore = asyncio.Semaphore(max_parallel)

    async def _one(name: str, text: str) -> dict[str, Any]:
        async with semaphore:
            try:
                result: CheckResult = await evaluate_with_rubric(
                    rubric, text, name, assignment_id=name, dropped=dropped
                )
                return {"name": name, "ok": True, "result": result}
            except (DocumentParseError, RuntimeError, ValueError) as exc:
                logger.warning("批量：%s 检查失败：%s", name, exc)
                return {"name": name, "ok": False, "error": str(exc)}

    results = await asyncio.gather(*(_one(name, text) for name, text in submissions))
    return rubric, list(results), dropped


# ---------- 汇总 ----------


def _advice(missing_rate: float, partial_rate: float) -> str:
    """规则化教学建议：只看两个比率，可解释。"""
    if missing_rate >= 50:
        return "多数人没写 → 下次课上统一讲，或给模板"
    if partial_rate >= 50:
        return "多数人写了但不完整 → 给一条合格样例/评分细则"
    if missing_rate + partial_rate >= 30:
        return "部分学生有问题 → 针对这几个人单独反馈"
    if missing_rate + partial_rate > 0:
        return "少数学生 → 个别提醒即可"
    return "全班都做到了"


def summarize(rubric: Rubric, results: list[dict[str, Any]]) -> dict[str, Any]:
    """把逐份结果汇总成班级视图：错误排名 / 类型 / 学生排名 / 建议。"""
    ok = [r for r in results if r.get("ok") and r.get("result") is not None]
    total = len(ok)

    by_item: dict[str, dict[str, Any]] = {}
    q_slots: dict[str, dict[str, Any]] = {}
    for item in rubric.items:
        qm = re.match(r"^第\s*([0-9一二三四五六七八九十百]+)\s*题", item.desc or "")
        if qm and item.id.startswith("K"):
            q_slots.setdefault(qm.group(1), {"label": f"第{qm.group(1)}题", "wrong": 0, "missing": 0, "partial": 0})
    students: list[dict[str, Any]] = []
    for result in ok:
        report = result["result"].report
        missing = [row for row in report.rows if row.judgement.verdict is Verdict.missing]
        hard_missing = [row for row in missing if row.item.mandatory]
        actionable = [
            row for row in report.rows
            if row.judgement.verdict in (Verdict.missing, Verdict.partial)
        ]
        actionable.sort(key=lambda row: row.severity_rank)
        students.append({
            "name": result["name"],
            "pass_rate": round(report.pass_rate() * 100, 1),
            "missing": len(missing),
            "hard_missing": len(hard_missing),
            "review": sum(1 for row in report.rows if row.judgement.needs_review),
            "risk": report.risk_level(),
            "top_issues": [row.item.desc[:40] for row in actionable[:2]],
        })
        student_wrong_q: set[str] = set()
        for row in report.rows:
            slot = by_item.setdefault(row.item.id, {
                "id": row.item.id,
                "desc": row.item.desc,
                "mandatory": row.item.mandatory,
                "weight": row.item.weight,
                "type": getattr(row.item.type, "value", str(row.item.type)),
                "missing": 0,
                "partial": 0,
            })
            if row.judgement.verdict is Verdict.missing:
                slot["missing"] += 1
                qm = __import__("re").match(r"^第\s*([0-9一二三四五六七八九十百]+)\s*题", row.item.desc or "")
                if qm and row.item.id.startswith("K"):
                    qslot = q_slots.setdefault(qm.group(1), {"label": f"第{qm.group(1)}题", "wrong": 0, "missing": 0, "partial": 0})
                    qslot["missing"] += 1
                    student_wrong_q.add(qm.group(1))
            elif row.judgement.verdict is Verdict.partial:
                slot["partial"] += 1
                qm = __import__("re").match(r"^第\s*([0-9一二三四五六七八九十百]+)\s*题", row.item.desc or "")
                if qm and row.item.id.startswith("K"):
                    qslot = q_slots.setdefault(qm.group(1), {"label": f"第{qm.group(1)}题", "wrong": 0, "missing": 0, "partial": 0})
                    qslot["partial"] += 1
                    student_wrong_q.add(qm.group(1))
        for qid in student_wrong_q:
            q_slots[qid]["wrong"] += 1

    items = list(by_item.values())
    for slot in items:
        slot["missing_rate"] = round(slot["missing"] / total * 100, 1) if total else 0.0
        slot["partial_rate"] = round(slot["partial"] / total * 100, 1) if total else 0.0
        slot["error_rate"] = round((slot["missing"] + slot["partial"]) / total * 100, 1) if total else 0.0
        slot["advice"] = _advice(slot["missing_rate"], slot["partial_rate"])
    items.sort(
        key=lambda s: (s["error_rate"], s["missing_rate"], s["mandatory"], s["weight"]),
        reverse=True,
    )

    # 按类型聚合
    by_type: dict[str, dict[str, Any]] = {}
    for slot in items:
        bucket = by_type.setdefault(slot["type"], {"type": slot["type"], "count": 0, "error_sum": 0.0})
        bucket["count"] += 1
        bucket["error_sum"] += slot["error_rate"]
    type_rows = [
        {"type": b["type"], "count": b["count"],
         "avg_error_rate": round(b["error_sum"] / b["count"], 1)}
        for b in by_type.values()
    ]
    type_rows.sort(key=lambda r: r["avg_error_rate"], reverse=True)

    # 学生排名（达标率降序；同分按硬性缺失升序）
    ranked = sorted(students, key=lambda s: (-s["pass_rate"], s["hard_missing"]))
    for index, student in enumerate(ranked, start=1):
        student["rank"] = index

    risk_counts: dict[str, int] = {}
    for student in students:
        risk_counts[student["risk"]] = risk_counts.get(student["risk"], 0) + 1

    questions = []
    for slot in q_slots.values():
        slot["total"] = total
        slot["error_rate"] = round(slot["wrong"] / total * 100, 1) if total else 0.0
        questions.append(slot)
    questions.sort(key=lambda q: (q["error_rate"], q["wrong"]), reverse=True)

    return {
        "students": total,
        "failed": len(results) - total,
        "requirement_count": len(rubric.items),
        "avg_pass_rate": round(sum(s["pass_rate"] for s in students) / total, 1) if total else 0.0,
        "risk_counts": risk_counts,
        "items": items,
        "type_rows": type_rows,
        "rows": students,
        "ranking": ranked,
        "answer_points": len([i for i in rubric.items if i.id.startswith("K")]),
        "questions": questions,
    }


# ---------- 渲染 ----------


def render_class_report(summary: dict[str, Any], *, top_n: int = 12) -> str:
    """班级报告（Markdown）：错误排名 + 类型 + 学生排名 + 教学建议。"""
    n = summary["students"]
    lines = [
        "# 班级作业检查报告",
        "",
        f"参与检查 **{n}** 份｜"
        + (
            f"参考答案要点 **{summary['answer_points']}** 条"
            if summary.get("answer_points")
            and summary["requirement_count"] == summary["answer_points"]
            else (
                f"要求 **{summary['requirement_count']}** 条"
                + (f"（含参考答案要点 **{summary['answer_points']}** 条）" if summary.get("answer_points") else "")
            )
        )
        + f"｜平均达标率 **{summary['avg_pass_rate']}%**｜风险分布 {summary['risk_counts']}"
        + (f"｜**{summary['failed']} 份检查失败**" if summary["failed"] else ""),
        "",
        "## 一、错误排名（按「缺失 + 部分达标」人数排序）",
        "",
        "| 排名 | 要求 | 类型 | 缺失 | 部分达标 | 错误率 | 建议 |",
        "|---|---|---|---|---|---|---|",
    ]
    for i, slot in enumerate(summary["items"][:top_n], 1):
        lines.append(
            f"| {i} | {slot['desc'][:34]} | {slot['type']} | "
            f"{slot['missing']}/{n} | {slot['partial']}/{n} | {slot['error_rate']}% | {slot['advice']} |"
        )
    if not summary["items"]:
        lines.append("| — | （没有可统计的条目） | | | | | |")

    if summary.get("questions"):
        lines += [
            "",
            "### 按题目错误人数",
            "",
            "| 题目 | 错误人数 | 错误率 |",
            "|---|---|---|",
        ]
        for q in summary["questions"]:
            lines.append(f"| {q['label']} | {q['wrong']}/{n} | {q['error_rate']}% |")

    lines += [
        "",
        "## 二、按类型看（哪一类要求最薄弱）",
        "",
        "| 类型 | 条目数 | 平均错误率 |",
        "|---|---|---|",
    ]
    type_label = {
        "content": "内容/论点", "format": "格式/排版", "quantity": "数量/字数",
        "cite": "引用/参考文献", "other": "其他",
    }
    for row in summary.get("type_rows", []):
        lines.append(f"| {type_label.get(row['type'], row['type'])} | {row['count']} | {row['avg_error_rate']}% |")

    lines += [
        "",
        "## 三、学生排名（达标率）",
        "",
        "| 排名 | 学生 | 达标率 | 缺失条目 | 硬性缺失 | 待复核 | 风险 |",
        "|---|---|---|---|---|---|---|",
    ]
    for student in summary.get("ranking", []):
        lines.append(
            f"| {student['rank']} | {student['name']} | {student['pass_rate']}% | "
            f"{student['missing']} | {student['hard_missing']} | {student.get('review', 0)} | {student['risk']} |"
        )

    lines += ["", "## 四、教学建议（规则化生成，可逐条核对）", ""]
    weak = [slot for slot in summary["items"] if slot["error_rate"] > 0][:5]
    if weak:
        for slot in weak:
            lines.append(
                f"- **{slot['desc'][:36]}**（错误率 {slot['error_rate']}%，缺 {slot['missing']}/{n}）：{slot['advice']}"
            )
    else:
        lines.append("- 全班所有条目都达标，无需补讲。")

    lines += [
        "",
        "> 口径：判定为逐条两段式（先证据、后判定）；要求文档抽一次、全班复用同一份清单；",
        "> 建议由固定规则生成（按缺失率/部分达标率分档），不是模型自由发挥。",
    ]
    return "\n".join(lines)
