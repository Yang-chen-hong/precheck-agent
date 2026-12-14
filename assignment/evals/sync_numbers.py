"""把最新指标回填到 docs/05、docs/01、README（一次性脚本，可重复运行）。"""
from __future__ import annotations

import pathlib
import re

PROJ = pathlib.Path(__file__).resolve().parent.parent

ROWS_V2 = [
    ("real-01-cs-db", "计算机", 9, 75, 62, "↓"),
    ("real-02-law-case", "法学", 9, 89, 89, "="),
    ("real-03-cn-literature", "汉语言文学", 8, 86, 57, "↓"),
    ("real-04-math-modeling", "数学", 11, 75, 82, "↑"),
    ("real-05-en-translation", "英语", 8, 25, 86, "↑↑"),
    ("real-06-physics-lab", "物理", 11, 43, 86, "↑↑"),
    ("real-07-chem-lab", "化学", 11, 64, 55, "↓"),
    ("real-08-econ-survey", "经济学", 11, 50, 80, "↑↑"),
    ("real-09-mech-design", "机械", 12, 20, 90, "↑↑"),
    ("real-10-med-case", "医学", 6, 100, 60, "↓"),
    ("real-11-education-lesson", "教育", 13, 10, 83, "↑↑"),
    ("real-12-journalism", "新闻", 7, 67, 67, "="),
]

SUMMARY = {
    "baseline_recall": "82.8%",
    "baseline_miss": "5.2%",
    "baseline_agree": "57.3%",
    "baseline_kappa": "0.347",
    "improved_recall": "88.8%",
    "improved_miss": "2.6%",
    "improved_agree": "75.7%",
    "improved_kappa": "0.596",
}


def build_table() -> str:
    lines = ["| case | 专业 | 条数 | baseline | improved | 变化 |", "|---|---|---|---|---|---|"]
    for case, major, n, base, imp, arrow in ROWS_V2:
        lines.append(f"| {case} | {major} | {n} | {base}% | {imp}% | {arrow} |")
    return "\n".join(lines)


def patch(path: pathlib.Path, old: str, new: str, label: str) -> None:
    text = path.read_text("utf-8")
    if old not in text:
        print(f"  ! {label}: 未匹配")
        return
    path.write_text(text.replace(old, new, 1), "utf-8")
    print(f"  + {label}")


def main() -> None:
    doc05 = PROJ / "docs" / "05-构造集v2评测.md"
    patch(
        doc05,
        "| baseline（单段 prompt） | 12 | 82.8% | 5.2% | 57.3% | 0.347 | 0.0%\\* |",
        f"| baseline（单段 prompt） | 12 | {SUMMARY['baseline_recall']} | {SUMMARY['baseline_miss']} "
        f"| {SUMMARY['baseline_agree']} | {SUMMARY['baseline_kappa']} | 0.0%\\* |",
        "docs/05 baseline 行",
    )
    patch(
        doc05,
        "| improved（两段式） | 12 | **86.2%** | **2.6%** | **69.0%** | **0.488** | 0.0% |",
        f"| improved（两段式） | 12 | **{SUMMARY['improved_recall']}** | **{SUMMARY['improved_miss']}** "
        f"| **{SUMMARY['improved_agree']}** | **{SUMMARY['improved_kappa']}** | 0.0% |",
        "docs/05 improved 行",
    )

    text = doc05.read_text("utf-8")
    start = text.find("| real-01-cs-db")
    end = text.find("| real-12-journalism")
    if start != -1 and end != -1:
        end = text.find("\n", end) + 1
        doc05.write_text(text[:start] + build_table() + "\n" + text[end:], "utf-8")
        print("  + docs/05 逐 case 表")
    else:
        print("  ! docs/05 逐 case 表未匹配")

    text = doc05.read_text("utf-8")
    text = re.sub(r"12 份里剩余错判 \d+ 条", "12 份里剩余错判 25 条", text)
    doc05.write_text(text, "utf-8")
    print("  + docs/05 错判条数")

    readme = PROJ / "README.md"
    patch(
        readme,
        "| v2（12 份，12 个专业） | baseline | 82.8% | 5.2% | 57.3% | 0.347 | 0.0%* |",
        f"| v2（12 份，12 个专业） | baseline | {SUMMARY['baseline_recall']} | {SUMMARY['baseline_miss']} "
        f"| {SUMMARY['baseline_agree']} | {SUMMARY['baseline_kappa']} | 0.0%* |",
        "README baseline 行",
    )
    patch(
        readme,
        "| v2（12 份） | **two-stage** | **86.2%** | **2.6%** | **69.0%** | **0.488** | 0.0% |",
        f"| v2（12 份） | **two-stage** | **{SUMMARY['improved_recall']}** | **{SUMMARY['improved_miss']}** "
        f"| **{SUMMARY['improved_agree']}** | **{SUMMARY['improved_kappa']}** | 0.0% |",
        "README improved 行",
    )

    plan = PROJ / "docs" / "01-方案书.md"
    patch(
        plan,
        "| v2 baseline（12 专业） | 12 | 82.8% | 5.2% | 57.3% | 0.347 | 0.0%\\* |",
        f"| v2 baseline（12 专业） | 12 | {SUMMARY['baseline_recall']} | {SUMMARY['baseline_miss']} "
        f"| {SUMMARY['baseline_agree']} | {SUMMARY['baseline_kappa']} | 0.0%\\* |",
        "方案书 baseline 行",
    )
    patch(
        plan,
        "| v2 improved（12 专业） | 12 | **86.2%** | **2.6%** | **69.0%** | **0.488** | 0.0% |",
        f"| v2 improved（12 专业） | 12 | **{SUMMARY['improved_recall']}** | **{SUMMARY['improved_miss']}** "
        f"| **{SUMMARY['improved_agree']}** | **{SUMMARY['improved_kappa']}** | 0.0% |",
        "方案书 improved 行",
    )
    text = plan.read_text("utf-8")
    text = text.replace("v2 一致率 +11.5 点", "v2 一致率 +18.4 点、召回 +6 点")
    plan.write_text(text, "utf-8")
    print("  + 方案书 结论句")


if __name__ == "__main__":
    main()
