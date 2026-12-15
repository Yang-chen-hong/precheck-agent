"""格式无关性验证：同一份稿件转成 md / txt / docx / pdf，分别解析并比对。

用法（在 precheck-agent 根目录）：
    .venv\\Scripts\\python.exe scripts\\check_format_equivalence.py ^
        --case-dir assignment/evals/data_real --limit 1 --llm

--llm 会真的跑一遍 run_check（每种格式各一次），用来比较"逐条判定"是否一致。
不加 --llm 时只比较解析结果与确定性判定（字数、章节、能算的条目），不花钱。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import pathlib
import re
import sys
import tempfile
from typing import Any

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from precheck.assignment import parse_document  # noqa: E402
from precheck.assignment.evidence_locator import locate_evidence  # noqa: E402
from precheck.assignment.format_checks import collect_facts, precheck, split_sections  # noqa: E402
from precheck.assignment.judge import judge_items  # noqa: E402
from precheck.assignment.pipeline import _with_metadata  # noqa: E402
from precheck.assignment.requirement_extractor import extract_requirement  # noqa: E402


async def _verdicts_with_rubric(rubric, submission_text: str, name: str) -> dict[str, str]:
    """用同一份 rubric 跑定位+判定（不重新抽取），这样跨格式比较才是可比的。"""
    context = _with_metadata(submission_text, name)
    evidence = await locate_evidence(rubric.items, context)
    facts = collect_facts(name, submission_text)
    for item_id, computed in precheck(rubric.items, facts, submission_text).items():
        evidence[item_id] = computed
    judgements = await judge_items([(item, evidence[item.id]) for item in rubric.items])
    return {item.id: judgements[item.id].verdict.value for item in rubric.items}

FONT = r"C:\Windows\Fonts\simhei.ttf"
PAGE_MARK = re.compile(r"\[第\s*\d+\s*页\]")


def _md_to_docx(md: str, out: pathlib.Path) -> None:
    from docx import Document

    doc = Document()
    for line in md.splitlines():
        s = line.rstrip()
        if not s:
            continue
        if s.startswith("### "):
            doc.add_heading(s[4:].strip(), level=3)
        elif s.startswith("## "):
            doc.add_heading(s[3:].strip(), level=2)
        elif s.startswith("# "):
            doc.add_heading(s[2:].strip(), level=1)
        else:
            doc.add_paragraph(s)
    doc.save(str(out))


def _md_to_pdf(md: str, out: pathlib.Path) -> None:
    from fpdf import FPDF

    pdf = FPDF(format="A4")
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.add_font("cn", "", FONT)
    pdf.set_font("cn", size=11)
    pdf.add_page()
    for line in md.splitlines():
        s = line.strip()
        if s.startswith("#"):
            s = s.lstrip("#").strip()
        if s:
            pdf.multi_cell(0, 7, s)
            pdf.ln(1)
    pdf.output(str(out))


def _facts_of(parsed: str):
    return {
        "chars": len(re.sub(r"\s+", "", PAGE_MARK.sub("", parsed))),
        "sections": len(split_sections(parsed)),
    }


async def check_case(case: pathlib.Path, *, with_llm: bool, tmp: pathlib.Path) -> dict[str, Any]:
    requirement_path = case / "requirement.md"
    submission_path = case / "submission.md"
    requirement = parse_document(requirement_path)
    md_text = submission_path.read_text(encoding="utf-8")

    variants: dict[str, pathlib.Path] = {}
    variants["md"] = submission_path
    txt = tmp / "submission.txt"
    txt.write_text(md_text, encoding="utf-8")
    variants["txt"] = txt
    docx_path = tmp / "submission.docx"
    _md_to_docx(md_text, docx_path)
    variants["docx"] = docx_path
    pdf_path = tmp / "submission.pdf"
    _md_to_pdf(md_text, pdf_path)
    variants["pdf"] = pdf_path

    # 用训练时的要求文档抽取一次 rubric，四种格式共用同一张清单
    rubric, _dropped = await extract_requirement(requirement)

    out: dict[str, Any] = {"case": case.name, "formats": {}}
    for name, path in variants.items():
        parsed = parse_document(path)
        facts = _facts_of(parsed)
        # 确定性判定（文件名/字数/章节）——四种格式应给出相同的覆盖度
        det = {
            item_id: ev.coverage.value
            for item_id, ev in precheck(rubric.items, collect_facts(str(path.name), parsed), parsed).items()
        }
        row: dict[str, Any] = {
            "chars": facts["chars"],
            "sections": facts["sections"],
            "section_titles": sorted(split_sections(parsed).keys())[:6],
            "det_coverage": det,
        }
        if with_llm:
            row["verdicts"] = await _verdicts_with_rubric(rubric, parsed, "submission.md")
        out["formats"][name] = row
    if with_llm:
        # 同一种格式再跑一次：量化模型自身的采样波动，用来对照"跨格式差异"
        out["md_repeat"] = await _verdicts_with_rubric(
            rubric, parse_document(variants["md"]), "submission.md"
        )
    return out


def _same(a: Any, b: Any) -> bool:
    return a == b


def render(results: list[dict[str, Any]], with_llm: bool) -> str:
    lines = ["# 格式无关性验证（同一份稿件，四种格式）", ""]
    for res in results:
        fmts = res["formats"]
        base = fmts["md"]
        lines.append(f"## {res['case']}")
        lines.append("")
        lines.append("| 格式 | 字数 | 章节数 | 确定性覆盖率与 md 相同 | 逐条判定与 md 相同（|")
        lines.append("|---|---|---|---|---" + ("|---" if with_llm else ""))
        for name, row in fmts.items():
            det_same = _same(row["det_coverage"], base["det_coverage"])
            verdict_same = (
                "是" if _same(row.get("verdicts"), base.get("verdicts")) else "否"
            ) if with_llm else "未跑"
            lines.append(
                f"| {name} | {row['chars']} | {row['sections']} | {'✓' if det_same else '✗'} | {verdict_same} |"
                if with_llm
                else f"| {name} | {row['chars']} | {row['sections']} | {'✓' if det_same else '✗'} |"
            )
        lines.append("")
        lines.append(f"md 的章节标题：{base['section_titles']}")
        if with_llm and "md_repeat" in res:
            same = _same(res["md_repeat"], base.get("verdicts"))
            diff = sum(1 for k, v in res["md_repeat"].items() if base.get("verdicts", {}).get(k) != v)
            lines.append(f"同一份 md 再跑一次：判定与第一次相同 = {'是' if same else '否'}（差异 {diff} 条，属于模型采样波动）")
        lines.append("")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--case-dir", required=True)
    ap.add_argument("--limit", type=int, default=1)
    ap.add_argument("--llm", action="store_true", help="四种格式都真跑一遍 run_check")
    ap.add_argument("--out", help="结果 markdown 路径")
    args = ap.parse_args()

    cases = sorted(p for p in pathlib.Path(args.case_dir).iterdir() if p.is_dir())[: args.limit]
    results: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory() as tmpdir:
        for case in cases:
            if not (case / "requirement.md").exists() or not (case / "submission.md").exists():
                continue
            tmp = pathlib.Path(tmpdir) / case.name
            tmp.mkdir(parents=True, exist_ok=True)
            results.append(asyncio.run(check_case(case, with_llm=args.llm, tmp=tmp)))

    md = render(results, args.llm)
    print(md)
    if args.out:
        pathlib.Path(args.out).write_text(md, encoding="utf-8")
        print(f"\n已写入 {args.out}")
    # 原始明细也给一份，便于答辩时展开
    detail = pathlib.Path(args.out).with_suffix(".json") if args.out else None
    if detail:
        detail.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"已写入 {detail}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
