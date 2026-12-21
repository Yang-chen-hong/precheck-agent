"""写作规范（确定性检查）：占位符、中英文标点混用。

这些都是规则能判的事，不用调模型，也不会有幻觉。
"""

from __future__ import annotations

import re
from typing import Any

__all__ = ["check_text", "summarize_hygiene", "render_hygiene_md"]

_PLACEHOLDER = re.compile(
    r"(TODO|TBD|待补充|待完成|待完善|此处略|此处省略|略过|XXX|xxx|占位|【\s*填写)", re.IGNORECASE
)
_MIXED_PUNCT = re.compile(r"[\u4e00-\u9fff][,.;:?!]")


def check_text(text: str) -> dict[str, Any]:
    """返回一条稿件的规范问题。"""
    text = text or ""
    placeholders: dict[str, int] = {}
    for match in _PLACEHOLDER.finditer(text):
        token = match.group(0).lower()
        placeholders[token] = placeholders.get(token, 0) + 1
    mixed = _MIXED_PUNCT.findall(text)
    findings: list[dict[str, Any]] = []
    if placeholders:
        detail = "、".join(f"{k}×{v}" for k, v in sorted(placeholders.items(), key=lambda x: -x[1]))
        findings.append({"kind": "占位符", "detail": detail})
    if len(mixed) >= 3:
        findings.append({"kind": "中英文标点混用", "detail": f"中文后紧跟英文标点 {len(mixed)} 处"})
    return {"findings": findings, "issues": len(findings)}


def summarize_hygiene(texts: dict[str, str]) -> dict[str, Any]:
    rows = []
    for name, text in texts.items():
        res = check_text(text)
        rows.append({"name": name, **res})
    rows.sort(key=lambda r: r["issues"], reverse=True)
    return {
        "rows": rows,
        "with_issues": [r for r in rows if r["issues"]],
    }


def render_hygiene_md(result: dict[str, Any]) -> str:
    lines = ["## 六、写作规范检查（确定性）", ""]
    rows = result.get("with_issues") or []
    if not rows:
        lines.append("- 未发现占位符或明显的标点混用。")
        return "\n".join(lines)
    lines += ["| 学生 | 问题 | 说明 |", "|---|---|---|"]
    for row in rows:
        kinds = "；".join(f"{f['kind']}：{f['detail']}" for f in row["findings"])
        lines.append(f"| {row['name']} | {row['issues']} | {kinds} |")
    return "\n".join(lines)
