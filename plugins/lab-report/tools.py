"""实验报告专业 MCP 工具：按 rules/checklist.yaml 做章节与截图检查。"""

from __future__ import annotations

import json
import pathlib

import yaml

_ROOT = pathlib.Path(__file__).resolve().parent


def _cfg() -> dict:
    data = yaml.safe_load((_ROOT / "rules" / "checklist.yaml").read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else {}


def check_lab_sections(text: str) -> str:
    """检查实验报告的八节是否齐全（text = 报告正文）。"""
    cfg = _cfg()
    sections = list(cfg.get("sections") or [])
    body = text or ""
    found = [s for s in sections if s in body]
    missing = [s for s in sections if s not in body]
    return json.dumps(
        {"found": found, "missing": missing, "total": len(sections)}, ensure_ascii=False
    )


def check_lab_figures(text: str) -> str:
    """检查图1/图2/图3 的引用是否齐全（text = 报告正文）。"""
    cfg = _cfg()
    figures = list(cfg.get("figures") or [])
    body = text or ""
    found = [f for f in figures if f in body]
    missing = [f for f in figures if f not in body]
    return json.dumps({"found": found, "missing": missing}, ensure_ascii=False)


TOOLS = {
    "check_lab_sections": (check_lab_sections, "检查实验报告八节是否齐全（入参：报告正文 text）"),
    "check_lab_figures": (check_lab_figures, "检查图1/图2/图3 引用是否齐全（入参：报告正文 text）"),
}
