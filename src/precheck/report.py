"""报告生成：把 Finding 列表渲染成 markdown（人和老师都能直接看）。

设计取舍（答辩会被问"为什么不用 LLM 直接写报告"）：
- 报告结构固定（摘要 → 致命 → 警告 → 建议 → 全量明细），模板化才能保证每次格式一致、
  可以被 diff、可以被评测脚本解析；
- LLM 只负责"判语义"，不负责"排版"，避免同一份数据两次生成长得不一样。

用法：
    render_markdown(findings, meta, zip_name="xxx.zip", semantic_total=4)
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from .rules.engine import Finding, SubmissionMeta, summarize

SEVERITY_ORDER = {"critical": 0, "warning": 1, "suggestion": 2}
SEVERITY_LABEL = {"critical": "🔴 致命", "warning": "🟡 警告", "suggestion": "🔵 建议"}
STATUS_LABEL = {"violated": "未通过", "passed": "通过", "skipped": "跳过"}


def render_markdown(
    findings: list[Finding],
    meta: SubmissionMeta,
    *,
    zip_name: str = "",
    semantic_notes: list[dict] | None = None,
    semantic_total: int = 0,
) -> str:
    stats = summarize(findings)
    violated = sorted(
        [f for f in findings if f.violated],
        key=lambda f: (SEVERITY_ORDER.get(f.severity, 9), f.rule_id),
    )

    lines: list[str] = [
        "# 提交包预检报告",
        "",
        f"- 提交包：`{zip_name}`" if zip_name else "- 提交包：（未命名）",
        f"- 生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        f"- 文件数：{meta.file_count}　体积：{meta.total_bytes / 1024:.0f} KB",
        f"- 规则总计 {stats['total']} 条：通过 {stats['passed']}　未通过 {stats['violated']}　跳过 {stats['skipped']}",
    ]
    if semantic_total:
        # 必须写出来：否则读报告的人会以为"没通过 0 条"等于"全都查过了"
        lines.append(f"- 另有 {semantic_total} 条语义规则未判定（需 LLM，用 `precheck check` 跑）")
    lines.append("")

    # 结论摘要
    if stats["violated"] == 0:
        lines += ["## 结论", "", "✅ **全部确定性规则通过**，可以提交。", ""]
    else:
        gate = "不建议提交" if stats["critical"] > 0 else "建议修复后提交"
        lines += [
            "## 结论",
            "",
            f"❌ **{gate}**：{stats['critical']} 条致命、{stats['warning']} 条警告、{stats['suggestion']} 条建议。",
            "",
        ]

    # 按严重度分组
    for sev in ("critical", "warning", "suggestion"):
        group = [f for f in violated if f.severity == sev]
        if not group:
            continue
        lines += [f"## {SEVERITY_LABEL[sev]}（{len(group)} 条）", ""]
        lines += ["| 规则 | 说明 | 证据 |", "|---|---|---|"]
        for f in group:
            evidence = f.evidence.replace("|", "/")[:160]
            lines.append(f"| {f.rule_id} | {f.desc} | {evidence} |")
        lines.append("")

    # 语义层（LLM）结果
    if semantic_notes:
        lines += ["## 语义层判定（LLM，仅供参考）", ""]
        for note in semantic_notes:
            conf = note.get("confidence")
            conf_text = f"（置信度 {conf:.0%}）" if isinstance(conf, (int, float)) else ""
            lines.append(f"- **{note.get('rule', '?')}** {note.get('desc', '')}：{note.get('verdict', '')}{conf_text}")
        lines.append("")

    # 全量明细
    lines += ["## 全量明细", "", "| 规则 | 严重度 | 判定 | 说明 | 依据 |", "|---|---|---|---|---|"]
    for f in findings:
        lines.append(
            f"| {f.rule_id} | {f.severity} | {STATUS_LABEL.get(f.status, f.status)} "
            f"| {f.desc} | {f.evidence.replace('|', '/')[:120]} |"
        )
    lines.append("")
    return "\n".join(lines)


def write_report(
    findings: list[Finding],
    meta: SubmissionMeta,
    path: Path,
    *,
    zip_name: str = "",
    semantic_notes: list[dict] | None = None,
    semantic_total: int = 0,
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        render_markdown(
            findings,
            meta,
            zip_name=zip_name,
            semantic_notes=semantic_notes,
            semantic_total=semantic_total,
        ),
        encoding="utf-8",
    )
    return path
