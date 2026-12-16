"""教师端批量检查（命令行）：一份要求 + 一个班 → 班级共性报告。

用法（在 precheck-agent 根目录）：
    .venv\\Scripts\\python.exe scripts\\teacher_batch.py ^
        --requirement assignment\\evals\\class_demo\\requirement.md ^
        --submissions assignment\\evals\\class_demo ^
        --out assignment\\evals\\out\\class_report.md
"""

from __future__ import annotations

import argparse
import asyncio
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from precheck.assignment.batch import check_batch, render_class_report, summarize  # noqa: E402
from precheck.assignment.pipeline import parse_document  # noqa: E402

SUFFIXES = {".md", ".txt", ".docx", ".pdf"}
SKIP = {
    "requirement.md", "requirement.txt", "requirement.docx", "requirement.pdf",
    "answer_key.md", "answer_key.txt", "answer_key.docx", "answer_key.pdf",
}


async def main_async(args) -> int:
    requirement_path = pathlib.Path(args.requirement)
    requirement_text = (
        requirement_path.read_text(encoding="utf-8")
        if requirement_path.suffix.lower() in {".md", ".txt"}
        else parse_document(requirement_path)
    )

    submission_files = []
    if args.submissions:
        base = pathlib.Path(args.submissions)
        if base.is_dir():
            submission_files = [
                p for p in sorted(base.iterdir())
                if p.is_file() and p.suffix.lower() in SUFFIXES and p.name not in SKIP
            ]
        else:
            submission_files = [base]
    if args.submission:
        submission_files += [pathlib.Path(p) for p in args.submission]

    if not submission_files:
        print("没有找到稿件文件", file=sys.stderr)
        return 1

    submissions: list[tuple[str, str]] = []
    for path in submission_files[: args.limit]:
        try:
            submissions.append((path.name, parse_document(path)))
        except Exception as exc:  # noqa: BLE001
            print(f"跳过 {path.name}：{exc}", file=sys.stderr)

    print(f"准备检查 {len(submissions)} 份：{[n for n, _ in submissions]}")

    answer_key_text = ""
    if args.answer_key:
        key_path = pathlib.Path(args.answer_key)
        answer_key_text = (
            key_path.read_text(encoding="utf-8")
            if key_path.exists() and key_path.suffix.lower() in {".md", ".txt"}
            else args.answer_key
        )
    rubric, results, _dropped = await check_batch(
        requirement_text, submissions, answer_key_text=answer_key_text
    )
    summary = summarize(rubric, results)
    report = render_class_report(summary)
    print(report)

    if args.out:
        out = pathlib.Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(report, encoding="utf-8")
        print(f"\n已写入 {out}")

    if args.json:
        import json

        pathlib.Path(args.json).write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"已写入 {args.json}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="班级批量检查")
    parser.add_argument("--requirement", required=True, help="老师的要求文档")
    parser.add_argument("--submissions", help="稿件目录（或单个稿件）")
    parser.add_argument("--submission", action="append", help="追加一份稿件，可多次")
    parser.add_argument("--limit", type=int, default=60)
    parser.add_argument("--answer-key", help="参考答案文件路径，或直接贴参考答案文字（可选）")
    parser.add_argument("--out", help="班级报告 markdown 输出")
    parser.add_argument("--json", help="汇总 JSON 输出")
    args = parser.parse_args()
    return asyncio.run(main_async(args))


if __name__ == "__main__":
    raise SystemExit(main())
