"""用《判定细则》校验 gold 标注，把"人工可判"的部分机械化。

用法：
    python evals/label_policy.py --data evals/data_real
    python evals/label_policy.py --data evals/data --data evals/data_real

能机械判的三类（其余仍需人工复查）：
1. 全文口径字数：要求写"不少于 N 字"且指的是整篇；
2. 章节口径字数：要求只约束某一节（如"译文不少于 600 字"），按 Markdown 标题切节统计；
3. 命名：要求里写了"文件名"，按 submission_name 里是否有 8 位以上学号判断。

章节统计逻辑直接从 `deeptutor.assignment.format_checks` 复用，
避免校验脚本与生产代码各写一套、结论不一致。
"""

from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent / "extension"))

from deeptutor.assignment.format_checks import (  # noqa: E402
    count_chars,
    section_for,
    verdict_for_count,
)
from deeptutor.assignment.schemas import RubricItem  # noqa: E402

WORD_RE = re.compile(r"(?:不少于|至少|不低于|大于等于|不超过|不多于|不得超过)\s*(\d+)\s*字")
UPPER_RE = re.compile(r"(?:不超过|不多于|不得超过|以内|以下)\s*\d+\s*字")
ID_RE = re.compile(r"\d{8,}")
SECTION_WORDS = ("译文", "摘要", "附录", "问卷", "正文中", "报告中的", "某一节", "参考文献")


def _whole_document_scope(key: str) -> bool:
    if any(word in key for word in SECTION_WORDS):
        return False
    return any(word in key for word in ("报告", "论文", "说明书", "字数", "全文", "正文不少于"))


def check_case(case_dir: pathlib.Path) -> list[dict]:
    gold_path = case_dir / "gold.json"
    if not gold_path.exists():
        return []
    gold = json.loads(gold_path.read_text(encoding="utf-8"))
    submission = (case_dir / "submission.md").read_text(encoding="utf-8")
    chars = count_chars(submission)
    name = gold.get("submission_name", "")

    issues: list[dict] = []
    for item in gold.get("items", []):
        key = item.get("key", "")

        match = WORD_RE.search(key)
        if match:
            required = int(match.group(1))
            upper = bool(UPPER_RE.search(key))
            expected = _expected_for_word_item(key, required, upper, submission, chars)
            if expected and expected != item["verdict"]:
                issues.append(
                    {
                        "case": case_dir.name,
                        "item_id": item["item_id"],
                        "rule": _describe(key, required, upper, submission, chars),
                        "gold": item["verdict"],
                        "suggest": expected,
                    }
                )
            continue

        if "文件名" in key:
            expected = "达标" if ID_RE.search(name) else "缺失"
            if expected != item["verdict"]:
                issues.append(
                    {
                        "case": case_dir.name,
                        "item_id": item["item_id"],
                        "rule": f"文件名 {name!r}",
                        "gold": item["verdict"],
                        "suggest": expected,
                    }
                )
    return issues


def _expected_for_word_item(
    key: str, required: int, upper: bool, submission: str, total_chars: int
) -> str | None:
    """先判全文口径，再试章节口径；都判不了返回 None（交人工）。

    顺序很重要：'说明书不少于 2000 字'是全文要求，若先找章节会误匹配到文档标题。
    """
    if _whole_document_scope(key):
        return verdict_for_count(total_chars, required, upper=upper)
    probe = RubricItem(
        id="probe", desc=key, type="other", weight=3, mandatory=True, source_quote=key
    )
    section = section_for(probe, submission)
    if section is not None:
        _heading, body = section
        return verdict_for_count(count_chars(body), required, upper=upper, section=True)
    return None


def _describe(key: str, required: int, upper: bool, submission: str, total_chars: int) -> str:
    probe = RubricItem(
        id="probe", desc=key, type="other", weight=3, mandatory=True, source_quote=key
    )
    section = section_for(probe, submission)
    scope = f"节「{section[0]}」{count_chars(section[1])}" if section else f"全文 {total_chars}"
    flag = "上限" if upper else "下限"
    return f"{scope}/{required} 字（{flag}）"


def collect_dirs(specs: list[str]) -> list[pathlib.Path]:
    dirs: list[pathlib.Path] = []
    for spec in specs:
        root = pathlib.Path(spec)
        if not root.is_absolute():
            root = root if root.exists() else (ROOT.parent / spec if spec.startswith("evals") else ROOT / spec)
        if not root.is_dir():
            print(f"跳过不存在的目录：{root}", file=sys.stderr)
            continue
        dirs.extend(sorted(p for p in root.iterdir() if p.is_dir() and (p / "gold.json").exists()))
    return dirs


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="按判定细则校验 gold")
    parser.add_argument("--data", action="append", required=True, help="数据目录，可重复")
    args = parser.parse_args(argv)

    all_issues: list[dict] = []
    for case_dir in collect_dirs(args.data):
        all_issues.extend(check_case(case_dir))

    if not all_issues:
        print("全部与细则一致")
        return 0

    print(f"发现 {len(all_issues)} 条与细则不一致：\n")
    for issue in all_issues:
        print(
            f"  {issue['case']:26s} {issue['item_id']:5s} {issue['rule']:34s} "
            f"gold={issue['gold']:5s} → 建议={issue['suggest']}"
        )
    return 1


if __name__ == "__main__":
    sys.exit(main())
