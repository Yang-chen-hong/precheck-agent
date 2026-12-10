"""把 docs/ 下所有 Markdown 按编号合并成一份合集（带目录与章节锚点）。

用法：
    python scripts/build_docs_bundle.py

输出：docs/合集.md
"""
from __future__ import annotations

import re
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
OUT = DOCS / "合集.md"


def slugify(title: str) -> str:
    """GitHub 风格锚点：小写、去标点、空格转连字符。"""
    text = title.strip().lower()
    text = re.sub(r"[^\w\s\-]", "", text)  # 去掉中英文标点（保留下划线/空格/连字符）
    text = re.sub(r"\s+", "-", text)
    return text


def main() -> None:
    files = sorted(p for p in DOCS.glob("*.md") if p.name != OUT.name)

    chapters: list[tuple[str, str, Path]] = []
    for path in files:
        text = path.read_text("utf-8")
        lines = text.splitlines()
        title = "未命名"
        body_start = 0
        for i, line in enumerate(lines):
            if line.startswith("# "):
                title = line[2:].strip()
                body_start = i + 1
                break
        body = "\n".join(lines[body_start:]).lstrip("\n")
        chapters.append((title, slugify(title), path))

    out: list[str] = [
        "# 提交包预检 Agent（Submission Quality Gate）· 课程设计文档合集",
        "",
        f"> 202530224014 杨陈宏 · {date.today():%Y-%m-%d}",
        "",
        f"本文档合集由 `docs/` 下 {len(chapters)} 份 Markdown 按编号顺序合并生成"
        "（`python scripts/build_docs_bundle.py`）。",
        "每章开头标注了源文件路径，便于对照代码与仓库原文。",
        "",
        "## 目录",
        "",
    ]
    out += [f"- [{title}](#{anchor})  ·  `{path.name}`" for title, anchor, path in chapters]
    out += ["", "---", ""]

    for title, anchor, path in chapters:
        text = path.read_text("utf-8")
        lines = text.splitlines()
        body_start = next((i + 1 for i, line in enumerate(lines) if line.startswith("# ")), 0)
        body = "\n".join(lines[body_start:]).lstrip("\n")
        out += [
            f'<a id="{anchor}"></a>',
            "",
            f"# {title}",
            "",
            f"> 来源：`docs/{path.name}`",
            "",
            body,
            "",
            "---",
            "",
        ]

    OUT.write_text("\n".join(out), "utf-8")
    print(f"已生成 {OUT.relative_to(ROOT)}：{len(chapters)} 章，{OUT.stat().st_size / 1024:.0f} KB")


if __name__ == "__main__":
    main()
