"""确定性规则回归：用真实引擎跑基准集，对比 truth.yaml。

为什么需要它：
  validate_truth.py 只能证明"rule id 写得对"，不能证明"这条缺陷真能被检出"。
  真值写错（例如把 R08 写成 R09）时，消融实验的召回率就是错的，而且很难发现。

Day 4 起本脚本不再自己实现判定逻辑，直接复用 src/precheck/rules/engine.py ——
规则只有一份实现，bench 和产品不会漂移。

用法：
    python bench/check_deterministic.py
"""
import sys
import tempfile
import zipfile
from pathlib import Path

import yaml

ROOT = Path(__file__).parent.parent
CASES = ROOT / "bench" / "cases"

sys.path.insert(0, str(ROOT / "src"))

from precheck.rules import RULES_FILE  # noqa: E402
from precheck.rules.engine import RuleEngine, open_submission  # noqa: E402


def main() -> int:
    engine = RuleEngine()
    det_ids = [r["id"] for r in engine.deterministic_rules]
    sem_ids = [r["id"] for r in engine.semantic_rules]
    print(f"规则：deterministic {len(det_ids)} 条（本次回归），semantic {len(sem_ids)} 条（需 LLM，跳过）\n")

    failures = 0
    for truth_path in sorted(CASES.glob("*-truth.yaml")):
        truth = yaml.safe_load(truth_path.read_text(encoding="utf-8"))
        name = truth["case"]
        zip_path = CASES / truth["zip"]
        if not zip_path.exists():
            print(f"[SKIP    ] {name}：{zip_path.name} 不存在，先跑 gen_cases.py")
            continue

        expected_det = {d["rule"] for d in truth.get("defects", []) if d["rule"] in det_ids}
        expected_sem = {d["rule"] for d in truth.get("defects", []) if d["rule"] in sem_ids}

        with open_submission(zip_path) as (root, _meta):
            findings = engine.run(root)
        found = {f.rule_id for f in findings if f.violated}

        missing = expected_det - found
        extra = found - expected_det
        status = "OK" if not missing and not extra else "MISMATCH"
        if status != "OK":
            failures += 1

        print(f"[{status:8s}] {name:10s} 应检出 {len(expected_det)} 条，实检出 {len(found)} 条")
        if missing:
            print(f"           漏检（真值有、引擎没报）: {sorted(missing)}")
        if extra:
            print(f"           误报（引擎报了、真值没有）: {sorted(extra)}")
        if expected_sem:
            print(f"           跳过 semantic（需 LLM）: {sorted(expected_sem)}")

    print()
    if failures:
        print(f"回归失败：{failures} 个 case 与真值不一致 —— 先修真值或规则，别急着跑消融。")
        return 1
    print("确定性规则回归通过：所有 case 的命中集合与真值完全一致。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
