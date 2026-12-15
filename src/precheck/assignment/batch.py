"""教师端批量检查：一份要求 + 一个班的稿件 → 班级共性报告。

做这件事的动机（答辩被问"问题不够关键"）：
学生自查的价值上限低；同一套判定换成教师视角，一次看一个班，
输出"全班都缺哪几条"，价值从"个人返工"变成"教学反馈"。

关键设计：
- 要求文档只抽一次 rubric，全班复用（省 N-1 次调用，且条目编号一致才能统计）
- 稿件并发检查（默认 3），单份失败不影响其他份
- 汇总：每条要求的缺失人数/缺失率、每份的达标率与风险等级
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from .pipeline import CheckResult, DocumentParseError, evaluate_with_rubric
from .requirement_extractor import extract_requirement
from .schemas import Rubric, Verdict

logger = logging.getLogger(__name__)

__all__ = ["check_batch", "summarize", "render_class_report"]


async def check_batch(
    requirement_text: str,
    submissions: list[tuple[str, str]],
    *,
    max_parallel: int = 3,
) -> tuple[Rubric, list[dict[str, Any]], list[dict[str, Any]]]:
    """批量检查。

    Args:
        requirement_text: 老师的要求文档正文。
        submissions: [(提交文件名, 稿件正文)]。
        max_parallel: 同时检查几份（模型侧有限流，3 是稳妥值）。

    Returns:
        (rubric, results, dropped)。results 每项 {"name", "ok", "result"|"error"}。
    """
    rubric, dropped = await extract_requirement(requirement_text)
    logger.info("批量：抽取完成 %d 条要求（%d 条被丢弃）", len(rubric.items), len(dropped))

    semaphore = asyncio.Semaphore(max_parallel)

    async def _one(name: str, text: str) -> dict[str, Any]:
        async with semaphore:
            try:
                result: CheckResult = await evaluate_with_rubric(
                    rubric,
                    text,
                    name,
                    assignment_id=name,
                    dropped=dropped,
                )
                return {"name": name, "ok": True, "result": result}
            except (DocumentParseError, RuntimeError, ValueError) as exc:
                logger.warning("批量：%s 检查失败：%s", name, exc)
                return {"name": name, "ok": False, "error": str(exc)}

    results = await asyncio.gather(*(_one(name, text) for name, text in submissions))
    return rubric, list(results), dropped


def summarize(rubric: Rubric, results: list[dict[str, Any]]) -> dict[str, Any]:
    """把逐份结果汇总成班级视图。"""
    ok = [r for r in results if r.get("ok") and r.get("result") is not None]
    total = len(ok)

    by_item: dict[str, dict[str, Any]] = {}
    students: list[dict[str, Any]] = []
    for result in ok:
        report = result["result"].report
        missing = [row for row in report.rows if row.judgement.verdict is Verdict.missing]
        hard_missing = [row for row in missing if row.item.mandatory]

        # 每份稿件"先改什么"：硬性缺失优先，其次部分达标，按权重降序
        actionable = [row for row in report.rows
                      if row.judgement.verdict in (Verdict.missing, Verdict.partial)]
        actionable.sort(key=lambda row: row.severity_rank)
        students.append({
            "name": result["name"],
            "pass_rate": round(report.pass_rate() * 100, 1),
            "missing": len(missing),
            "hard_missing": len(hard_missing),
            "risk": report.risk_level(),
            "top_issues": [row.item.desc[:40] for row in actionable[:2]],
        })

        for row in report.rows:
            slot = by_item.setdefault(row.item.id, {
                "id": row.item.id,
                "desc": row.item.desc,
                "mandatory": row.item.mandatory,
                "weight": row.item.weight,
                "missing": 0,
                "partial": 0,
            })
            if row.judgement.verdict is Verdict.missing:
                slot["missing"] += 1
            elif row.judgement.verdict is Verdict.partial:
                slot["partial"] += 1

    items = list(by_item.values())
    for slot in items:
        slot["missing_rate"] = round(slot["missing"] / total * 100, 1) if total else 0.0
    # 共性排序：缺失 + 部分达标的人数越多越靠前；同样人数时硬性、权重优先
    items.sort(key=lambda s: (s["missing"] + s["partial"], s["mandatory"], s["weight"]), reverse=True)

    risk_counts: dict[str, int] = {}
    for student in students:
        risk_counts[student["risk"]] = risk_counts.get(student["risk"], 0) + 1

    return {
        "students": total,
        "failed": len(results) - total,
        "requirement_count": len(rubric.items),
        "avg_pass_rate": round(sum(s["pass_rate"] for s in students) / total, 1) if total else 0.0,
        "risk_counts": risk_counts,
        "items": items,
        "rows": students,
    }


def render_class_report(summary: dict[str, Any], *, top_n: int = 8) -> str:
    """班级报告（Markdown）。"""
    lines = [
        "# 班级作业检查报告",
        "",
        f"参与检查 **{summary['students']}** 份｜要求 **{summary['requirement_count']}** 条｜"
        f"平均达标率 **{summary['avg_pass_rate']}%**｜"
        f"风险分布 {summary['risk_counts']}"
        + (f"｜**{summary['failed']} 份检查失败**" if summary["failed"] else ""),
        "",
        "## 一、班级共性缺失（按「缺失 + 部分达标」人数排序）",
        "",
        "| 要求 | 硬性 | 缺失人数 | 缺失率 | 部分达标 |",
        "|---|---|---|---|---|",
    ]
    for slot in summary["items"][:top_n]:
        lines.append(
            f"| {slot['desc'][:36]} | {'硬性' if slot['mandatory'] else '建议'} | "
            f"{slot['missing']}/{summary['students']} | {slot['missing_rate']}% | {slot['partial']} |"
        )
    if not summary["items"]:
        lines.append("| （没有可统计的条目） | | | | |")

    lines += [
        "",
        "## 二、逐份结果",
        "",
        "| 学生 | 达标率 | 缺失条目 | 硬性缺失 | 风险 | 先改这什么 |",
        "|---|---|---|---|---|---|",
    ]
    for row in sorted(summary["rows"], key=lambda r: (r["hard_missing"], -r["pass_rate"])):
        issues = "；".join(row["top_issues"]) or "—"
        lines.append(
            f"| {row['name']} | {row['pass_rate']}% | {row['missing']} | {row['hard_missing']} | "
            f"{row['risk']} | {issues[:48]} |"
        )

    lines += [
        "",
        "> 口径：判定仍是逐条两段式（先证据后判定），只是要求文档抽一次、全班复用同一份清单；",
        "> 所以同一列在不同学生之间可比。",
    ]
    return "\n".join(lines)
