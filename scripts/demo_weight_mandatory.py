"""演示：权重（weight）与是否硬性（mandatory）如何决定报告的回答。

数据来源：评测输出 JSON（已包含每条条目的 weight / mandatory / verdict）。

用法（在 precheck-agent 根目录）：
    python scripts/demo_weight_mandatory.py assignment/evals/out/run_twostage.json
"""

from __future__ import annotations

import json
import pathlib
import sys

VERDICT_RANK = {"缺失": 0, "部分达标": 1, "达标": 2, "不适用": 3}


def load_rows(path: pathlib.Path, case_id: str | None = None):
    data = json.loads(path.read_text(encoding="utf-8"))
    runs = data if isinstance(data, list) else [data]
    for run in runs:
        if case_id and run.get("case_id") != case_id:
            continue
        rows = run.get("rows") or []
        if rows:
            return run.get("case_id", "?"), rows
    raise SystemExit("没有找到带 rows 的 case")


def risk_level(rows) -> str:
    """与 schemas.CheckReport.risk_level 同一口径。"""
    missing_mandatory = [
        r for r in rows if r.get("mandatory") and r.get("verdict") == "缺失"
    ]
    if missing_mandatory:
        return "高"
    partials = [r for r in rows if r.get("verdict") == "部分达标"]
    judged = [r for r in rows if r.get("verdict") != "不适用"]
    passed = [r for r in judged if r.get("verdict") == "达标"]
    rate = len(passed) / len(judged) if judged else 0.0
    if len(partials) >= 2 or rate < 0.8:
        return "中"
    return "低"


def priority_rows(rows):
    """优先修改清单：缺失 > 部分达标，同组按权重降序。"""
    actionable = [r for r in rows if r.get("verdict") in ("缺失", "部分达标")]
    return sorted(
        actionable,
        key=lambda r: (VERDICT_RANK.get(r.get("verdict"), 9), -(int(r.get("weight") or 0))),
    )


def main() -> int:
    path = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "assignment/evals/out/run_twostage.json")
    case_id = sys.argv[2] if len(sys.argv) > 2 else None
    cid, rows = load_rows(path, case_id)

    lines = [f"# 权重与硬性如何影响回答（案例 {cid}）", ""]
    lines.append("## 1 抽取出来的条目（模型现场抽的，代码里没有这些字）")
    lines.append("")
    lines.append("| id | 说明 | weight | mandatory | 来源原文 |")
    lines.append("|---|---|---|---|---|")
    for r in rows[:12]:
        lines.append(
            f"| {r.get('item_id')} | {str(r.get('desc'))[:26]} | {r.get('weight')} | "
            f"{'硬性' if r.get('mandatory') else '建议'} | {str(r.get('source_quote'))[:26]} |"
        )

    hard = [r for r in rows if r.get("mandatory")]
    lines += [
        "",
        f"共 {len(rows)} 条：硬性 {len(hard)} 条，建议 {len(rows) - len(hard)} 条。",
        "",
        "## 2 风险等级由「硬性缺失」决定（代码规则，不是模型说的）",
        "",
        f"实际：{len([r for r in rows if r.get('mandatory') and r.get('verdict') == '缺失'])} 条硬性缺失 "
        f"→ 风险等级 **{risk_level(rows)}**",
    ]

    # 反事实：把 mandatory 全部改 False，看风险等级怎么变
    soft_rows = [dict(r, mandatory=False) for r in rows]
    lines += [
        f"反事实（若全部改成「建议」）：风险等级 **{risk_level(soft_rows)}**",
        "",
        "> 同一份判定结果、同一批条目，只改 mandatory 字段，结论就变——"
        "这就是「是否硬性决定回答」的物理位置（`schemas.CheckReport.risk_level`）。",
        "",
        "## 3 优先修改清单由权重决定顺序",
        "",
        "| 顺序 | id | weight | 硬性 | 判定 | 说明 |",
        "|---|---|---|---|---|---|",
    ]
    for i, r in enumerate(priority_rows(rows)[:8], 1):
        lines.append(
            f"| {i} | {r.get('item_id')} | {r.get('weight')} | "
            f"{'硬性' if r.get('mandatory') else '建议'} | {r.get('verdict')} | {str(r.get('desc'))[:26]} |"
        )

    lines += [
        "",
        "排序规则（`ReportRow.severity_rank`）：判定严重度优先，同组按 weight 降序；"
        "报告里前缀为「必须改 / 建议改」由 mandatory 决定（`report.py:95`）。",
    ]

    text = "\n".join(lines)
    print(text)
    out = pathlib.Path(path).with_name(path.stem + "_weight_demo.md")
    out.write_text(text, encoding="utf-8")
    print(f"\n已写入 {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
