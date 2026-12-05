"""E1 消融：规则-only / LLM-only / 混合，三种配置跑**同一批** case。

为什么要有它（答辩必问）：
  "规则+LLM 双通道"如果只是口号，就没有数据。这里用同一份真值把三种配置放在一起比：
    - rules  ：只用 19 条确定性规则（4 条语义规则视为未判定 → 漏检）
    - llm    ：不用规则，把文件清单 + README + 报告正文 + 源码交给模型，让它对 23 条逐条判
    - hybrid ：真实产品链路（Agent 先跑规则，再只对语义规则取证并登记）
  指标：召回、精确率、token、步数。

重要（v2 修正）：
  三种配置必须跑**同样的 case 集合**才可比。旧版允许 rules 跑 5 个 case、
  llm/hybrid 只跑 case-03，然后把三行放进同一张表 —— 那是无效对比。
  现在脚本会记录每个配置实际跑过的 case，集合不一致时在表里直接标红提示。

用法：
    python bench/ablation_e1.py --configs rules                 # 免费，只跑规则
    python bench/ablation_e1.py --configs rules,llm,hybrid      # 需要 DEEPSEEK_API_KEY
    python bench/ablation_e1.py --configs llm,hybrid --only case-03
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "src"))

from precheck.config import load_settings  # noqa: E402
from precheck.kernel.budget import Budget  # noqa: E402
from precheck.kernel.loop import AgentLoop  # noqa: E402
from precheck.llm.client import build_provider  # noqa: E402
from precheck.rules.engine import RuleEngine, open_submission  # noqa: E402
from precheck.tools.base import LocalToolbox  # noqa: E402
from precheck.trace.recorder import TraceRecorder  # noqa: E402

CASES = ROOT / "bench" / "cases"
DETAIL_JSON = ROOT / "bench" / "ablation_e1_detail.json"
RESULTS_MD = ROOT / "bench" / "ablation_e1_results.md"


# ---------- 公共 ----------

def load_truth(case: str) -> dict:
    return yaml.safe_load((CASES / f"{case}-truth.yaml").read_text(encoding="utf-8"))


def truth_ids(case: str) -> set[str]:
    return {d["rule"] for d in load_truth(case).get("defects", [])}


def score(pred: set[str], truth: set[str]) -> tuple[float | None, float | None]:
    """召回/精确率。分母为 0 时返回 None（表示"该 case 没有可判定的项"，不是 100%）。"""
    tp = len(pred & truth)
    recall = tp / len(truth) if truth else None
    precision = tp / len(pred) if pred else None
    return recall, precision


def iter_cases(only: str | None) -> list[str]:
    names = sorted(p.stem.replace("-truth", "") for p in CASES.glob("*-truth.yaml"))
    return [n for n in names if not only or n == only]


def fmt(value: float | None) -> str:
    return "—" if value is None else f"{value:.0%}"


# ---------- 配置 1：rules only ----------

def run_rules(case: str) -> tuple[set[str], int, int]:
    engine = RuleEngine()
    with open_submission(CASES / f"{load_truth(case)['zip']}") as (root, _meta):
        findings = engine.run(root)
    return {f.rule_id for f in findings if f.violated}, 0, 0


# ---------- 配置 2：LLM only（单次判定，不给确定性工具） ----------

def _material(root: Path, limit: int = 3500) -> str:
    """给模型的原始材料：文件清单 + 文本文件正文（截断）。"""
    parts = []
    files = sorted(p for p in root.rglob("*") if p.is_file())
    parts.append("文件清单：\n" + "\n".join(f"- {p.relative_to(root).as_posix()}" for p in files))
    budget = limit
    for p in files:
        if budget <= 0:
            break
        if p.suffix.lower() == ".docx":
            try:
                from docx import Document

                doc = Document(str(p))
                text = "\n".join(x.text for x in doc.paragraphs if x.text.strip())
            except Exception:  # noqa: BLE001
                text = "（docx 无法打开）"
        elif p.suffix.lower() in {".py", ".md", ".txt"}:
            text = p.read_text(encoding="utf-8", errors="ignore")
        else:
            continue
        text = text[:budget]
        budget -= len(text)
        parts.append(f"\n--- {p.relative_to(root).as_posix()} ---\n{text}")
    return "\n".join(parts)


def run_llm(case: str) -> tuple[set[str], int, int]:
    from openai import OpenAI

    settings = load_settings("deepseek")
    client = OpenAI(api_key=settings.api_key, base_url=settings.base_url)

    engine = RuleEngine()
    rule_lines = [f"- {r['id']}（{r['severity']}）：{r['desc']}" for r in engine.rules]

    with open_submission(CASES / f"{load_truth(case)['zip']}") as (root, _meta):
        material = _material(root)

    prompt = (
        "你是课程设计提交包审查员。下面是 23 条交付规则和一份提交包的全部可读内容。\n"
        "请逐条判断：该提交包是否违反每条规则。只输出 JSON 数组，元素形如 "
        '{"rule":"R01","verdict":"fail"}；未违反则 verdict 为 "pass"。不要输出其他文字。\n\n'
        "规则：\n" + "\n".join(rule_lines) + "\n\n提交包内容：\n" + material
    )
    resp = client.chat.completions.create(
        model=settings.model,
        messages=[{"role": "user", "content": prompt}],
        temperature=0.0,
        max_tokens=1500,
    )
    content = resp.choices[0].message.content or ""
    tokens = int(getattr(resp.usage, "total_tokens", 0) or 0)

    m = re.search(r"\[.*\]", content, re.DOTALL)
    pred: set[str] = set()
    if m:
        try:
            for item in json.loads(m.group(0)):
                if str(item.get("verdict", "")).lower() in {"fail", "violated"}:
                    pred.add(str(item.get("rule", "")))
        except json.JSONDecodeError:
            pass
    return pred, tokens, 1


# ---------- 配置 3：hybrid（真实产品链路） ----------

def run_hybrid(case: str) -> tuple[set[str], int, int]:
    from precheck.cli import TASK_TEMPLATE

    zip_path = CASES / load_truth(case)["zip"]
    toolbox = LocalToolbox()
    try:
        provider = build_provider(load_settings("deepseek"))
        loop = AgentLoop(provider, toolbox, recorder=TraceRecorder(), budget=Budget(max_steps=14))
        result = loop.run(TASK_TEMPLATE.format(zip_path=str(zip_path)))
        verdicts = toolbox.get_semantic_verdicts()
    finally:
        toolbox.close()

    engine = RuleEngine()
    with open_submission(zip_path) as (root, _meta):
        findings = engine.run(root)

    pred = {f.rule_id for f in findings if f.violated}
    pred |= {v["rule"] for v in verdicts if v.get("verdict") == "fail"}
    return pred, result.tokens, result.steps


RUNNERS = {"rules": run_rules, "llm": run_llm, "hybrid": run_hybrid}


# ---------- 主流程 ----------

def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--configs", default="rules", help="逗号分隔：rules,llm,hybrid")
    ap.add_argument("--only", default=None, help="只跑某个 case，如 case-03")
    args = ap.parse_args()

    configs = [c.strip() for c in args.configs.split(",") if c.strip()]
    cases = iter_cases(args.only)

    detail: list[dict] = []
    summary: list[dict] = []
    case_sets: dict[str, set[str]] = {}

    for cfg in configs:
        if cfg not in RUNNERS:
            print(f"[SKIP] 未知配置 {cfg}")
            continue
        print(f"\n=== 配置：{cfg} ===")
        case_sets[cfg] = set()
        for case in cases:
            try:
                pred, tokens, steps = RUNNERS[cfg](case)
            except Exception as exc:  # noqa: BLE001 - 单个 case 失败不中断实验
                print(f"  [FAIL] {case}: {type(exc).__name__}: {exc}")
                continue
            truth = truth_ids(case)
            recall, precision = score(pred, truth)
            case_sets[cfg].add(case)
            detail.append({
                "config": cfg, "case": case,
                "tp": len(pred & truth), "n_pred": len(pred), "n_truth": len(truth),
                "recall": recall, "precision": precision,
                "missing": sorted(truth - pred), "extra": sorted(pred - truth),
                "tokens": tokens, "steps": steps,
            })
            print(f"  {case:10s} 召回 {fmt(recall):>4}  精确 {fmt(precision):>4}  "
                  f"报出 {len(pred):>2}  真值 {len(truth):>2}  token {tokens:>6}")

        rows = [d for d in detail if d["config"] == cfg]
        if rows:
            tot_tp = sum(d["tp"] for d in rows)
            tot_pred = sum(d["n_pred"] for d in rows)
            tot_truth = sum(d["n_truth"] for d in rows)
            summary.append({
                "config": cfg,
                "cases": len({d["case"] for d in rows}),
                "recall": tot_tp / tot_truth if tot_truth else None,
                "precision": tot_tp / tot_pred if tot_pred else None,
                "tokens": sum(d["tokens"] for d in rows),
                "steps": sum(d["steps"] for d in rows),
                "tp": tot_tp, "n_pred": tot_pred, "n_truth": tot_truth,
            })

    if not summary:
        print("没有可汇总的结果")
        return 1

    # 可比性检查：三个配置必须跑同一批 case
    sets = [case_sets.get(s["config"], set()) for s in summary]
    multi_config = len(sets) > 1
    comparable = (not multi_config) or all(s == sets[0] for s in sets)

    print("\n## 逐 case 明细\n")
    print("| 配置 | case | 召回 | 精确率 | 报出 | 真值 | 漏检 | 误报 | token |")
    print("|---|---|---|---|---|---|---|---|---|")
    for d in detail:
        print(f"| {d['config']} | {d['case']} | {fmt(d['recall'])} | {fmt(d['precision'])} "
              f"| {d['n_pred']} | {d['n_truth']} | {','.join(d['missing']) or '—'} "
              f"| {','.join(d['extra']) or '—'} | {d['tokens']} |")

    print("\n## 汇总（微平均）\n")
    print("| 配置 | 用例数 | 召回 | 精确率 | 总 token | 总步数 |")
    print("|---|---|---|---|---|---|")
    for s in summary:
        print(f"| {s['config']} | {s['cases']} | {fmt(s['recall'])} | {fmt(s['precision'])} "
              f"| {s['tokens']} | {s['steps']} |")

    if not comparable:
        print("\n[WARN] 三种配置跑的 case 集合不一致，这张表**不可直接横向比较**。")
        print(f"       case 集合：{ {c: sorted(v) for c, v in case_sets.items()} }")

    DETAIL_JSON.write_text(json.dumps(detail, ensure_ascii=False, indent=2), "utf-8")
    print(f"\n逐 case 明细已写入：{DETAIL_JSON}")

    lines = [
        "# E1 消融结果（规则 vs LLM vs 混合）",
        "",
        f"> 生成：`python bench/ablation_e1.py --configs {','.join(s['config'] for s in summary)}`"
        + (f" --only {args.only}" if args.only else ""),
        f"> case 集合：{', '.join(sorted(sets[0])) if sets else '—'}；"
        + ("仅单一配置" if not multi_config
           else ("三配置一致，可横向比较" if comparable else "**三配置不一致，不可横向比较**")),
        "> 单次运行（无重复实验），LLM 配置 temperature=0.0 / 混合配置 0.2。",
        "",
        "## 汇总（微平均）",
        "",
        "| 配置 | 用例数 | 召回 | 精确率 | 总 token | 总步数 |",
        "|---|---|---|---|---|---|",
    ]
    lines += [f"| {s['config']} | {s['cases']} | {fmt(s['recall'])} | {fmt(s['precision'])} "
              f"| {s['tokens']} | {s['steps']} |" for s in summary]
    lines += ["", "## 逐 case 明细", "",
              "| 配置 | case | 召回 | 精确率 | 报出 | 真值 | 漏检 | 误报 | token |",
              "|---|---|---|---|---|---|---|---|---|"]
    lines += [f"| {d['config']} | {d['case']} | {fmt(d['recall'])} | {fmt(d['precision'])} "
              f"| {d['n_pred']} | {d['n_truth']} | {','.join(d['missing']) or '—'} "
              f"| {','.join(d['extra']) or '—'} | {d['tokens']} |" for d in detail]
    lines += ["", "> 召回/精确率为 — 表示该 case 无可判定项（如健康包、套目录包），不是 100%。"]
    RESULTS_MD.write_text("\n".join(lines) + "\n", "utf-8")
    print(f"结果已写入：{RESULTS_MD}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
