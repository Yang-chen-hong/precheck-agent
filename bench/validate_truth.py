"""校验 truth.yaml 与规则清单的一致性 + 自洽性。

四项检查（任一失败退出 1）：
  1. rule id 必须存在于 checklist.yaml
  2. 同一 case 内 rule id 不能重复
  3. len(defects) 必须等于 expected_defect_count
  4. 每个 case 的 zip 文件必须存在

不检查 severity —— 严重度唯一来源是 checklist.yaml；
truth 里出现 severity 字段会被本脚本判为错误（防止两处定义打架）。

用法：
    python bench/validate_truth.py
"""
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).parent.parent
RULES = ROOT / "src" / "precheck" / "rules" / "checklist.yaml"
CASES = ROOT / "bench" / "cases"


def main() -> int:
    rules = {r["id"]: r for r in yaml.safe_load(RULES.read_text(encoding="utf-8"))["rules"]}
    n_det = sum(1 for r in rules.values() if r["check_type"] == "deterministic")
    print(f"规则清单：{len(rules)} 条（deterministic {n_det} / semantic {len(rules) - n_det}）\n")

    truth_files = sorted(CASES.glob("*-truth.yaml"))
    if not truth_files:
        print("没有找到任何 *-truth.yaml")
        return 1

    failures = 0
    total = 0
    for truth_path in truth_files:
        truth = yaml.safe_load(truth_path.read_text(encoding="utf-8"))
        name = truth_path.stem.replace("-truth", "")
        defects = truth.get("defects") or []
        problems = []

        seen = set()
        for d in defects:
            rid = d.get("rule")
            if rid not in rules:
                problems.append(f"未知 rule id: {rid}")
            if rid in seen:
                problems.append(f"rule id 重复: {rid}")
            seen.add(rid)
            if "severity" in d:
                problems.append(f"{rid} 写了 severity —— 严重度只允许定义在 checklist.yaml")

        expected = truth.get("expected_defect_count")
        if expected != len(defects):
            problems.append(f"expected_defect_count={expected}，实际 {len(defects)} 条")

        zip_name = truth.get("zip")
        if not zip_name:
            problems.append("缺少 zip 字段")
        elif not (CASES / zip_name).exists():
            problems.append(f"找不到 {zip_name}（先跑 python bench/gen_cases.py）")

        total += len(defects)
        if problems:
            failures += 1
            print(f"[FAIL] {name}")
            for p in problems:
                print(f"       - {p}")
        else:
            det = sum(1 for d in defects if rules[d["rule"]]["check_type"] == "deterministic")
            sem = len(defects) - det
            print(f"[ OK ] {name:10s} {len(defects):>2} 条（deterministic {det} / semantic {sem}）")

    print()
    if failures:
        print(f"校验失败：{failures} 个 case 有问题，先修再跑消融实验。")
        return 1

    print(f"全部通过：{len(truth_files)} 个 case，共 {total} 条 defect，规则口径一致。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
