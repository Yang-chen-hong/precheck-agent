"""
校验 truth.yaml 里引用的 rule id 必须存在于 checklist.yaml
任何不一致直接报错退出 —— 评测口径漂移在消融实验里会毁掉所有数据。

用法：
    python bench/validate_truth.py
"""
import sys
import yaml
from pathlib import Path

ROOT = Path(__file__).parent.parent
RULES = ROOT / "src" / "precheck" / "rules" / "checklist.yaml"
CASES = ROOT / "bench" / "cases"


def main():
    with open(RULES, encoding="utf-8") as f:
        rules = yaml.safe_load(f)
    valid_ids = {r["id"] for r in rules["rules"]}
    print(f"规则清单加载：{len(valid_ids)} 条\n")

    ok = True
    for truth_path in sorted(CASES.glob("*-truth.yaml")):
        with open(truth_path, encoding="utf-8") as f:
            truth = yaml.safe_load(f)
        print(f"[CASE] {truth_path.name}")
        for d in truth.get("defects", []):
            rid = d["rule"]
            if rid not in valid_ids:
                print(f"  [FAIL] rule id '{rid}' 不在 checklist.yaml —— {d['desc']}")
                ok = False
        if ok:
            print(f"  [OK] {len(truth.get('defects', []))} 条 defect 全部对齐\n")

    if not ok:
        print("\n校验失败：存在未知 rule id，消融实验口径不一致！")
        sys.exit(1)
    print("\n所有 truth.yaml 规则对齐 —— 消融数据可信。")


if __name__ == "__main__":
    main()
