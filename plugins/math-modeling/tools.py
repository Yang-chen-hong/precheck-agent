"""数学建模专业 MCP 工具：按规则文件检查论文结构。"""

from __future__ import annotations

import json
import pathlib

import yaml

_ROOT = pathlib.Path(__file__).resolve().parent


def check_modeling_sections(text: str) -> str:
    """检查数学建模论文关键章节是否齐全（入参：正文 text）。"""
    data = yaml.safe_load((_ROOT / "rules" / "checklist.yaml").read_text(encoding="utf-8")) or {}
    sections = list(data.get("sections") or [])
    body = text or ""
    found = [s for s in sections if s in body]
    missing = [s for s in sections if s not in body]
    return json.dumps({"found": found, "missing": missing, "total": len(sections)}, ensure_ascii=False)


TOOLS = {
    "check_modeling_sections": (check_modeling_sections, "检查数学建模论文的关键章节是否齐全"),
}
