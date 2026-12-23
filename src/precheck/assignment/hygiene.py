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
# 英文模板占位只认方括号/圆括号形式（[insert citation]），避免把 Insertion Sort 误判成占位符
_INSERT_SLOT = re.compile(r"[\[(]\s*insert[^\])\n]{0,40}[\]\)]", re.IGNORECASE)
_MIXED_PUNCT = re.compile(r"[\u4e00-\u9fff][,.;:?!]")


def _should_skip(line: str) -> bool:
    """参考文献、公式/LaTeX、链接等行本来就多用英文标点，不参与混用统计。"""
    s = line.strip()
    if not s:
        return True
    if re.match(r"^\[\d+\]", s):
        return True
    low = s.lower()
    if any(tok in low for tok in ("http", "doi", "et al", "www.", "j]", "m]", "c]", "r]")):
        return True
    if "$" in s or "\\" in s or "_{" in s or "^{" in s:
        return True
    ascii_n = len(re.findall(r"[0-9A-Za-z]", s))
    cjk_n = len(re.findall(r"[\u4e00-\u9fff]", s))
    return ascii_n > 2 * cjk_n + 8


def check_text(text: str) -> dict[str, Any]:
    """返回一条稿件的规范问题（参考文献/公式行不参与标点混用统计）。"""
    text = text or ""
    placeholders: dict[str, int] = {}
    for match in _PLACEHOLDER.finditer(text):
        token = match.group(0).lower()
        placeholders[token] = placeholders.get(token, 0) + 1
    for match in _INSERT_SLOT.finditer(text):
        token = match.group(0).strip().lower()
        placeholders[token] = placeholders.get(token, 0) + 1
    mixed: list[str] = []
    for line in text.splitlines():
        if _should_skip(line):
            continue
        mixed.extend(_MIXED_PUNCT.findall(line))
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
