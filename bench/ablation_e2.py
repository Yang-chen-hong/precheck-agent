"""E2 消融：单 Agent vs Super Agent 集群（multi）。

对比：同一个提交包，single 让一个 Agent 判 R07–R10，multi 让 4 个子 Agent 并行判。
相同的确定性层（run_deterministic_rules）走的是同一段代码；差异只在语义层。

指标：
  - 召回 / 精确率（规则真值）
  - 总 token
  - 语义登记完整率（4 条里成功登记几条）
  - 耗时（wall time）

用法：
  python bench/ablation_e2.py --repeat 3            # 需要 DEEPSEEK_API_KEY
  python bench/ablation_e2.py --mock --only case-03  # 免费通路验证
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import yaml

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "src"))

from precheck.config import load_settings  # noqa: E402
from precheck.kernel.budget import Budget  # noqa: E402
from precheck.kernel.loop import AgentLoop  # noqa: E402
from precheck.llm.client import build_provider, MockProvider  # noqa: E402
from precheck.multi import Orchestrator  # noqa: E402
from precheck.rules.engine import RuleEngine, open_submission  # noqa: E402
from precheck.tools.base import LocalToolbox  # noqa: E402
from precheck.trace.recorder import TraceRecorder  # noqa: E402

CASES = ROOT / "bench" / "cases"
DETAIL_JSON = ROOT / "bench" / "ablation_e2_detail.json"
RESULTS_MD = ROOT / "bench" / "ablation_e2_results.md"


def load_truth(case: str) -> dict:
    return yaml.safe_load((CASES / f"{case}-truth.yaml").read_text(encoding="utf-8"))


def truth_ids(case: str) -> set[str]:
    return {d["rule"] for d in load_truth(case).get("defects", [])}


def score(pred: set[str], truth: set[str]) -> tuple[float | None, float | None]:
    tp = len(pred & truth)
    recall = tp / len(truth) if truth else None
    precision = tp / len(pred) if pred else None
    return recall, precision


def _is_code_case(case: str) -> bool:
    """编程类案例 = 包里含 .py。跨专业包（法学/英语/数学）不进 E1/E2 分母。"""
    import zipfile
    with zipfile.ZipFile(CASES / load_truth(case)["zip"]) as zf:
        return any(n.endswith(".py") for n in zf.namelist())


def iter_cases(only: str | None, profile: str = "code") -> list[str]:
    names = sorted(p.stem.replace("-truth", "") for p in CASES.glob("*-truth.yaml"))
    cases = [n for n in names if not only or n == only]
    if profile == "code":
        cases = [n for n in cases if _is_code_case(n)]
    return cases


def fmt(v: float | None) -> str:
    return "—" if v is None else f"{v:.0%}"


def build_provider_args(mock: bool, rule_id: str = "") -> tuple:
    """返回 (provider, tokens_override)。mock 模式下 tokens/steps 不真实，后续会补。"""
    if mock:
        from precheck.llm.base import Step, ToolCall
        # 单 Agent：完整取证流程
        single_script = [
            Step(thought="先解包。", tool_calls=[ToolCall("unpack_submission", {})]),
            Step(thought="跑确定性规则。", tool_calls=[ToolCall("run_deterministic_rules", {})]),
            Step(thought="看文件。", tool_calls=[ToolCall("list_files", {})]),
            Step(thought="读报告标题。", tool_calls=[ToolCall("read_docx_headings", {"rel_path": "report.docx"})]),
            Step(thought="登记语义判定。", tool_calls=[
                ToolCall("record_semantic_verdict", {"rule_id": "R07", "verdict": "pass", "evidence": "mock", "confidence": 0.9}),
                ToolCall("record_semantic_verdict", {"rule_id": "R08", "verdict": "pass", "evidence": "mock", "confidence": 0.9}),
                ToolCall("record_semantic_verdict", {"rule_id": "R09", "verdict": "pass", "evidence": "mock", "confidence": 0.9}),
                ToolCall("record_semantic_verdict", {"rule_id": "R10", "verdict": "pass", "evidence": "mock", "confidence": 0.9}),
            ]),
            Step(final="完成。"),
        ]
        # 子 Agent：单条规则
        sub_script = [
            Step(thought="直接判。", tool_calls=[
                ToolCall("record_semantic_verdict", {
                    "rule_id": rule_id, "verdict": "pass", "evidence": "mock", "confidence": 0.9,
                }),
            ]),
            Step(final="完成。"),
        ]
        provider = MockProvider(single_script if not rule_id else sub_script)
        return provider, 1234, 5  # mock token/step 占位
    return build_provider(load_settings("deepseek")), 0, 0


# ---------- single（单 Agent 完整链路）----------

def run_single(case: str, mock: bool) -> dict:
    zip_path = CASES / load_truth(case)["zip"]
    toolbox = LocalToolbox()
    t0 = time.time()
    try:
        provider, mock_tokens, mock_steps = build_provider_args(mock)
        loop = AgentLoop(provider, toolbox, recorder=TraceRecorder(), budget=Budget(max_steps=14))
        from precheck.cli import TASK_TEMPLATE
        result = loop.run(TASK_TEMPLATE.format(zip_path=str(zip_path)))
        verdicts = toolbox.get_semantic_verdicts()
        tokens = mock_tokens if mock else result.tokens
        steps = mock_steps if mock else result.steps
    finally:
        toolbox.close()

    engine = RuleEngine()
    with open_submission(zip_path) as (root, _meta):
        findings = engine.run(root)

    det_pred = {f.rule_id for f in findings if f.violated}
    sem_pred = {v["rule"] for v in verdicts if v.get("verdict") == "fail"}
    pred = det_pred | sem_pred
    t1 = time.time()

    # 完整率：4 条语义规则里登记了几条
    sem_ids = {"R07", "R08", "R09", "R10"}
    recorded = {v["rule"] for v in verdicts if v.get("rule") in sem_ids}
    complete_rate = len(recorded & sem_ids) / 4.0

    return {
        "pred": pred, "tokens": tokens, "steps": steps,
        "elapsed": round(t1 - t0, 2), "complete_rate": complete_rate,
        "semantic_recorded": sorted(recorded & sem_ids),
    }


# ---------- multi（4 子 Agent 集群）----------

def run_multi(case: str, mock: bool) -> dict:
    zip_path = CASES / load_truth(case)["zip"]

    engine = RuleEngine()
    with open_submission(zip_path) as (root, _meta):
        findings = engine.run(root)

    t0 = time.time()
    if mock:
        def factory(rule_id: str):
            from precheck.llm.base import Step, ToolCall
            return MockProvider([
                Step(thought="判。", tool_calls=[
                    ToolCall("record_semantic_verdict", {
                        "rule_id": rule_id, "verdict": "pass",
                        "evidence": "mock multi", "confidence": 0.9,
                    }),
                ]),
                Step(final="done"),
            ])
    else:
        def factory(rule_id: str):
            return build_provider(load_settings("deepseek"))

    orch = Orchestrator(factory)
    orch_result = orch.run(zip_path, findings)
    t1 = time.time()

    det_pred = {f.rule_id for f in findings if f.violated}
    sem_pred = {v["rule"] for v in orch_result.verdicts if v.get("verdict") == "fail"}
    pred = det_pred | sem_pred

    return {
        "pred": pred,
        "tokens": orch_result.tokens,
        "steps": orch_result.steps,
        "elapsed": round(t1 - t0, 2),
        "complete_rate": orch_result.complete_rate,
        "conflicts": orch_result.conflicts,
    }


RUNNERS = {
    "single": run_single,
    "multi": run_multi,
}


def fmt_runs(runs: list[dict], key: str) -> str:
    vals = [r[key] for r in runs if r.get(key) is not None]
    if not vals:
        return "—"
    lo, hi, mean = min(vals), max(vals), sum(vals) / len(vals)
    if hi - lo < 0.005:
        return f"{mean:.0%}" if key == "complete_rate" else f"{mean:.0%}" if isinstance(vals[0], float) else f"{mean:.0f}"
    return f"{lo:.0%}–{hi:.0%}（均值 {mean:.0%}）" if isinstance(vals[0], float) else f"{mean:.0f}（{min(vals)}–{max(vals)}）"


def fmt_num_runs(runs: list[dict], key: str, is_rate: bool = False) -> str:
    vals = [r[key] for r in runs if r.get(key) is not None]
    if not vals:
        return "—"
    mean = sum(vals) / len(vals)
    lo, hi = min(vals), max(vals)
    if is_rate:
        return f"{mean:.0%}" if hi - lo < 0.005 else f"{mean:.0%}（{lo:.0%}–{hi:.0%}）"
    return f"{mean:.0f}" if lo == hi else f"{mean:.0f}（{lo:.0f}–{hi:.0f}）"


def _run_with_retry(cfg: str, case: str, attempts: int = 3):
    """模型调用失败时 tokens 会是 0（loop 直接返回 error），这种结果要重试。

    2026-12-09 晚上的批量跑遇到连续 Connection error，整轮数据被污染过一次。
    """
    import time as _time

    fn = RUNNERS[cfg]
    if cfg == "rules":
        return fn(case)
    last = fn(case)
    for i in range(attempts - 1):
        if last[1] > 0:
            return last
        _time.sleep(2.0 * (i + 1))
        last = fn(case)
    return last


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--configs", default="single,multi", help="逗号分隔：single,multi")
    ap.add_argument("--only", default=None, help="只跑某个 case")
    ap.add_argument("--profile", default="code", help="code=只跑编程类（默认）/ all=全部")
    ap.add_argument("--repeat", type=int, default=3)
    ap.add_argument("--mock", action="store_true", help="Mock 模式（不联网，免费跑通路验证）")
    args = ap.parse_args()

    configs = [c.strip() for c in args.configs.split(",") if c.strip()]
    cases = iter_cases(args.only, args.profile)

    detail: list[dict] = []
    summary: list[dict] = []

    for cfg in configs:
        if cfg not in RUNNERS:
            print(f"[SKIP] 未知配置 {cfg}")
            continue
        print(f"\n=== 配置：{cfg}（重复 {args.repeat} 次, {'mock' if args.mock else '真实模型'}）===")
        runs: list[dict] = []

        for r in range(args.repeat):
            tot_tp = tot_pred = tot_truth = tot_tokens = tot_steps = tot_complete = tot_elapsed = 0
            n_cases = 0
            for case in cases:
                try:
                    info = RUNNERS[cfg](case, args.mock)
                except Exception as exc:  # noqa: BLE001
                    print(f"  [FAIL] r{r+1} {case}: {type(exc).__name__}: {exc}")
                    continue
                truth = truth_ids(case)
                recall, precision = score(info["pred"], truth)
                detail.append({
                    "config": cfg, "case": case, "repeat": r + 1,
                    "tp": len(info["pred"] & truth),
                    "n_pred": len(info["pred"]), "n_truth": len(truth),
                    "recall": recall, "precision": precision,
                    "missing": sorted(truth - info["pred"]),
                    "extra": sorted(info["pred"] - truth),
                    "tokens": info["tokens"], "steps": info["steps"],
                    "elapsed": info["elapsed"],
                    "complete_rate": info["complete_rate"],
                    "conflicts": info.get("conflicts", []),
                })
                tot_tp += len(info["pred"] & truth)
                tot_pred += len(info["pred"])
                tot_truth += len(truth)
                tot_tokens += info["tokens"]
                tot_steps += info["steps"]
                tot_complete += info["complete_rate"]
                tot_elapsed += info["elapsed"]
                n_cases += 1

            if tot_truth and n_cases:
                runs.append({
                    "recall": tot_tp / tot_truth,
                    "precision": tot_tp / tot_pred if tot_pred else None,
                    "tokens": tot_tokens, "steps": tot_steps,
                    "complete_rate": tot_complete / n_cases,
                    "elapsed": tot_elapsed / n_cases,
                })

        if runs:
            summary.append({"config": cfg, "cases": n_cases, "runs": runs})
            print(f"  召回 {fmt_runs(runs, 'recall')}　精确 {fmt_runs(runs, 'precision')}"
                  f"　token {fmt_num_runs(runs, 'tokens')}"
                  f"　完整率 {fmt_num_runs(runs, 'complete_rate', True)}"
                  f"　均耗时 {fmt_num_runs(runs, 'elapsed')}s")

    if not summary:
        print("没有可汇总的结果")
        return 1

    # ---------- 写 JSON ----------
    DETAIL_JSON.write_text(json.dumps(detail, ensure_ascii=False, indent=2), "utf-8")
    print(f"\n逐 case 明细：{DETAIL_JSON}")

    # ---------- 写 Markdown ----------
    lines = [
        "# E2 消融结果（单 Agent vs Super Agent 集群）",
        "",
        f"> 生成：`python bench/ablation_e2.py --configs {','.join(configs)} --repeat {args.repeat}"
        f"{' --mock' if args.mock else ''}" + (f" --only {args.only}" if args.only else "") + "`",
        f"> case 集合：{', '.join(cases)}；每个配置重复 {args.repeat} 次。",
        f"> mock={args.mock}：mock 模式下 token 为占位值，仅用于通路验证。",
        "",
        "## 汇总（微平均）",
        "",
        "| 配置 | 用例 | 召回 | 精确率 | 总 token | 总步数 | 完整率 | 均耗时(s) |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for s in summary:
        lines.append(
            f"| {s['config']} | {s['cases']} "
            f"| {fmt_runs(s['runs'], 'recall')} "
            f"| {fmt_runs(s['runs'], 'precision')} "
            f"| {fmt_num_runs(s['runs'], 'tokens')} "
            f"| {fmt_num_runs(s['runs'], 'steps')} "
            f"| {fmt_num_runs(s['runs'], 'complete_rate', True)} "
            f"| {fmt_num_runs(s['runs'], 'elapsed')} |"
        )

    lines += ["", "## 逐 case 明细（第 1 次重复）", "",
              "| 配置 | case | 召回 | 精确率 | 报出 | 真值 | 漏检 | 误报 | token | 完整率 | 耗时(s) |",
              "|---|---|---|---|---|---|---|---|---|---|---|"]
    for d in detail:
        if args.repeat != 1 and d["repeat"] != 1:
            continue
        lines.append(
            f"| {d['config']} | {d['case']} | {fmt(d['recall'])} | {fmt(d['precision'])} "
            f"| {d['n_pred']} | {d['n_truth']} | {','.join(d['missing']) or '—'} "
            f"| {','.join(d['extra']) or '—'} | {d['tokens']} | {d['complete_rate']:.0%} | {d['elapsed']:.1f} |"
        )
    lines += ["", "> 完整率：R07–R10 四条里成功登记判定的比例。",
              "> 召回/精确率为 — 表示该 case 无可判定项（健康包）。"]
    RESULTS_MD.write_text("\n".join(lines) + "\n", "utf-8")
    print(f"结果：{RESULTS_MD}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
